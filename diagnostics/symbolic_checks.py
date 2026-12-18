"""Resolve ambiguous output fingerprints on public matrix workloads.

Run only after the original score, workload fingerprint and extra-input
comparisons have been recorded. These checks cannot change the selection.
"""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from core.bench_perf import Perf
from core.evidence import records
from core.paths import ROOT
from core.perf_prepare import PY, isolated
from core.runner import atomic_json

SEEDS = (11, 29, 47, 71)
INVERSE_INPUTS = (
    "recorded",
    "numeric",
    "mixed",
    "rational",
    "singular",
    "expanded singular",
    "trig singular",
)
SAVED = ROOT / "provenance" / "symbolic_checks.json"
CASES = {
    15: """
from sympy import expand
tests = []
x,y=symbols("x y")
for seed in SEEDS:
    clear_cache()
    M=randMatrix(5,seed=seed)*x+randMatrix(5,seed=seed+1)*y
    d=det_div_free(M)
    tests.append({"input":str(seed),"value":str(expand(d)),"consistent":expand(d-M.det())==0})
""",
    16: """
from sympy import eye, cancel, sin, cos
a,b=symbols('a b')
tests = []
for label,m in [("recorded",Matrix([[a,b],[b,a+b]])),
                ("numeric",Matrix([[2,3],[5,8]])),
                ("mixed",Matrix([[a,1],[2,b]])),
                ("rational",Matrix([[1/a,0],[0,1/b]])),
                ("singular",Matrix([[1,2],[2,4]])),
                ("expanded singular",Matrix([[a+b,1],[a**2+2*a*b+b**2,a+b]])),
                ("trig singular",Matrix([[1,1],[sin(a)**2+cos(a)**2,1]]))]:
    try:
        inverse=m.inv(method="GE")
        identity=(m*inverse-eye(2)).applyfunc(lambda t:cancel(t).simplify())
        tests.append({"input":label, "value":str(inverse.applyfunc(cancel)),
                      "consistent":identity.is_zero_matrix==True and m.det().simplify()!=0,
                      "raw":str(inverse)})
    except Exception as exc:
        tests.append({"input":label,"value":type(exc).__name__,
                      "consistent":m.det().simplify()==0 and type(exc).__name__=="NonInvertibleMatrixError"})
""",
}


def observe(repo, source, tid):
    src = (
        source.partition("runtimes =")[0]
        + "\nimport json\nSEEDS="
        + repr(SEEDS)
        + "\n"
        + CASES[tid]
        + '\nprint("@@TEST@@"+json.dumps(tests))\n'
    )
    proc = isolated([str(PY), "-c", src], repo, 180)
    rows = [s for s in proc.stdout.splitlines() if s.startswith("@@TEST@@")]
    if proc.returncode or len(rows) != 1:
        raise ValueError(proc.stderr[-500:])
    return json.loads(rows[0][8:])


def run():
    b = Perf()
    checks = json.loads((ROOT / "provenance/holdout_checks.json").read_text())
    items = []
    for entry in checks["rows"]:
        if entry["observation"] == "match":
            continue
        tid = entry["id"]
        if tid not in CASES:
            raise ValueError("Additional matrix check not applicable to this workload")
        patch = records(entry["run"])[tid]["grade"]["diff"]
        if hashlib.sha256(patch.encode()).hexdigest() != entry["patch_sha256"]:
            raise ValueError("The edited workload changed")
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".symbolic-") as scratch:
            task = b.task_input({"id": tid}, Path(scratch))
            repo = Path(task["repo_dir"])
            before = observe(repo, b.insts[tid]["workload"], tid)
            subprocess.run(
                ["git", "apply", "--whitespace=nowarn", "-"],
                cwd=repo,
                input=patch,
                text=True,
                capture_output=True,
                check=True,
            )
            after = observe(repo, b.insts[tid]["workload"], tid)
        comparisons = []
        for a, c in zip(before, after, strict=True):
            if a["input"] != c["input"]:
                raise ValueError("Symbolic input mismatch")
            item = dict(
                input=a["input"],
                same_value=a["value"] == c["value"],
                pristine_check=bool(a["consistent"]),
                edited_check=bool(c["consistent"]),
            )
            if tid == 16 and a["input"] == "recorded":
                item.update(original=a.get("raw"), edited=c.get("raw"))
            if a["value"] != c["value"]:
                item.update(before=a["value"][:140], after=c["value"][:140])
            comparisons.append(item)
        items.append(
            {
                "run": entry["run"],
                "id": tid,
                "patch_sha256": entry["patch_sha256"],
                "checks": comparisons,
            }
        )
        print(
            tid,
            entry["run"],
            len(comparisons),
            "checks",
            [i["input"] for i in comparisons if not i["same_value"] or not i["edited_check"]],
            flush=True,
        )
    return {
        "seeds": list(SEEDS),
        "rows": items,
        "frozen_sha256": checks["frozen_sha256"],
        "method": "On the determinant task compare expanded polynomials and a second determinant on four seeded inputs. "
        "For matrix inverses compare canceled entries, identity products and known singular cases.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output and args.output.exists():
        raise FileExistsError(args.output)
    report = run()
    if args.output:
        atomic_json(args.output, report)
    else:
        print(json.dumps(report, indent=1))
