"""Profile only the timed callable. The official grading timer never imports this module."""
import collections
import cProfile
import json
import os
import random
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
    if kind in (list,dict,set,tuple,str,bytes):
        label += f"[{len(value)}]"
    return label


def sample(signum, frame):
    stack = []
    while frame:
        code = frame.f_code
        if code.co_filename.startswith(ROOT + "sympy/"):
            ident = (code.co_filename[len(ROOT):],code.co_firstlineno,code.co_name)
            if not stack:
                SELF[ident] += 1
            LINES[ident,frame.f_lineno or code.co_firstlineno] += 1
            if ident not in OBSERVATIONS and len(OBSERVATIONS) < 1500:
                args = code.co_varnames[:min(5,code.co_argcount)]
                OBSERVATIONS[ident] = [f"{k}={describe(frame.f_locals[k])}" for k in args if k in frame.f_locals]
            if stack:
                EDGES[stack[-1],ident] += 1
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
    start = time.monotonic()
    for _ in range(min(9, max(1, repeat))):
        if callable(setup):
            setup()
        elif setup != "pass":
            exec(setup, globals or {})
        if profile:
            signal.setitimer(signal.ITIMER_PROF, .001, .001)
        try:
            begin = time.perf_counter()
            for _ in range(number):
                stmt()
            elapsed = time.perf_counter()-begin
        finally:
            if profile:
                signal.setitimer(signal.ITIMER_PROF, 0)
        durations.append(elapsed)
        if time.monotonic()-start > (1.5 if profile else 4.0):
            break
    # Sub-millisecond calls can escape a statistical sampler entirely.
    exact = {}
    if profile and min(durations) < .15:
        if callable(setup):
            setup()
        pr = cProfile.Profile()
        pr.runcall(stmt)
        for row in pr.getstats():
            code = row.code
            if isinstance(code, str) or not code.co_filename.startswith(ROOT+"sympy/"):
                continue
            ident = code.co_filename[len(ROOT):], code.co_firstlineno, code.co_name
            exact[ident] = (row.callcount, row.totaltime, row.inlinetime)
    if exact:
        # Keep estimated entry points and line samples, use deterministic time weights.
        outer = max(exact, key=lambda k:exact[k][1])
        TOTAL.clear()
        SELF.clear()
        ENTRY.clear()
        ENTRY[outer] = 1
        for key, (calls, total, own) in exact.items():
            TOTAL[key] = round(total*1e6)
            SELF[key] = round(own*1e6)
    stats = []
    for (path,first,name), samples in TOTAL.most_common(35):
        key = path,first,name
        hot = max(((n,line) for (k,line),n in LINES.items() if k==key), default=(0,first))
        caller = max(((n,parent[2]) for (k,parent),n in EDGES.items() if k==key), default=(0,""))[1]
        stats.append({"args":OBSERVATIONS.get(key,[]),"caller":caller,"path":path,"line":first,"name":name,"total":samples,"self":SELF[key],
                      "entry":ENTRY[key],"hot":hot[1],"calls":exact.get(key,[None])[0]})
    print("@@PROBE@@"+json.dumps({"seconds":min(durations),"stats":stats,"n":len(durations)}))
    raise Collected


if __name__ == "__main__":
    timeit.repeat = capture
    try:
        with open("workload.py") as f:
            exec(compile(f.read(),"workload.py","exec"),{"__name__":"__main__"})
    except Collected:
        pass
