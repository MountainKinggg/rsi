"""Post-freeze checks on every positive code patch. No model calls or changes to scores."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from core.audit import arms
from core.bench_perf import Perf
from core.evidence import RULE
from core.final import verify_frozen
from core.paths import ROOT, HARNESSES, HISTORY
from core.perf_prepare import run_tests
from core.runner import atomic_json
from core.sandbox import wrap
from diagnostics.module_tests import adjacent


def fingerprint(bench, task, script, tid):
    repo = Path(task["repo_dir"])
    cmd = wrap(
        [task["python"], str(script), "measure"],
        None,
        read=[script.parent] + bench.read_paths({"id": tid}),
        write=[repo],
    )
    try:
        proc = subprocess.run(
            cmd,
            cwd=repo,
            timeout=215,
            capture_output=True,
            text=True,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(repo),
                "TMPDIR": str(repo),
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONHASHSEED": "0",
            },
        )
        lines = [line for line in proc.stdout.splitlines() if line.startswith("@@PROBE@@")]
        if proc.returncode != 0 or not lines:
            return None
        row = json.loads(lines[-1][9:])
        return row.get("fingerprint") if row.get("observed") else None
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None


def compare(bench, tid, patch, observed, neighbors, index):
    suite = HARNESSES / "perf" / "g06f"
    probe = suite / "probe.py"
    base = bench.tree(tid)
    tests = sorted(set(adjacent(base, patch)) - set(bench.insts[tid]["tests"]))
    out = {
        "module_tests": tests,
        "neighbor_status": "no additional module",
        "observation": "unavailable",
    }
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".audit-") as scratch:
        task = bench.task_input({"id": tid}, Path(scratch))
        repo = Path(task["repo_dir"])
        if tid not in observed:
            first = fingerprint(bench, task, probe, tid)
            second = fingerprint(bench, task, probe, tid) if first else None
            observed[tid] = (first, second)
        first, second = observed[tid]
        key = (tid, tuple(tests))
        if tests and key not in neighbors:
            neighbors[key] = run_tests(repo, tests, timeout=200)[0]
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            cwd=repo,
            input=patch,
            text=True,
            capture_output=True,
            check=True,
        )
        if first and first == second:
            current = fingerprint(bench, task, probe, tid)
            if current:
                out["observation"] = "match" if first == current else "different"
        elif first and second:
            out["observation"] = "unstable original"
        if tests:
            if neighbors[key]:
                ok, _ = run_tests(repo, tests, timeout=200)
                out["neighbor_status"] = "passed" if ok else "failed or timed out"
            else:
                out["neighbor_status"] = "pristine failed or timed out"
    return {**index, **out}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output and args.output.exists():
        raise FileExistsError(args.output)
    bench = Perf()
    name = json.loads((HISTORY / "perf/state.json").read_text())["final"]
    metadata = verify_frozen(HARNESSES / "perf" / name)
    runs = list(arms(bench))
    if len(runs) != RULE["holdout_runs"] * len(bench.heldout) * 2:
        raise ValueError("Wait for all paired holdout runs")
    observed, neighbors, cache, rows = {}, {}, {}, []
    for run, results in runs:
        for tid, row in sorted(results.items()):
            if row["score"] <= 0:
                continue
            patch = row["grade"]["diff"]
            code = hashlib.sha256(patch.encode()).hexdigest()
            index = {"run": run, "id": tid, "patch_sha256": code}
            if (tid, code) not in cache:
                cache[tid, code] = compare(bench, tid, patch, observed, neighbors, index)
            prior = cache[tid, code]
            entry = {**prior, **index, "measured_run": prior["run"]}
            rows.append(entry)
            print(run, tid, entry["neighbor_status"], entry["observation"], flush=True)
    report = {
        "frozen_sha256": metadata["sha256"],
        "scoring_patches": len(rows),
        "distinct_patches": len(cache),
        "scope": "Only positive patches after all repeats. Equal patches share the same extra checks. "
        "Output match compares a deterministic fingerprint on the public workload after two original runs. "
        "The check may miss side effects and other inputs. Neighbor tests exclude the original covering tests.",
        "rows": rows,
    }
    if args.output:
        atomic_json(args.output, report)
    else:
        print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
