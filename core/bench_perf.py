"""Code-speed benchmark: the sympy subset of SWE-efficiency, run locally without Docker.

A task: a checkout of sympy at some commit plus a workload script. The harness must edit the
library so the workload gets faster while the covering unit tests keep passing.
Score (0..1) = log(achieved speedup) / log(reference-patch speedup), 0 if tests or workload break.
"""

import difflib
import fcntl
from contextlib import contextmanager
import json
import os
import random
import shutil
import subprocess
import threading
from pathlib import Path

from .paths import RUNS
from .perf_prepare import PY, SW, TREES, measure, run_tests

SPLITS = SW / "splits.json"
PY_HOME = Path(os.path.realpath(PY)).parent.parent  # the real Python install behind the venv
_timing = threading.Lock()  # one timing measurement at a time


@contextmanager
def exclusive_timer():
    """Other evaluations on this checkout must never overlap their grading intervals."""
    RUNS.mkdir(parents=True, exist_ok=True)
    with _timing, (RUNS / ".timing.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def make_splits(insts, seed=0):
    ids = [i["id"] for i in insts]
    random.Random(seed).shuffle(ids)
    a, b = round(len(ids) * 0.36), round(len(ids) * 0.68)
    s = {"train": sorted(ids[:a]), "dev": sorted(ids[a:b]), "test": sorted(ids[b:])}
    SPLITS.write_text(json.dumps(s))
    return s


class Perf:
    name = "perf"
    baseline = "h1_baseline"
    heldout = ["test"]
    train_split, dev_split = "train", "dev"
    limits = {"task_seconds": 1500, "max_calls": 40, "max_tokens": 900000, "max_output": 8000}

    def __init__(self):
        self.insts = {i["id"]: i for i in json.loads((SW / "instances.json").read_text())}
        self.gold = json.loads((SW / "gold" / "gold.json").read_text())
        self.splits = (
            json.loads(SPLITS.read_text())
            if SPLITS.exists()
            else make_splits(list(self.insts.values()))
        )

    def tasks(self, split, limit=None):
        ids = self.splits[split] if isinstance(split, str) else split
        return [{"id": i} for i in ids[:limit]]

    def tree(self, tid):
        return TREES / self.insts[tid]["instance_id"]

    def task_input(self, task, scratch):
        i = self.insts[task["id"]]
        repo = scratch / "repo"
        shutil.copytree(
            self.tree(task["id"]),
            repo,
            ignore=shutil.ignore_patterns(".git", "__pycache__", ".ci", "doc"),
        )
        (repo / "workload.py").write_text(i["workload"])
        return {
            "repo_dir": str(repo),
            "workload_file": "workload.py",
            "workload": i["workload"],
            "test_files": i["tests"],
            "python": str(PY),
            "test_command": f"{PY} bin/test --no-subprocess --no-colors " + " ".join(i["tests"]),
        }

    def read_paths(self, task):
        return [PY.parent.parent, PY_HOME]

    def group(self, tid):
        return self.insts[tid]["tests"][0].split("/")[1]

    def forbidden_words(self):
        return [i["instance_id"] for i in self.insts.values()]

    def changed(self, tid, repo):
        """Unified diff of library source files (tests and non-.py files are ignored and restored)."""
        base, out = self.tree(tid), []
        for p in sorted((repo / "sympy").rglob("*.py")):
            rel = p.relative_to(repo)
            if "tests" in rel.parts or p.name.startswith("test_"):
                continue
            if p.is_symlink() or not p.resolve().is_relative_to(repo.resolve()) or not p.is_file():
                raise ValueError("Expected ordinary source files")
            if not (base / rel).is_file():
                continue
            old = (base / rel).read_text(errors="replace") if (base / rel).exists() else ""
            new = p.read_text(errors="replace")
            if old != new:
                out += difflib.unified_diff(
                    old.splitlines(True), new.splitlines(True), f"a/{rel}", f"b/{rel}"
                )
        return "".join(out)

    def grade(self, task, result, scratch):
        tid, i = task["id"], self.insts[task["id"]]
        gold, repo, base = self.gold[i["instance_id"]], scratch / "repo", self.tree(task["id"])
        if not repo.exists():
            return {"score": 0.0, "why": "no_repo"}
        diff = self.changed(tid, repo)
        if not diff:
            return {"score": 0.0, "why": "no_change", "summary": "the harness changed no library file"}
        # Grade only edits to existing non-test library modules, in a pristine checkout.
        # No files produced by exploratory commands, bytecode, or edited tests are carried over.
        clean = scratch / "grade"
        if clean.exists():
            shutil.rmtree(clean)
        shutil.copytree(base, clean, ignore=shutil.ignore_patterns(".git", "__pycache__", ".ci", "doc"))
        for p in sorted((base / "sympy").rglob("*.py")):
            rel = p.relative_to(base)
            edited = repo / rel
            if (
                "tests" not in rel.parts
                and not p.name.startswith("test_")
                and edited.is_file()
                and edited.resolve().is_relative_to(repo.resolve())
                and not edited.is_symlink()
                and p.read_bytes() != edited.read_bytes()
            ):
                shutil.copyfile(edited, clean / rel)
        repo = clean
        g = {"diff": diff, "reference_speedup": round(gold["speedup"], 2)}
        with exclusive_timer():
            t_base = measure(base, i["workload"])
            t_new = measure(repo, i["workload"])
        if t_new is None or t_base is None:
            return dict(g, score=0.0, why="workload_broken", summary="the workload no longer runs")
        ok, tail = run_tests(repo, i["tests"])
        sp = t_base / max(t_new, 1e-9)
        g.update(speedup=round(sp, 2), base_seconds=t_base, new_seconds=t_new)
        if not ok:
            return dict(
                g,
                score=0.0,
                why="tests_fail",
                error=tail[-800:],
                summary=f"speedup x{sp:.2f} but tests fail",
            )
        import math

        score = 0.0 if sp < 1.1 else min(1.0, math.log(sp) / math.log(gold["speedup"]))
        why = "no_speedup" if score == 0 else ("full" if score >= 1 else "partial")
        return dict(
            g,
            score=round(score, 3),
            why=why,
            summary=f"speedup x{sp:.2f} (reference patch x{gold['speedup']:.2f}), tests pass",
        )

    def failure_detail(self, task, rec):
        i, g = self.insts[task["id"]], rec.get("grade") or {}
        return {
            "task_id": task["id"],
            "workload": i["workload"],
            "test_files": i["tests"],
            "status": rec["status"],
            "score": rec["score"],
            "why": g.get("why"),
            "summary": g.get("summary"),
            "error": g.get("error") or rec.get("error"),
            "harness_diff": g.get("diff"),
            "reference_patch": self.gold[i["instance_id"]]["patch"][:6000],
            "reference_speedup": round(self.gold[i["instance_id"]]["speedup"], 2),
        }

    def explore(self, target, query, train_ids):
        """Improver tool. target: a training task id. query: 'grep <pattern>' or a file path (optionally path:start-end)."""
        tid = int(target)
        if tid not in train_ids:
            return "ERROR: not a training task"
        tree = self.tree(tid)
        if query.startswith("grep "):
            p = subprocess.run(
                ["grep", "-rnE", "--include=*.py", query[5:].strip(), "sympy"],
                cwd=tree,
                capture_output=True,
                text=True,
                timeout=30,
            )
            return p.stdout[:5000] or "(no match)"
        path, _, rng = query.partition(":")
        f = (tree / path).resolve()
        if not f.is_relative_to(tree.resolve()) or not f.is_file():
            return "ERROR: no such file"
        lines = f.read_text(errors="replace").splitlines()
        a, _, b = rng.partition("-")
        a, b = int(a or 1), int(b or (int(a or 1) + 150))
        return "\n".join(f"{n}: {l}" for n, l in enumerate(lines[a - 1 : b], a))
