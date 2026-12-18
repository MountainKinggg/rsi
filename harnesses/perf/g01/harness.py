"""Performance harness for the make-code-faster benchmark.

The executor is a small model, so the harness does the heavy lifting in code:
it times the workload, profiles it, runs the covering tests, and keeps the model
on a strict edit -> measure -> verify loop so a run never ends without a patch.
"""
import json
import os
import re
import subprocess

MAX_STEPS = 30
TOOL_CHARS = 2500

SYSTEM = """You optimize Python library code for speed. You are in a checkout of a library
(usually a `sympy/` package). A script `workload.py` exercises the library; make it run
faster by editing the LIBRARY source. Never edit `workload.py`, tests or setup files.

Work in this order:
1. Call `baseline` once: it times the untouched workload.
2. Call `profile` once: it prints the hottest library functions with file and line.
   The bottleneck is usually one function called a huge number of times.
3. Read that function with bash, e.g. `sed -n '120,180p' sympy/core/mul.py`.
4. Make it cheaper: cache repeated results, add a fast path for the common case,
   hoist loop invariants, avoid repeated simplification, early-exit.
5. Call `bench` after every edit; it prints the speedup vs baseline. Aim for 1.3x or more.
6. Call `check` once you have a real speedup; it runs the unit tests. If they fail,
   revert with `git checkout -- <file>` and try a different idea.
7. Call `finish` when bench shows a speedup and check passes.

Rules:
- One idea per edit, then bench. Never stack untested edits.
- Never run `python workload.py` yourself: it repeats the setup many times and wastes
  minutes. baseline/bench/profile do that for you.
- Never cat whole files; use sed line ranges.
- You must change at least one library file before finishing."""


def _tool(name, desc, params=()):
    props = dict((p, {"type": "string"}) for p in params)
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props}}}


TOOLS = [
    _tool("bash", "Run a shell command in the repository root. Output is cut.", ["command"]),
    _tool("baseline", "Time the workload with the original library code. No arguments."),
    _tool("bench", "Time the workload now, with your edits. Prints the speedup vs baseline. No arguments."),
    _tool("profile", "Profile the workload once and print the hottest library functions. No arguments."),
    _tool("check", "Run the covering unit tests. Prints PASS or the failing tests. No arguments."),
    _tool("finish", "End the task. The current repository state is graded.", ["summary"]),
]

TIMING = r'''
import sys, time, statistics
import importlib.util
spec = importlib.util.spec_from_file_location("w", "workload.py")
w = importlib.util.module_from_spec(spec)
sys.modules["w"] = w
try:
    spec.loader.exec_module(w)
except Exception as e:
    print("WORKLOAD_BROKEN", type(e).__name__, e); sys.exit(0)
setup = getattr(w, "setup", None)
work = w.workload
def cycle():
    if setup is not None:
        setup()
    t0 = time.perf_counter()
    work()
    return time.perf_counter() - t0
try:
    one = cycle()
except Exception as e:
    print("WORKLOAD_BROKEN", type(e).__name__, e); sys.exit(0)
reps = 5 if one < 0.02 else 3
ts = [one]
for _ in range(reps - 1):
    try:
        ts.append(cycle())
    except Exception as e:
        print("WORKLOAD_BROKEN", type(e).__name__, e); sys.exit(0)
ts = ts[1:] if len(ts) > 2 else ts
print("MEAN %f" % statistics.mean(ts))
'''

PROFILE = r'''
import sys, io, cProfile, pstats
import importlib.util
spec = importlib.util.spec_from_file_location("w", "workload.py")
w = importlib.util.module_from_spec(spec)
sys.modules["w"] = w
spec.loader.exec_module(w)
if getattr(w, "setup", None) is not None:
    w.setup()
pr = cProfile.Profile()
pr.enable()
try:
    w.workload()
except Exception as e:
    print("WORKLOAD_ERROR", type(e).__name__, e)
pr.disable()
buf = io.StringIO()
pstats.Stats(pr, stream=buf).sort_stats("cumulative").print_stats(15)
print(buf.getvalue()[-3000:])
'''


