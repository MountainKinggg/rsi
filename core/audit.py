"""Optional local regrading of recorded model outputs. No model calls or new search decisions."""

import argparse
import json
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .evidence import RULE, records
from .final import verify_frozen
from .paths import ROOT, HARNESSES, HISTORY
from .runner import atomic_json


def arms(bench, names=None):
    final = json.loads((HISTORY / bench.name / "state.json").read_text()).get("final", "final")
    if names is None:
        verify_frozen(HARNESSES / bench.name / final)
    for h in names or [bench.baseline, final]:
        for split in bench.heldout:
            for k in range(1, RULE["holdout_runs"] + 1):
                name = f"{bench.name}-{h}-{split}-r{k}"
                rows = records(name)
                if set(rows) != set(bench.splits[split]):
                    raise ValueError(f"Mismatched tasks in {name}")
                yield name, rows


def audit_bird(bench, workers, names=None):
    by_question = {}
    for name, rows in arms(bench, names):
        for i, r in rows.items():
            by_question.setdefault(i, []).append((name, r))

    def regrade(i):
        out = []
        for name, r in by_question[i]:
            result = r["result"]
            if r["status"] not in ("ok", "bad_output"):
                out.append(dict(run=name, id=i, status="unavailable", original=r["score"]))
                continue
            g = bench.grade({"id": i}, result)
            out.append(
                dict(
                    run=name,
                    id=i,
                    status="match" if g["score"] == r["score"] else "different",
                    original=r["score"],
                    regraded=g["score"],
                    why=g["why"],
                )
            )
        return out

    rows = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        work = [pool.submit(regrade, i) for i in sorted(by_question)]
        for n, f in enumerate(as_completed(work), 1):
            rows.extend(f.result())
            if n % 50 == 0:
                print(f"Re-executed {n}/{len(work)} SQL questions.", flush=True)
    return sorted(rows, key=lambda r: (r["run"], r["id"]))


def regrade_patch(bench, task_id, patch):
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".audit-") as temp:
        task = {"id": task_id}
        scratch = Path(temp)
        inp = bench.task_input(task, scratch)
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            cwd=inp["repo_dir"],
            input=patch,
            capture_output=True,
            text=True,
            check=True,
        )
        return bench.grade(task, {}, scratch)


def audit_perf(bench, names=None):
    rows = []
    for name, run in arms(bench, names):
        for i, r in run.items():
            first = r.get("grade") or {}
            if not first.get("diff"):
                rows.append(dict(run=name, id=i, status="no_patch", original=r["score"]))
                continue
            try:
                g = regrade_patch(bench, i, first["diff"])
            except subprocess.CalledProcessError:
                rows.append(dict(run=name, id=i, status="incomplete_patch", original=r["score"]))
                continue
            print(
                f"{name} task {i}  {first.get('speedup')}x -> {g.get('speedup')}x  {g['why']}",
                flush=True,
            )
            rows.append(
                dict(
                    run=name,
                    id=i,
                    original=r["score"],
                    regraded=g["score"],
                    why=g["why"],
                    original_ratio=first.get("speedup"),
                    ratio=g.get("speedup"),
                    status="same_side" if (g["score"] > 0) == (r["score"] > 0) else "crossed_threshold",
                )
            )
    return rows


def main():
    from .cli import get_bench
    from collections import Counter

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench", choices=["bird", "perf"], required=True)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--output", type=Path, help="optional new JSON output path")
    args = parser.parse_args()
    if args.output and args.output.exists():
        raise FileExistsError(args.output)
    bench = get_bench(args.bench)
    rows = audit_bird(bench, args.workers) if args.bench == "bird" else audit_perf(bench)
    print(dict(Counter(r["status"] for r in rows)))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(args.output, rows)


if __name__ == "__main__":
    main()
