"""Check the g06e verifier on three earlier training patches. No inference required."""

import json, subprocess, tempfile, sys
from pathlib import Path
from core.evidence import records
from core.bench_perf import Perf
from core.paths import ROOT, HARNESSES, RUNS
from core.runner import atomic_json
from core.sandbox import wrap

suite = HARNESSES / "perf" / "g06e"
sys.path.insert(0, str(suite))
import examples, edits, review


def main():
    rows = []
    b = Perf()
    for tid in [0, 18, 11]:
        if tid not in b.splits[b.train_split]:
            raise ValueError("Training only")
        r = records("perf-g06d-train-r1")[tid]
        patch = r["grade"]["diff"]
        target = patch.splitlines()[1][6:]
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".check-") as tmp:
            task = b.task_input({"id": tid}, Path(tmp))
            repo = Path(task["repo_dir"])
            file = repo / target
            before = file.read_text()
            subprocess.run(
                ["git", "apply", "--whitespace=nowarn", "-"],
                input=patch,
                text=True,
                cwd=repo,
                check=True,
            )
            after = file.read_text()
            event = r["result"]["events"][r["result"]["selected"] - 1]
            a, z = map(int, event["target"].split(":")[-1].split("-"))
            loc = review.location(before, a, z, after)
            print("lost conversion", tid, edits.lost_conversion(before, after))
            if tid == 0:
                if not edits.lost_conversion(before, after):
                    raise AssertionError("Callback guard missed the edit")
                rows.append(dict(source="g06d", guard="g06e", task_id=tid, changed_callback=True))
                continue

            def invoke(task, args, timeout):
                cmd = wrap(
                    [task["python"], *args],
                    None,
                    read=[suite] + b.read_paths({"id": tid}),
                    write=[repo],
                )
                proc = subprocess.run(
                    cmd,
                    cwd=repo,
                    timeout=timeout,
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
                return True, proc.stdout

            calls = []
            for row in map(json.loads, (RUNS / "perf-g06d-train-r1" / "traj" / f"{tid}.jsonl").open()):
                for c in row["response"].get("tool_calls", []):
                    if c["function"]["name"] == "examples":
                        calls = json.loads(c["function"]["arguments"])["calls"]
            check = examples.compare(task, invoke, file, before, after, calls, loc)
            print(tid, {k: v for k, v in check.items() if k != "calls"})
            rows.append(
                dict(
                    source="g06d",
                    guard="g06e",
                    task_id=tid,
                    **{k: v for k, v in check.items() if k != "calls"},
                )
            )
            assert check.get("tested", 0) > 0
            assert ("mismatch" in check) == (tid == 18)
    atomic_json(ROOT / "provenance" / "guard_comparison.json", rows)


if __name__ == "__main__":
    main()
