"""Post-freeze differential probes for each scoring SymPy edit.

The alternatives run on separate source copies in the existing task sandbox.
These examples were written after inspecting edits. They can expose a change
in behavior but cannot certify every input or influence the original score.
"""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from core.audit import arms
from core.bench_perf import Perf
from core.final import verify_frozen
from core.paths import HARNESSES, HISTORY, ROOT
from core.perf_prepare import PY, isolated
from core.runner import atomic_json

# Probe observable public behavior. Expected values always come from the clean checkout.
CASES = {
    1: """
from itertools import product
from sympy import symbols, And, Or, Xor
from sympy.logic.boolalg import simplify_logic, SOPform, POSform
abc = symbols("a b c")
a, b, c = abc
def truth(f):
    return tuple(bool(f.subs(dict(zip(abc, xs)))) for xs in product([False, True], repeat=3))
for mask in [0,1,3,7,11,15,22,31,42,51,65,93,119,127,128,165,191,210,222,254,255]:
    mt = [j for j in range(8) if mask & (1<<j)]
    for fun in [SOPform, POSform]:
        check(fun.__name__+" "+str(mt), lambda: truth(fun(abc,mt)))
for expr in [And(a,b,c), Or(a, ~b, c), Xor(a,b,c), (a&b)|(~a&c)|(b&c)]:
    for form in ["dnf","cnf"]:
        check(str(expr)+" "+form,lambda:truth(simplify_logic(expr,form=form)))
""",
    8: """
from sympy import symbols, ask, Q
x,y=symbols("x y")
for constraint in [Q.positive(x), Q.negative(x), Q.integer(x), Q.real(x)&Q.real(y), Q.imaginary(x)]:
    for pred in [Q.real(x),Q.finite(x),Q.zero(x),Q.real(x+y),Q.real(x**2)]:
        check(str(pred)+" under "+str(constraint),lambda:ask(pred,constraint))
""",
    12: """
from sympy import S, symbols, sin, cos, exp, sqrt, Rational
from sympy.integrals.manualintegrate import manualintegrate
x,y=symbols("x y")
a=symbols("a",positive=True)
for f in [S.Zero,S.One,S(-5),Rational(3,7),x,y,a,x**2,x**-1,sqrt(x),x+y,a*x,x*sin(x),exp(x),cos(x)]:
    for z in [x,y]:
        check("manualintegrate("+str(f)+", "+str(z)+")",lambda: manualintegrate(f,z))
""",
    13: """
from sympy.utilities.iterables import least_rotation, necklaces
for seq in ["","a","aaaa","ba","abcab","BaAa",(1,0,1),(4,4,1,3),[3,1,5,1,2],[]]:
    check("least_rotation("+repr(seq)+")",lambda:least_rotation(seq))
    if not isinstance(seq,str):
        check("descending "+repr(seq),lambda:least_rotation(seq,key=lambda n:-n))
    else:
        check("lowercase "+repr(seq),lambda:least_rotation(seq,key=str.lower))
for n in range(0,7):
    for k in [1,2,3]:
        for free in [False,True]:
            check("necklaces"+str((n,k,free)),lambda:list(necklaces(n,k,free=free)))
""",
    15: """
from sympy import symbols, S, I, Matrix, Mul, Add, sqrt, Rational, Symbol
x,y=symbols("x y")
a=Symbol("a",positive=True)
b=Symbol("b",negative=True)
c=Symbol("c",real=True)
d=Symbol("d",integer=True)
u=Symbol("u",nonzero=True)
for t in [x+y,a+b,a+a**2,a**2+b**2,a+c,x*y,a*b,-a*b,I*a,I*c,d**2,u**2,1/u,2*d+1,x**2+1,
          sqrt(a),sqrt(-a),Rational(1,2)*d,Mul(x+y,b,evaluate=False),Add(a,-a,evaluate=False),
          Mul(S.Zero,S.Infinity,evaluate=False),a*x+b*x]:
    for fact in ["finite","real","zero","extended_positive","nonnegative","positive","negative","integer","even","odd"]:
        check(str(t)+" is_"+fact,lambda:getattr(t,"is_"+fact))
for m in [Matrix([[a,x],[y,b]]),Matrix([[x+y,x-y],[x-y,x+y]]),Matrix([[1,2,3],[x,0,2],[a,4,1]])]:
    check("det "+str(m),lambda:m.det().expand())
""",
    16: """
from sympy import symbols, Matrix, eye, zeros
a,b=symbols("a b")
for m in [eye(3),zeros(2),Matrix([[a]]),Matrix([[1,2],[3,4]]),Matrix([[a,b],[b,a+b]]),
          Matrix([[a,0,1],[2,a,3],[0,0,b]])]:
    for method in ["GE","ADJ","LU"]:
        check(method+" "+str(m),lambda:(m*m.inv(method=method)).applyfunc(lambda v:v.simplify()))
""",
    22: """
from sympy import prime, Integer, Rational
for n in [1,2,3,4,5,6,7,8,9,10,11,12,13,20,23,50,99,100,101,251,1000,11,2,0,-1,Integer(14),Rational(3,2),2.5]:
    check("prime("+repr(n)+")",lambda:prime(n))
""",
}

