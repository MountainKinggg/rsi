"""Replay pre-existing training edits through the value and coverage checks without model calls."""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from core.bench_perf import Perf
from core.evidence import records
from core.paths import ROOT, HARNESSES
from core.runner import atomic_json
from core.sandbox import wrap


def audit(generation, output=None):
    import importlib.util

    bench = Perf()
    suite = HARNESSES / "perf" / generation
    spec = importlib.util.spec_from_file_location("example_guard", suite / "examples.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    results = []
    for prior, tid in [("g06", 11), ("g06", 14), ("g06b", 14), ("g06c", 14)]:
        if tid not in bench.splits[bench.train_split]:
            raise ValueError("Training tasks only")
        name = f"perf-{prior}-train-r1"
        r = records(name)[tid]
        patch = r["grade"]["diff"]
        target = patch.splitlines()[1][6:]
        mod = ".".join(Path(target).with_suffix("").parts)
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".check-") as tmp:
            task = bench.task_input({"id": tid}, Path(tmp))
            repo = Path(task["repo_dir"])
            if tid == 14:
                calls = [
                    "Mul(0, 1).is_zero",
                    "Mul(0, oo).is_zero",
                    "Mul(x, 0).is_zero",
                    "Mul(0, x).is_zero",
                    "Mul(0, 0).is_zero",
                    "Mul(1, 2).is_zero",
                ]
                lines = ["1310", "1325"]
            else:
                calls = ["Rational(Rational(1,3),Rational(-2,7))", "Rational(2,3)"]
                lines = ["1626", "1635"]

            def run(script, tag, args):
                cmd = wrap(
                    [task["python"], str(suite / script), *args],
                    None,
                    read=[suite] + bench.read_paths({"id": tid}),
                    write=[repo],
                )
                proc = subprocess.run(
                    cmd,
                    cwd=repo,
                    timeout=60,
                    capture_output=True,
                    check=True,
                    text=True,
                    env={
                        "PATH": "/usr/bin:/bin",
                        "HOME": str(repo),
                        "TMPDIR": str(repo),
                        "PYTHONDONTWRITEBYTECODE": "1",
                        "PYTHONHASHSEED": "0",
                    },
                )
                return json.loads(
                    next(line[len(tag) :] for line in proc.stdout.splitlines() if line.startswith(tag))
                )

            views = []
            for changed in (False, True):
                if changed:
                    subprocess.run(
                        ["git", "apply", "--whitespace=nowarn", "-"],
                        cwd=repo,
                        input=patch,
                        text=True,
                        capture_output=True,
                        check=True,
                    )
                value = run("probe.py", "@@PROBE@@", ["measure"])
                examples = run(
                    "examples.py", "@@CHECK@@", [mod, json.dumps(guard.expand(calls)), *lines]
                )
                views.append((value, examples))
            (a, x), (b, y) = views
            hits = [k for k in x if x[k]["hit"]]
            bad = [k for k in hits if x[k]["digest"] != y.get(k, {}).get("digest")]
            outcome = dict(
                source=prior,
                task_id=tid,
                guard=generation,
                original_examples=len(calls),
                original_hits=sum(k in calls for k in hits),
                expanded_examples=len(x),
                expanded_hits=len(hits),
                differences=len(bad),
                example=(
                    dict(call=bad[0], base=x[bad[0]]["text"], changed=y.get(bad[0], {}).get("text"))
                    if bad
                    else None
                ),
                workload_matches=(a["fingerprint"] == b["fingerprint"]) if a.get("observed") else None,
            )
            print(outcome, flush=True)
            results.append(outcome)
    if output:
        atomic_json(output, results)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--guard", default="g06d")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    audit(options.guard, options.output)