class Runner(object):
    def __init__(self, repo, python, test_command):
        self.repo = repo
        self.python = python
        self.test_command = test_command
        self.baseline = None

    def env(self):
        path = os.path.dirname(self.python) or "/usr/bin"
        return {"PATH": path + ":/usr/bin:/bin", "HOME": self.repo,
                "TMPDIR": os.path.dirname(self.repo) or "/tmp",
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONWARNINGS": "ignore"}

    def cut(self, out):
        out = out if out.strip() else "(no output)"
        if len(out) <= TOOL_CHARS:
            return out
        return out[:1300] + "\n...[cut]...\n" + out[-1000:]

    def sh(self, command, seconds=240):
        try:
            p = subprocess.run(["/bin/sh", "-c", command], cwd=self.repo, env=self.env(),
                               capture_output=True, text=True, timeout=seconds)
            out = "[exit %d]\n%s" % (p.returncode, (p.stdout + p.stderr).strip())
        except subprocess.TimeoutExpired:
            out = "[timed out after %ds]" % seconds
        except Exception as e:
            out = "[%s: %s]" % (type(e).__name__, e)
        return self.cut(out)

    def py(self, code, seconds):
        return self.sh("%s - <<'PYEOF'\n%s\nPYEOF" % (self.python, code), seconds=seconds)

    def measure(self):
        out = self.py(TIMING, 900)
        if "WORKLOAD_BROKEN" in out:
            return None, out
        m = re.search(r"MEAN ([0-9.eE+-]+)", out)
        return (float(m.group(1)) if m else None), out

    def profile(self):
        return self.py(PROFILE, 900)

    def tests(self):
        return self.sh(self.test_command, 900)

    def changed(self):
        return self.sh("git diff --name-only 2>/dev/null", 30)


def _has_library_change(diff_out):
    """True if a changed file looks like library source (not a test or the workload)."""
    for raw in diff_out.splitlines():
        f = raw.strip()
        if not f or not f.endswith(".py"):
            continue
        if f.startswith("[exit") or f.startswith("[timed") or "->" in f or " " in f:
            continue
        base = os.path.basename(f)
        if base == "workload.py" or "test" in base or "/tests/" in f or f.startswith("tests/"):
            continue
        return True
    return False


def solve(task, llm):
    repo = task["repo_dir"]
    python = task["python"]
    run = Runner(repo, python, task["test_command"])
    user = ("Workload to make faster (saved as workload.py):\n```python\n%s\n```\n"
            "Covering tests that must keep passing: `%s`\n"
            "Call `baseline` first, then `profile`."
            % (task["workload"], task["test_command"]))
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    empty_finish = 0
    benched = False
    for _ in range(MAX_STEPS):
        try:
            msg = llm.chat(messages, tools=TOOLS)
        except Exception:
            break
        calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         "tool_calls": calls or None})
        if not calls:
            messages.append({"role": "user",
                             "content": "Call a tool now: baseline, profile, bash, bench, check or finish."})
            continue
        for c in calls:
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
            except Exception:
                args = {}
            name = c["function"]["name"]
            if name == "finish":
                if not _has_library_change(run.changed()) and empty_finish < 3:
                    empty_finish += 1
                    messages.append({"role": "tool", "tool_call_id": c["id"],
                                     "content": "NOT FINISHED: no library file is changed yet "
                                                "(git diff is empty). Edit the hot library function, "
                                                "call bench, then finish."})
                    continue
                return {"summary": str(args.get("summary", ""))}
            try:
                if name == "bash":
                    content = run.sh(str(args.get("command", "true")))
                elif name == "baseline":
                    t, out = run.measure()
                    run.baseline = t
                    content = ("baseline mean = %.4f s per run" % t) if t else \
                               ("baseline failed:\n" + out[-1200:])
                    content += "\nNow call `profile` to find the hot library function."
                elif name == "bench":
                    t, out = run.measure()
                    if t is None:
                        content = ("Your edits broke the workload:\n" + out[-1200:] +
                                   "\nRevert the last edit: git checkout -- <file>")
                    elif run.baseline:
                        sp = run.baseline / t
                        content = "now = %.4f s, baseline = %.4f s, speedup = %.2fx" % (
                            t, run.baseline, sp)
                        if sp < 1.05:
                            content += "\nThat is not faster. Revert it or try a different idea."
                        elif sp < 1.3:
                            content += "\nSmall gain; try a bigger one, or call `check` then finish."
                        else:
                            content += "\nGood. Call `check` to run the tests, then finish."
                    else:
                        content = "now = %.4f s (call `baseline` for a comparison)" % t
                    benched = True
                elif name == "profile":
                    content = run.profile()
                    content += "\nNow open the hottest library function and make it cheaper."
                elif name == "check":
                    content = run.tests()
                    content += "\nIf anything failed, revert that edit and try another idea."
                else:
                    content = "unknown tool; use bash/baseline/bench/profile/check/finish"
            except Exception as e:
                content = "[%s: %s]" % (type(e).__name__, e)
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": content[:TOOL_CHARS]})
    return {"summary": "step limit"}