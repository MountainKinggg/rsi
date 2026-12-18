"""Time a SWE-efficiency workload script. Runs with the task's Python, inside the repository.

usage: python perf_measure.py <workload.py> <max_repeat> <budget_seconds>
The workload scripts call timeit.repeat(..., repeat=N) with N up to 1000. We cap N and the total
time so that one measurement takes seconds, and report the minimum (least noisy statistic).
"""

import json
import sys
import time
import timeit

path, max_repeat, budget = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
times = []


def repeat(stmt="pass", setup="pass", timer=timeit.default_timer, repeat=5, number=1, globals=None):
    t = timeit.Timer(stmt, setup, timer, globals)
    start = time.time()
    for _ in range(min(repeat, max_repeat)):
        times.append(t.timeit(number))
        if time.time() - start > budget and len(times) >= 3:
            break
    return times or [0.0]


timeit.repeat = repeat
sys.path.insert(0, ".")
sys.argv = [path]
src = open(path).read()
exec(compile(src, path, "exec"), {"__name__": "__main__"})
print(
    "@@PERF@@ "
    + json.dumps({"min": min(times), "n": len(times), "median": sorted(times)[len(times) // 2]})
)