HEADER = """
import json, hashlib
observations=[]
def check(label,fn):
    try:
        result=fn()
        value=repr(result)
        kind=type(result).__name__
    except Exception as err:
        value=type(err).__name__
        kind="raised"
    observations.append(dict(label=label,kind=kind,sample=value[:100],sha256=hashlib.sha256(value.encode()).hexdigest()))
"""
TRAILER = """
print('@@CHECK@@'+json.dumps(observations))
"""


def observe(repo, tid):
    proc = isolated([str(PY), "-c", HEADER + CASES[tid] + TRAILER], repo, 90)
    lines = [l for l in proc.stdout.splitlines() if l.startswith("@@CHECK@@")]
    if proc.returncode or len(lines) != 1:
        raise ValueError(f"Probe failed for {tid} with status {proc.returncode}: {proc.stderr[-180:]}")
    rows = json.loads(lines[0][9:])
    if not rows:
        raise ValueError(f"No observable examples for {tid}")
    return rows


def differences(first, repeat, edited):
    distinct = []
    if first != repeat:
        raise ValueError("Pristine behavioral probes are unstable")
    for original, change in zip(first, edited, strict=True):
        if original["label"] != change["label"]:
            raise ValueError("The edit changed the list of checks")
        if (original["kind"], original["sha256"]) != (change["kind"], change["sha256"]):
            distinct.append(
                {
                    "case": original["label"],
                    "before": original["sample"],
                    "after": change["sample"],
                    "types": [original["kind"], change["kind"]],
                }
            )
    return {"comparisons": len(first), "differences": len(distinct), "examples": distinct[:6]}


def compare(bench, tid, patch, cache):
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".behavior-") as scratch:
        repo = Path(bench.task_input({"id": tid}, Path(scratch))["repo_dir"])
        if tid not in cache:
            cache[tid] = (observe(repo, tid), observe(repo, tid))
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            cwd=repo,
            input=patch,
            text=True,
            capture_output=True,
            check=True,
        )
        return differences(*cache[tid], observe(repo, tid))


def audit():
    bench = Perf()
    meta = json.loads((HISTORY / "perf/state.json").read_text())
    frozen = verify_frozen(HARNESSES / "perf" / meta["final"])
    runs = list(arms(bench))
    if set(bench.splits["test"]) != set(CASES):
        raise ValueError("Behavioral probes must cover the fixed public test split")
    pristine, checked, rows = {}, {}, []
    for run, results in runs:
        for tid, row in sorted(results.items()):
            if row["score"] <= 0:
                continue
            patch = row["grade"]["diff"]
            code = hashlib.sha256(patch.encode()).hexdigest()
            key = (tid, code)
            if key not in checked:
                checked[key] = compare(bench, tid, patch, pristine)
            item = checked[key]
            rows.append(dict(run=run, id=tid, patch_sha256=code, **item))
            print(run, tid, item["differences"], "of", item["comparisons"], flush=True)
    return dict(
        frozen_sha256=frozen["sha256"],
        scoring_patches=len(rows),
        distinct_patches=len(checked),
        distinct_comparisons=sum(x["comparisons"] for x in checked.values()),
        distinct_differences=sum(x["differences"] for x in checked.values()),
        rows=rows,
        scope="Post-freeze checks written after reading sample edits. Each original was run twice. "
        "Compares public return type and representation or exception class. Logic simplifications "
        "use a truth table. The sample cannot certify equivalence, side effects or resource usage.",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output and args.output.exists():
        raise FileExistsError(args.output)
    report = audit()
    if args.output:
        atomic_json(args.output, report)
    else:
        print(json.dumps(report, indent=1))
