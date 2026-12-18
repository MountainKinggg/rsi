"""Profile only the timed callable. The official grading timer never imports this module."""

import ast
import collections
import cProfile
import hashlib
import json
import os
import random
import re
import signal
import sys
import time
import timeit

ROOT = os.getcwd() + os.sep
sys.path.insert(0, os.getcwd())
random.seed(0)
TOTAL, SELF, ENTRY, LINES = (collections.Counter() for _ in range(4))


class Collected(BaseException):
    pass


OBSERVATIONS = {}
EDGES = collections.Counter()


def describe(value):
    kind = type(value)
    label = kind.__name__
    if kind in (list, dict, set, tuple, str, bytes):
        label += f"[{len(value)}]"
    return label


def sample(signum, frame):
    stack = []
    while frame:
        code = frame.f_code
        if code.co_filename.startswith(ROOT + "sympy/"):
            ident = (code.co_filename[len(ROOT) :], code.co_firstlineno, code.co_name)
            if not stack:
                SELF[ident] += 1
            LINES[ident, frame.f_lineno or code.co_firstlineno] += 1
            if ident not in OBSERVATIONS and len(OBSERVATIONS) < 1500:
                args = code.co_varnames[: min(5, code.co_argcount)]
                OBSERVATIONS[ident] = [
                    f"{k}={describe(frame.f_locals[k])}" for k in args if k in frame.f_locals
                ]
            if stack:
                EDGES[stack[-1], ident] += 1
            stack.append(ident)
        frame = frame.f_back
    if stack:
        ENTRY[stack[-1]] += 1
        TOTAL.update(set(stack))


def capture(stmt="pass", setup="pass", timer=timeit.default_timer, repeat=5, number=1, globals=None):
    if not callable(stmt):
        raise ValueError("This probe expects a callable workload")
    profile = sys.argv[1] == "profile"
    if profile:
        signal.signal(signal.SIGPROF, sample)
    durations = []
    fingerprint = None
    start = time.monotonic()
    for _ in range(min(9, max(1, repeat))):
        if callable(setup):
            setup()
        elif setup != "pass":
            exec(setup, globals or {})
        if profile:
            signal.setitimer(signal.ITIMER_PROF, 0.001, 0.001)
        try:
            begin = time.perf_counter()
            for _ in range(number):
                outcome = stmt()
            elapsed = time.perf_counter() - begin
        finally:
            if profile:
                signal.setitimer(signal.ITIMER_PROF, 0)
        durations.append(elapsed)
        # Compare values outside the timed region. The actual grader executes the untouched script.
        # A legitimate unknown value must differ from either boolean.
        if not profile and len(durations) == 1:
            try:
                text = repr(outcome)
                if not re.search(r" at 0x[0-9a-f]+>", text):
                    fingerprint = hashlib.sha256((type(outcome).__name__ + text).encode()).hexdigest()
            except Exception:
                pass
        if time.monotonic() - start > (1.5 if profile else 4.0):
            break
    # Sub-millisecond calls can escape a statistical sampler entirely.
    exact = {}
    if profile and min(durations) < 0.15:
        if callable(setup):
            setup()
        pr = cProfile.Profile()
        pr.runcall(stmt)
        for row in pr.getstats():
            code = row.code
            if isinstance(code, str) or not code.co_filename.startswith(ROOT + "sympy/"):
                continue
            ident = code.co_filename[len(ROOT) :], code.co_firstlineno, code.co_name
            exact[ident] = (row.callcount, row.totaltime, row.inlinetime)
    if exact:
        # Keep estimated entry points and line samples, use deterministic time weights.
        outer = max(exact, key=lambda k: exact[k][1])
        TOTAL.clear()
        SELF.clear()
        ENTRY.clear()
        ENTRY[outer] = 1
        for key, (calls, total, own) in exact.items():
            TOTAL[key] = round(total * 1e6)
            SELF[key] = round(own * 1e6)
    stats = []
    for (path, first, name), samples in TOTAL.most_common(70):
        key = path, first, name
        hot = max(((n, line) for (k, line), n in LINES.items() if k == key), default=(0, first))
        caller = max(((n, parent[2]) for (k, parent), n in EDGES.items() if k == key), default=(0, ""))[
            1
        ]
        # Count distinct parent frames and expose dominant lines to prioritize callers of tiny helpers.
        lines = sorted(((n, line) for (k, line), n in LINES.items() if k == key), reverse=True)
        stats.append(
            {
                "args": OBSERVATIONS.get(key, []),
                "caller": caller,
                "lines": [line for _, line in lines[:3]],
                "path": path,
                "line": first,
                "name": name,
                "total": samples,
                "self": SELF[key],
                "entry": ENTRY[key],
                "hot": hot[1],
                "calls": exact.get(key, [None])[0],
            }
        )
    print(
        "@@PROBE@@"
        + json.dumps(
            {
                "fingerprint": fingerprint,
                "seconds": min(durations),
                "stats": stats,
                "n": len(durations),
                "observed": bool(fingerprint and (outcome is not None or captured_value)),
            }
        )
    )
    raise Collected


if __name__ == "__main__":
    timeit.repeat = capture
    try:
        with open("workload.py") as f:
            tree = ast.parse(f.read())
            captured_value = False
            if sys.argv[1] == "measure":
                for node in tree.body:
                    if isinstance(node, ast.FunctionDef) and node.name == "workload":
                        last = node.body[-1]
                        captured_value = isinstance(last, (ast.Assign, ast.Return, ast.Expr))
                        if isinstance(last, ast.Expr) and not isinstance(last.value, ast.Constant):
                            node.body[-1] = ast.copy_location(ast.Return(last.value), last)
                        elif (
                            isinstance(last, ast.Assign)
                            and len(last.targets) == 1
                            and isinstance(last.targets[0], ast.Name)
                        ):
                            node.body.append(
                                ast.Return(ast.Name(id=last.targets[0].id, ctx=ast.Load()))
                            )
                ast.fix_missing_locations(tree)
            exec(compile(tree, "workload.py", "exec"), {"__name__": "__main__"})
    except Collected:
        pass
