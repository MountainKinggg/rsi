"""Run extra source-neighbor tests on successful training patches in clean scratch trees."""

import subprocess
import tempfile
from pathlib import Path

from core.bench_perf import Perf
from core.evidence import records
from core.paths import ROOT
from core.perf_prepare import run_tests
from core.runner import atomic_json


def adjacent(repo, diff):
    files = set()
    for line in diff.splitlines():
        if line.startswith("+++ b/sympy/"):
            p = repo / line[6:]
            test = p.parent / "tests" / ("test_" + p.name)
            if test.is_file():
                files.add(str(test.relative_to(repo)))
    return sorted(files)


def main():
    import sys

    b = Perf()
    out = []
    base = {}
    for gen in sys.argv[1:]:
        for i, row in records(f"perf-{gen}-train-r1").items():
            if i not in b.splits["train"]:
                raise ValueError("Not a training task")
            if row["score"] <= 0:
                continue
            patch = row["grade"]["diff"]
            tests = sorted(set(adjacent(b.tree(i), patch)) - set(b.insts[i]["tests"]))
            if not tests:
                continue
            with tempfile.TemporaryDirectory(dir=ROOT, prefix=".check-") as tmp:
                repo = Path(b.task_input({"id": i}, Path(tmp))["repo_dir"])
                key = (i, tuple(tests))
                if key not in base:
                    base[key] = run_tests(repo, tests, timeout=140)[0]
                subprocess.run(
                    ["git", "apply", "--whitespace=nowarn", "-"],
                    input=patch,
                    cwd=repo,
                    text=True,
                    capture_output=True,
                    check=True,
                )
                ok, tail = run_tests(repo, tests, timeout=140)
                out.append(
                    dict(
                        generation=gen,
                        id=i,
                        tests=tests,
                        pristine=base[key],
                        edited=ok,
                        last_line=tail.strip().splitlines()[-1][:155] if tail.strip() else "",
                    )
                )
                print(gen, i, tests, base[key], ok, flush=True)
    atomic_json(ROOT / "provenance" / "module_tests.json", out)


if __name__ == "__main__":
    main()
