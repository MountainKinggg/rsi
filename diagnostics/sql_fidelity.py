"""Inspect the dependency and duplicate rows of every correct public SQL answer.

The public set-based score remains unchanged. This retrospective sensitivity
check inspects a stronger condition without asking the executor to solve again.
"""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from core.bench_bird import Bird, db_path
from core.evidence import records
from core.final import tree_hash, verify_frozen
from core.paths import HARNESSES, ROOT
from core.runner import atomic_json
from .transfer import verify_followup

SAVED = ROOT / "provenance/sql_fidelity.json"
GROUPS = ("test_unseen", "test_seen")


def dependency(con, sql, reference):
    """Prepare the SQLite statement with a fresh read observer on each execution."""
    seen = set()

    def authorize(op, name, col, db, source):
        if op == sqlite3.SQLITE_READ and name and not name.lower().startswith("sqlite_"):
            seen.add(name)
        return sqlite3.SQLITE_OK

    deadline = time.monotonic() + 60
    con.set_progress_handler(lambda: time.monotonic() > deadline, 10000)
    con.set_authorizer(authorize)
    try:
        rows = con.execute(sql).fetchmany(200001)
    finally:
        con.set_authorizer(None)
        con.set_progress_handler(None, 0)
    if len(rows) > 200000 or set(rows) != set(reference):
        raise ValueError("Recorded positive result could not be reproduced")
    return {"table_read": bool(seen), "same_multiplicity": Counter(rows) == Counter(reference)}


def versions():
    trial = verify_followup()
    return {
        v: verify_frozen(HARNESSES / "bird" / v)["sha256"]
        if v.startswith("final")
        else tree_hash(HARNESSES / "bird" / v)
        for v in ["h1_baseline", "final", trial["name"]]
    }


def inputs():
    entries = []
    groups = json.loads((ROOT / "splits/bird_splits.json").read_text())
    for arm in versions():
        for split in GROUPS:
            for k in range(1, 4):
                run = f"bird-{arm}-{split}-r{k}"
                rows = records(run)
                if set(rows) != set(groups[split]):
                    raise ValueError("Public SQL split mismatch")
                for i, row in sorted(rows.items()):
                    if row["score"] != 1:
                        continue
                    sql = row["result"]["sql"]
                    entries.append(
                        (dict(run=run, id=i, sql_sha256=hashlib.sha256(sql.encode()).hexdigest()), sql)
                    )
    return entries


def measure(workers):
    bench = Bird()
    pending = defaultdict(list)
    for entry, sql in inputs():
        pending[entry["id"]].append((entry, sql))

    def by_question(tid):
        answer = bench.gold_rows(tid)
        con = sqlite3.connect(
            db_path(bench.group(tid)).as_uri() + "?mode=ro", uri=True, cached_statements=0
        )
        try:
            con.execute("PRAGMA query_only=ON")
            cache = {}
            out = []
            for entry, sql in pending[tid]:
                if sql not in cache:
                    cache[sql] = dependency(con, sql, answer)
                out.append({**entry, **cache[sql]})
            return out
        finally:
            con.close()

    rows = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for n, group in enumerate(pool.map(by_question, sorted(pending)), 1):
            rows.extend(group)
            if n % 50 == 0:
                print(f"Checked {n}/{len(pending)} questions with positive results", flush=True)
    return {"versions": versions(), "rows": sorted(rows, key=lambda r: (r["run"], r["id"]))}


def summarize(info):
    if info["versions"] != versions():
        raise ValueError("SQL versions changed since the sensitivity check")
    expected = {(r["run"], r["id"]): r["sql_sha256"] for r, _ in inputs()}
    rows = info["rows"]
    actual = {(r["run"], r["id"]): r["sql_sha256"] for r in rows}
    if len(rows) != len(actual) or actual != expected:
        raise ValueError("Every positive SQL answer must appear exactly once")
    sizes = json.loads((ROOT / "splits/bird_splits.json").read_text())
    out = {}
    for split in GROUPS:
        by_arm = {}
        for variant in info["versions"]:
            block = [r for r in rows if r["run"].startswith(f"bird-{variant}-{split}-r")]
            if any(type(r.get(k)) != bool for r in block for k in ("table_read", "same_multiplicity")):
                raise ValueError("Missing SQL sensitivity observations")
            total = len(sizes[split]) * 3
            both = sum(r["table_read"] and r["same_multiplicity"] for r in block)
            by_arm[variant] = {
                "total": total,
                "correct": len(block),
                "no_table_read": sum(not r["table_read"] for r in block),
                "different_multiplicity": sum(not r["same_multiplicity"] for r in block),
                "both": both,
                "rate": both / total,
            }
        out[split] = by_arm
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="With local data, recompute and save to a new path")
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    if args.output:
        if args.output.exists():
            raise FileExistsError(args.output)
        result = measure(args.workers)
        counts = summarize(result)
        atomic_json(args.output, result)
    else:
        counts = summarize(json.loads(SAVED.read_text()))
    print(json.dumps(counts, indent=1))
