"""Extra semantic checks for public training patches. These never participate in benchmark scoring."""

import json
import re
import subprocess
import tempfile
from pathlib import Path

from core.bench_perf import Perf
from core.evidence import records
from core.paths import ROOT
from core.perf_prepare import PY, isolated
from core.runner import atomic_json

# The tests describe API edge cases. There are no reference patches or expected answers here.
CASES = {
    0: """from sympy import Function, Symbol, ccode, latex, srepr, sstr
x = Symbol('x')
f = Function('f')
nested = f(f(x))
tests = [lambda: ccode(nested, user_functions={'f':'mapped'}),lambda: latex(nested),
         lambda: srepr(nested),lambda: sstr(nested),lambda:sstr(x*(-x-1)),lambda: sstr(-x**2),
         lambda: ccode(f(x),user_functions={'f':[(lambda v:True, lambda printer,v:type(v).__name__)]}),
         lambda: ccode(nested,user_functions={'f':[(lambda v:True, lambda printer,v:'wrap('+v+')')]})]
""",
    11: """from sympy import Rational, Integer
a,b=Rational(1,3),Rational(-2,7)
tests=[lambda x=x,y=y:Rational(x,y) for x,y in [(1,2),(-2,4),(2,0),(0,0),(1,-1),(a,b),(a,2),(1,b),
    (Integer(3),Integer(9)),('1/2','1/4'), (True,2), (2.0,3)]]
""",
    6: """from sympy import Symbol, sqrt, pretty, FiniteSet, Matrix
from sympy.printing.pretty.pretty_symbology import line_width
x=Symbol("x")
tests=[lambda s=s:line_width(s) for s in ["","a","a\\u0301","Z\\u0301\\u0305","\\u0300","χ","①","中文","emoji\\ufe0f"]]
tests.extend([lambda:pretty([x, sqrt(x), x**3]),lambda:pretty(Matrix([[x,sqrt(2)]])),lambda:pretty(FiniteSet(1, x))])
""",
    10: """from sympy import Symbol, Integral, exp, sin, oo, Rational
x=Symbol("x")
tests=[lambda o=o: o.doit() for o in [Integral(1,x),Integral(x,x), Integral(0,x),Integral(exp(x),(x,0,1)),
       Integral(1/x,(x,1,2)),Integral(sin(x),(x,0,1)),Integral(exp(-x),(x,0,oo)),Integral(Rational(1,2)*x,x)]]
""",
    21: """from sympy.ntheory.generate import _primepi
tests=[lambda n=n: _primepi(n) for n in [-1,0,1,2,3,4,5,6,7,8,17,25,26,48,49,50,1001,13331,50000,100000]]
""",
    14: """from sympy import Mul, Symbol, S
x = Symbol('x')
tests = [lambda a=a,b=b: Mul(a,b,evaluate=False)._eval_is_zero()
    for a,b in [(0,S.Infinity),(S.Infinity,0),(x,2),(x,0),(2,3),(S.NaN,x),(S.NegativeInfinity,x)]]
""",
    18: """from sympy import Function, Symbol, Matrix
from sympy.core.symbol import uniquely_named_symbol
a,x=Symbol('a'),Symbol('x')
f=Function('x')
tests=[lambda obj=obj: uniquely_named_symbol('x',obj) for obj in [a,x,a+x,f(a),Matrix([[x,a]]),[a,f(a)],Matrix([[1,2]])]]
tests.extend([lambda:Matrix([[x]]).charpoly(x).gen,lambda:Matrix([[f(a)]]).charpoly(x).gen,
    lambda:Matrix([[x+a]]).charpoly('x').as_expr()])
for m in (Matrix([[1,-2],[0,3]]), Matrix([[x,f(a)],[a,1]])):
    tests.extend([lambda m=m,k=k:m[k] for k in [0,1,-1,3,4,slice(1,3),slice(None,None,-1),(0,1)]])
""",
    20: """from sympy import Symbol, Matrix
x,y=Symbol("x"), Symbol("y")
a = Matrix([[x,x**2],[x*y, y]])
tests=[lambda:a.diff(x),lambda:a.diff(x,2),lambda:a.diff((x,2)),lambda:a.diff(x,y),
       lambda:a.diff(y,evaluate=False),lambda:a.diff(y,0),lambda:a.diff(Symbol("z")),
       lambda:a.diff(x,x),lambda:a.diff((x,0),(y,2))]
""",
}


def evaluate(repo, src):
    code = (
        src
        + """
out=[]
for case in tests:
    try:
        val = case()
        out.append([type(val).__name__,repr(val)[:180]])
    except Exception as exc:
        out.append(["raised",type(exc).__name__])
import json
print("RESULT",json.dumps(out))
"""
    )
    p = isolated([str(PY), "-c", code], repo, 45)
    if p.returncode:
        raise ValueError(p.stderr[-400:])
    raw = [l[7:] for l in p.stdout.splitlines() if l.startswith("RESULT ")][-1]
    return json.loads(re.sub(r" at 0x[0-9A-Fa-f]+>", " at <address>>", raw))


def compare(bench, generation, task_id, patch):
    if task_id not in bench.splits[bench.train_split]:
        raise ValueError("Only training data is eligible")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".check-") as temp:
        repo = Path(bench.task_input({"id": task_id}, Path(temp))["repo_dir"])
        pristine = evaluate(repo, CASES[task_id])
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            cwd=repo,
            input=patch,
            text=True,
            capture_output=True,
            check=True,
        )
        edited = evaluate(repo, CASES[task_id])
    return dict(
        generation=generation,
        task_id=task_id,
        checks=len(pristine),
        differences=[
            dict(case=i, base=a, edited=b) for i, (a, b) in enumerate(zip(pristine, edited)) if a != b
        ],
    )


def main():
    import sys

    b = Perf()
    output = []
    for gen in sys.argv[1:]:
        for tid, r in records(f"perf-{gen}-train-r1").items():
            if r["score"] > 0 and tid in CASES:
                item = compare(b, gen, tid, r["grade"]["diff"])
                print(gen, tid, len(item["differences"]), "different of", item["checks"], flush=True)
                output.append(item)
    atomic_json(ROOT / "provenance" / "training_checks.json", output)


if __name__ == "__main__":
    main()
