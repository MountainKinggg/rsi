"""Rebuild the recorded task identities and check local inputs without timing-based selection."""

import argparse
import hashlib
import json
import shutil
import sqlite3
import subprocess

from .paths import ROOT, DATA
from .perf_prepare import REPO, SW, TREES
from .runner import atomic_json

SPLITS = ROOT / "splits"


def read(name):
    return json.loads((SPLITS / name).read_text())


def validate_splits(splits, keys, ids):
    flat = [i for k in keys for i in splits[k]]
    if len(set(flat)) != len(flat) or set(flat) != set(ids):
        raise ValueError(f"Splits {keys} must partition the fixed dataset")


def verify_sql():
    db = DATA / "bird"
    for file, digest in read("bird_sha256.json").items():
        with (db / file).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"Input hash changed: {file}")
    group = {
        str(r["question_id"]): r["db_id"]
        for r in map(json.loads, (db / "gold/mini_dev_sqlite.jsonl").read_text().splitlines())
    }
    if group != read("bird_databases.json"):
        raise ValueError("Wrong question or database identifiers")
    validate_splits(
        read("bird_splits.json"), ["train", "dev", "test_seen", "test_unseen"], map(int, group)
    )
    print(f"BIRD verified {len(group)} questions across {len(set(group.values()))} databases.")


def normalize_sql():
    folder = DATA / "bird"
    for db in (folder / "databases").glob("*/*.sqlite"):
        # One database is shipped in WAL mode. Normalize it once, before the read-only check.
        with db.open("rb") as stream:
            header = stream.read(20)
        if header[18:20] != b"\x01\x01":
            db.chmod(0o644)
            con = sqlite3.connect(db)
            try:
                con.execute("PRAGMA journal_mode=DELETE").fetchall()
            finally:
                con.close()
        db.chmod(0o444)
    verify_sql()
    shutil.copyfile(SPLITS / "bird_splits.json", folder / "splits.json")


def git(cwd, *args):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def prepare_perf(check_only=False):
    instances = read("perf_instances.json")
    reference = read("perf_reference.json")
    train_patches = read("perf_training_patches.json")
    splits = read("perf_splits.json")
    validate_splits(splits, ["train", "dev", "test"], [r["id"] for r in instances])
    if set(reference) != {r["instance_id"] for r in instances}:
        raise ValueError("Reference mapping does not match the recorded task set")
    if set(train_patches) != {r["instance_id"] for r in instances if r["id"] in splits["train"]}:
        raise ValueError("Expected training patches only")
    if not check_only:
        TREES.mkdir(exist_ok=True, parents=True)
    gold = {}
    for row in instances:
        iid = row["instance_id"]
        base = reference[iid]
        tree = TREES / iid
        if not tree.exists() and not check_only:
            git(REPO, "worktree", "add", "--detach", str(tree), base["base_commit"])
        if git(tree, "rev-parse", "HEAD") != base["base_commit"]:
            raise ValueError(f"{iid} is on the wrong commit. Restore the base in a clean checkout.")
        if git(tree, "status", "--porcelain", "--untracked-files=normal", "--", "sympy", "bin/test"):
            raise ValueError(f"Refusing to grade a modified source tree: {iid}")
        if not row["tests"] or not all((tree / test).is_file() for test in row["tests"]):
            raise ValueError(f"Missing covering tests for {iid}")
        patch = train_patches.get(iid, "")
        if patch and hashlib.sha256(patch.encode()).hexdigest() != base["patch_sha256"]:
            raise ValueError(f"Training patch changed for {iid}")
        gold[iid] = {key: base[key] for key in ("base_seconds", "ref_seconds", "speedup")}
        gold[iid]["patch"] = patch
    if not check_only:
        (SW / "gold").mkdir(exist_ok=True)
        # Preserve a valid existing calibration including any locally downloaded raw patches.
        existing = SW / "gold/gold.json"
        if not existing.exists():
            atomic_json(existing, gold)
        shutil.copyfile(SPLITS / "perf_instances.json", SW / "instances.json")
        shutil.copyfile(SPLITS / "perf_splits.json", SW / "splits.json")
    actual = json.loads((SW / "gold/gold.json").read_text())
    if (
        json.loads((SW / "instances.json").read_text()) != instances
        or json.loads((SW / "splits.json").read_text()) != splits
        or set(actual) != set(reference)
        or any(actual[i]["speedup"] != r["speedup"] for i, r in reference.items())
        or any(actual[i].get("patch") != v for i, v in train_patches.items())
    ):
        raise ValueError("Local performance inputs disagree with the recorded task manifest")
    print(
        f"SWE-efficiency verified {len(instances)} revisions, covering test lists and reference timings."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bench", choices=("bird", "perf", "all"))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.bench in ("bird", "all"):
        if args.check:
            verify_sql()
            if json.loads((DATA / "bird/splits.json").read_text()) != read("bird_splits.json"):
                raise SystemExit("SQL splits differ from the recorded run")
        else:
            normalize_sql()
    if args.bench in ("perf", "all"):
        prepare_perf(args.check)
