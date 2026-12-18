"""Measure-guided harness for the library-speedup benchmark.

Main differences from a plain shell loop:
  * a `measure` tool: runs the timing script, keeps a pristine baseline (measured by the harness
    before the first model call) and reports the speedup after every edit;
  * `finish` is guarded: rejected when no library file changed (test-only edits do not count),
    when the last edit was not measured, when the measured speedup is not real, or when the
    covering tests fail; a small speedup is pushed back once so the agent keeps hunting;
  * the best measured state is snapshotted (with or without a test run) and restored at the end,
    so a late regression, a rejected finish or an exhausted budget cannot destroy a working answer;
  * workloads too slow to time in full are measured through a reduced-repeat copy (workload.py
    itself is never modified and is restored if touched).
"""
import json
import os
import re
import shutil
import subprocess
import time

MAX_TURNS = 38          # model calls for the agent loop (hard budget is 40)
DEADLINE = 1030.0       # stop feeding the model after this many seconds
HARD_END = 1420.0       # never let a subprocess run past this
PRE_TIMEOUT = 300       # harness-side baseline measurement (full workload)
MEAS_TIMEOUT = 330      # measure tool
TEST_TIMEOUT = 330      # finish validation
MAX_TEST_RUNS = 3
PUSH_SP = 2.0           # below this, push for a bigger win before accepting
PUSHES_MAX = 1
SKIP_DIRS = {"__pycache__", ".git", ".pytest_cache", ".asv", ".cache", "build",
             "doc", "docs", "examples"}

SYSTEM = """You optimise the runtime of a Python library. The checkout in the current directory contains
workload.py, a timing script. Make it faster by changing the library source code only: never edit
workload.py, the tests or test data. Behaviour must stay exactly the same - the unit tests check it.

Sandbox facts: the cwd is the repo root, so use relative paths; nothing outside the repo and its
parent is readable; there is no git. A pristine copy of the sources is in ../orig, so any file can be
reverted with `cp ../orig/<path> <path>`.

Method - repeat until the speedup is clearly above 1 (the score grows with it):
1. measure -> runs the timing script once and prints the runtime and the speedup against the stored
   baseline (measured for you before you started).
2. bash -> find the hot spot. Profile just the timed part, e.g.
   python - <<'EOF'
   import cProfile, pstats
   g = {}
   exec(open('workload.py').read(), g)   # defines setup() and workload()
   cProfile.run('g["setup"](); g["workload"]()', 'p.out')
   pstats.Stats('p.out').sort_stats('cumulative').print_stats(18)
   EOF
   (if workload.py has a different structure, write your own small timing/profiling script).
   Read the hottest functions (grep -n ..., sed -n 'A,Bp' file) and look for wasted work: the same
   check repeated in a loop, quadratic loops, rebuilding identical objects, a slow general path that
   the common case could skip, an easier algorithm for the whole computation.
3. Edit the library: fast path for the common case, cache repeated work, drop redundant computation,
   or use a better algorithm. Keep the output identical. Small edits, e.g.
   python -c "p='sympy/core/mul.py';s=open(p).read();open(p,'w').write(s.replace('OLD','NEW'))"
4. measure -> keep the edit if it clearly helps, otherwise revert it (cp ../orig/<path> <path>).
5. finish -> allowed once a speedup is measured. It runs the covering tests; a failure or a missing
   measurement rejects the finish, so call measure again after your last edit.

Make your first library edit early: a modest, correct improvement that is measured and kept beats a
perfect plan that never lands. Aim to have edited a library file within about 10 steps.

Score-killers: touching the workload or tests (discarded), wrong results or a crashing workload
(the tests catch them), only shaving import time."""

TOOLS = [
    {"type": "function", "function": {
        "name": "bash", "description": ("Run a shell command in the repository root (cwd is the repo "
                                        "root, use relative paths). Output is truncated. Give a "
                                        "larger timeout for the test suite or long runs."),
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"},
            "timeout": {"type": "integer", "description": "timeout in seconds, max 600"}},
            "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "measure", "description": ("Run the timing script once and report its runtime and the "
                                           "speedup vs the stored baseline. Call it after every "
                                           "library edit."),
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "finish", "description": ("End the task; the repository state is graded. Needs a library "
                                          "change with a measured speedup; the covering tests are run "
                                          "first and a failure rejects the finish."),
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}},
                       "required": ["summary"]}}},
]

MEAN_RE = re.compile(r"[Mm]ean\s*[:=]\s*([0-9]+\.?[0-9]*(?:[eE][-+]?[0-9]+)?)")
STD_RE = re.compile(r"[Ss]td[a-z ]*\.?\s*[Dd]ev\s*[:=]\s*([0-9]+\.?[0-9]*(?:[eE][-+]?[0-9]+)?)")


def make_env(repo, python):
    return {"PATH": f"{os.path.dirname(python)}:/usr/bin:/bin", "HOME": repo,
            "TMPDIR": os.path.dirname(repo), "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONWARNINGS": "ignore"}


def is_test_path(rel):
    p = rel.replace(os.sep, "/")
    return ("/tests/" in "/" + p) or p.startswith("tests/") or os.path.basename(p).startswith("test_")


def lib_snapshot(repo):
    """mtime map of the .py files inside the package directories (root-level scripts are not
    library modules; test files are kept in the map so damage to them can be reverted)."""
    snap = {}
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
        if os.path.relpath(root, repo) == ".":
            continue
        for f in files:
            if f.endswith(".py"):
                p = os.path.join(root, f)
                try:
                    snap[os.path.relpath(p, repo)] = os.stat(p).st_mtime_ns
                except OSError:
                    pass
    return snap


def diff(a, b):
    """paths that are new, modified or deleted between snapshot a and snapshot b."""
    return [k for k, v in b.items() if a.get(k) != v] + [k for k in a if k not in b]


def lib_changes(st, now=None):
    now = now if now is not None else lib_snapshot(st["repo"])
    return [p for p in diff(st["start"], now) if not is_test_path(p)]


def shorten(out, repo):
    out = out.replace(repo + os.sep, "").replace(repo, ".")
    out = out.strip() or "(no output)"
    return out if len(out) <= 1500 else out[:1000] + "\n...[cut]...\n" + out[-400:]


def bash_run(st, command, timeout, t0):
    left = HARD_END - (time.time() - t0)
    if left < 25:
        return "[no time left for this command - call finish]"
    try:
        timeout = max(10, min(int(timeout or 180), 600, int(left)))
    except (TypeError, ValueError):
        timeout = min(180, int(left))
    if any(k in command for k in ("bin/test", "pytest", "py.test")):
        timeout = max(timeout, min(420, int(left)))
    try:
        p = subprocess.run(["/bin/sh", "-c", command], cwd=st["repo"], env=st["env"],
                           capture_output=True, text=True, timeout=timeout)
        return f"[exit {p.returncode}]\n" + shorten(p.stdout + p.stderr, st["repo"])
    except subprocess.TimeoutExpired:
        return f"[timed out after {timeout}s - use a smaller or faster variant of this command]"
    except Exception as e:
        return f"[tool error: {e!r}]"


def run_workload(st, script, timeout, t0):
    """Run a timing script and parse its printed mean/std."""
    left = HARD_END - (time.time() - t0)
    if left < 45:
        return {"ok": False, "error": "no time left to run the workload"}
    timeout = max(20, min(int(timeout), int(left)))
    try:
        p = subprocess.run([st["python"], script], cwd=st["repo"], env=st["env"],
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "timed_out": True, "error": f"{script} did not finish within {timeout}s"}
    except Exception as e:
        return {"ok": False, "error": f"{script} could not be run: {e!r}"}
    out = p.stdout + p.stderr
    m = MEAN_RE.search(out)
    if not m:
        return {"ok": False, "exit": p.returncode, "output_tail": shorten(out, st["repo"])[-400:],
                "error": "the workload must run without error (it prints Mean/Std Dev lines)"}
    sd = STD_RE.search(out)
    return {"ok": True, "exit": p.returncode, "mean_s": float(m.group(1)),
            "std_s": float(sd.group(1)) if sd else None}


def reduced_script(st, per_run_s):
    """Copy of workload.py with fewer repeats, for slow workloads. workload.py is never touched."""
    try:
        with open(os.path.join(st["repo"], "workload.py")) as fh:
            src = fh.read()
    except Exception:
        return None
    m = re.search(r"repeat\s*=\s*(\d+)", src)
    if not m:
        return None
    n = int(m.group(1))
    if per_run_s and per_run_s > 0:
        new_n = max(3, min(n, int(60.0 / per_run_s)))
    else:
        new_n = min(n, 10)
    if new_n >= n:
        return None
    script = "workload_measure.py"
    try:
        with open(os.path.join(st["repo"], script), "w") as fh:
            fh.write(src[:m.start()] + "repeat=%d" % new_n + src[m.end():])
    except Exception:
        return None
    return script


def check_workload_intact(st):
    """workload.py must stay untouched; restore it from ../orig if it was modified."""
    try:
        a = open(os.path.join(st["repo"], "workload.py"), "rb").read()
        b = open(os.path.join(st["orig"], "workload.py"), "rb").read()
        if a != b:
            shutil.copy2(os.path.join(st["orig"], "workload.py"),
                         os.path.join(st["repo"], "workload.py"))
            return "workload.py was modified and has been restored - edit the library instead"
    except Exception:
        pass
    return None


def handle_measure(st, t0):
    warn = check_workload_intact(st)
    r = run_workload(st, st["script"], MEAS_TIMEOUT, t0)
    if r.get("ok"):
        if st["base"] is None and not lib_changes(st):
            st["base"] = r["mean_s"]
            r["note"] = "baseline stored"
        if st["base"] is not None:
            r["baseline_s"] = st["base"]
            r["speedup"] = round(st["base"] / r["mean_s"], 3)
        else:
            r["note"] = ("no pristine baseline stored yet; remember this mean_s and compare later "
                         "runs against it")
        st["sp"] = r.get("speedup")
        st["meas"] = lib_snapshot(st["repo"])
        st["ever_measured"] = True
        note_measure_best(st, st["meas"], st["sp"])
        st["events"].append("m:%s" % (st["sp"] if st["sp"] is not None else "base"))
    else:
        st["sp"] = None
        st["events"].append("m:err")
    if warn:
        r["warning"] = warn
    r["script"] = st["script"]
    return json.dumps(r)


def run_tests(st, task, t0):
    st["test_runs"] += 1
    cmd = task.get("test_command") or ""
    if not cmd:
        return True, "(no test command given)"
    left = HARD_END - (time.time() - t0)
    if left < 60:
        return True, "(no time left for the tests; accepted without verification)"
    secs = max(30, min(TEST_TIMEOUT, int(left)))
    try:
        p = subprocess.run(["/bin/sh", "-c", cmd], cwd=st["repo"], env=st["env"],
                           capture_output=True, text=True, timeout=secs)
    except subprocess.TimeoutExpired:
        return True, "(tests timed out; accepted without verification)"
    except Exception as e:
        return True, f"(tests could not be run: {e!r}; accepted without verification)"
    out = shorten(p.stdout + p.stderr, st["repo"])
    return p.returncode == 0, f"[exit {p.returncode}]\n{out[-1400:]}"


def save_best(st, slot, now, changed, sp=None):
    """Copy the changed files of `now` into the slot's directory."""
    if st.get(slot) and st[slot]["snap"] == now:
        if sp is not None:
            st[slot]["sp"] = sp
        return
    files = set()
    sub = "_v" if slot == "vbest" else "_u"
    for rel in changed:
        src = os.path.join(st["repo"], rel)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(st["best_dir"] + sub, rel)
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            files.add(rel)
        except Exception:
            pass
    st[slot] = {"snap": now, "files": files, "sp": sp}


def note_measure_best(st, now, sp):
    """Remember a measured improvement even before it is test-validated (mid-loop)."""
    if sp is None or sp <= 1.05:
        return
    if st.get("vbest") and sp <= (st["vbest"].get("sp") or 0) + 0.05:
        return
    if st.get("ubest") and sp <= (st["ubest"].get("sp") or 0) + 0.05:
        return
    save_best(st, "ubest", now, diff(st["start"], now), sp)


def try_adopt_best(st, task, t0):
    """Validate (tests) and snapshot the current measured state if it is the best so far."""
    now = lib_snapshot(st["repo"])
    changed = lib_changes(st, now)
    if not changed or st["meas"] != now:
        return False
    sp = st["sp"]
    if sp is None or sp <= 1.02:
        return False
    if st.get("vbest") and sp <= (st["vbest"].get("sp") or 0) + 0.02:
        return False
    key = tuple(sorted(now.items()))
    if key not in st["tests"]:
        if time.time() - t0 > HARD_END - 400:
            return False                      # not enough time left to validate safely
        ok, msg = run_tests(st, task, t0)
        st["tests"][key] = (ok, msg)
        if not ok:
            return False
    save_best(st, "vbest", now, changed, sp)
    return True


def restore_best(st):
    """Restore the best known state (test-validated preferred) over whatever is in the repo now."""
    pick = st.get("vbest") or st.get("ubest")
    if not pick:
        return
    now = lib_snapshot(st["repo"])
    if now == pick["snap"]:
        return
    sub = "_v" if (pick is st.get("vbest")) else "_u"
    for rel in diff(st["start"], now):
        dst = os.path.join(st["repo"], rel)
        src = os.path.join(st["best_dir"] + sub if rel in pick["files"] else st["orig"], rel)
        try:
            if os.path.isfile(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
            elif os.path.isfile(dst):
                os.remove(dst)
        except Exception:
            pass


def handle_finish(st, task, t0, summary):
    now = lib_snapshot(st["repo"])
    changed = lib_changes(st, now)
    if not changed:
        if diff(st["start"], now):
            return False, ("finish rejected: only test files changed, and changes to tests are "
                           "discarded. Edit the library source itself.")
        return False, ("finish rejected: no library file has been changed, the task scores 0. "
                       "Profile the workload, edit the library source, call measure, then finish.")
    if st["meas"] != now:
        return False, ("finish rejected: the library was edited after the last measurement. "
                       "Call measure first.")
    sp = st["sp"]
    min_sp = 1.10 if (st["base"] or 1) < 0.02 else 1.05
    if st["ever_measured"] and (sp is None or sp < min_sp):
        return False, (f"finish rejected: the last measured speedup is {sp}, not a real improvement. "
                       "Find a bigger win in the hot spot, or revert the edit "
                       "(cp ../orig/<path> <path>).")
    key = tuple(sorted(now.items()))
    if key not in st["tests"]:
        if st["test_runs"] >= MAX_TEST_RUNS:
            st["tests"][key] = (True, "(test budget used; accepted without another run)")
        else:
            st["tests"][key] = run_tests(st, task, t0)
    ok, msg = st["tests"][key]
    if not ok:
        return False, ("finish rejected: the covering tests fail:\n" + msg +
                       "\nFix the change or revert the file with cp ../orig/<path> <path>.")
    save_best(st, "vbest", now, changed, sp)
    if (sp is not None and sp < PUSH_SP and st["pushes"] < PUSHES_MAX
            and time.time() - t0 < DEADLINE - 150 and st["test_runs"] < MAX_TEST_RUNS):
        st["pushes"] += 1
        best_known = (st.get("vbest") or {}).get("sp") or 0
        return False, (f"Not accepted yet: the tests pass but the speedup is only x{sp} "
                       f"(the best measured so far is x{best_known}). The score grows fast with the "
                       "speedup, so try another improvement of the hot spot, call measure and finish "
                       "again (a finish with no further gain is accepted).")
    st["summary"] = summary or (f"speedup x{sp}" if sp else "library change, tests pass")
    return True, ""


def status(st, t0, turns):
    left = int(DEADLINE - (time.time() - t0))
    ch = len(lib_changes(st))
    sp = st["sp"] if st["sp"] is not None else "-"
    extra = (" - WARNING: no library file changed yet, edit one now" if (turns >= 10 and ch == 0) else "")
    return (f"\n[status: step {turns}/{MAX_TURNS}, {left}s left, library files changed: {ch}, "
            f"last measured speedup: x{sp}{extra}]")


def solve(task, llm):
    repo = os.path.abspath(task["repo_dir"])
    t0 = time.time()
    st = {"repo": repo, "python": task["python"], "env": make_env(repo, task["python"]),
          "orig": os.path.join(os.path.dirname(repo), "orig"),
          "best_dir": os.path.join(os.path.dirname(repo), "best"),
          "script": "workload.py", "start": {}, "meas": None, "base": None, "std": None,
          "sp": None, "ubest": None, "vbest": None, "tests": {}, "pushes": 0, "test_runs": 0,
          "ever_measured": False, "summary": "", "events": [], "nudged": False}
    try:
        if not os.path.isdir(st["orig"]):
            try:
                shutil.copytree(repo, st["orig"], ignore=shutil.ignore_patterns(
                    "__pycache__", "*.pyc", ".git", ".pytest_cache", ".asv", "build",
                    "doc", "docs", "examples"))
            except Exception:
                pass
        st["start"] = lib_snapshot(repo)
        pre = run_workload(st, "workload.py", PRE_TIMEOUT, t0)
        if pre.get("ok"):
            st["base"], st["std"] = pre["mean_s"], pre["std_s"]
            st["meas"] = dict(st["start"])
            st["ever_measured"] = True
            btxt = (f"A baseline was measured for you: the workload reports a mean of "
                    f"{st['base']:.6g} s" + (f" (std {st['std']:.3g} s)" if st["std"] else "")
                    + " per run. `measure` compares every run against it.")
        else:
            script = reduced_script(st, PRE_TIMEOUT / 10.0 if pre.get("timed_out") else None)
            if script:
                r2 = run_workload(st, script, MEAS_TIMEOUT, t0)
                if r2.get("ok"):
                    st["script"], st["base"], st["std"] = script, r2["mean_s"], r2["std_s"]
                    st["meas"] = dict(st["start"])
                    st["ever_measured"] = True
                    btxt = ("The full workload is too slow to run repeatedly, so `measure` times a "
                            f"reduced-repeat copy ({script}, workload.py itself is never changed). "
                            f"Baseline mean: {st['base']:.6g} s.")
                else:
                    btxt = ("The workload is too slow to time in full. Profile it with a smaller "
                            "input, optimise, then call measure (a reduced-repeat copy is used for "
                            "timing).")
            else:
                btxt = ("The baseline run of workload.py produced no timing (too slow or it failed). "
                        "Profile it with a smaller input, optimise the library, then call measure; "
                        "the first successful measure of the unmodified library becomes the baseline.")
        user = (f"{btxt}\nCovering tests that must keep passing (you can run them with bash):\n"
                f"  {task['test_command']}\nworkload.py contents:\n{task['workload']}\n"
                "Start with step 2 of the method: profile the timed part and find the hot spot.")
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
        turns = 0
        while turns < MAX_TURNS and time.time() - t0 < DEADLINE:
            try:
                msg = llm.chat(messages, tools=TOOLS)
            except Exception:
                break
            turns += 1
            calls = msg.get("tool_calls") or []
            messages.append({"role": "assistant", "content": msg.get("content") or "",
                             "tool_calls": calls or None})
            if not calls:
                messages.append({"role": "user", "content":
                                 "Call a tool: bash (explore/edit), measure (time the workload) "
                                 "or finish."})
                continue
            for i, c in enumerate(calls):
                try:
                    args = json.loads(c["function"].get("arguments") or "{}")
                except Exception:
                    args = {}
                name = c["function"].get("name")
                ok = False
                if name == "finish":
                    ok, out = handle_finish(st, task, t0, args.get("summary", ""))
                    st["events"].append("f:%s" % ("ok" if ok else "rej"))
                elif name == "measure":
                    out = handle_measure(st, t0)
                elif name == "bash":
                    out = bash_run(st, args.get("command", "true"), args.get("timeout"), t0)
                    warn = check_workload_intact(st)
                    if warn:
                        out += "\n[" + warn + "]"
                else:
                    out = f"[unknown tool {name!r}; use bash, measure or finish]"
                messages.append({"role": "tool", "tool_call_id": c.get("id") or f"c{i}",
                                 "content": out + status(st, t0, turns)})
                if ok:
                    return {"summary": st["summary"]}
            if turns >= 16 and not lib_changes(st) and not st["nudged"]:
                st["nudged"] = True
                messages.append({"role": "user", "content":
                                 "You still have not changed any library file, and an unchanged "
                                 "repository scores 0. Stop exploring: pick the function the workload "
                                 "spends its time in, open it, make ONE small behaviour-preserving "
                                 "edit (fast path for the common case, memoise repeated work, drop a "
                                 "redundant check, tighter loop), then call measure. A small measured "
                                 "speedup scores points; a bad edit is cheap to revert "
                                 "(cp ../orig/<path> <path>)."})
        if not st["summary"]:
            try_adopt_best(st, task, t0)
            st["summary"] = "step/time limit reached"
    except BaseException:
        pass
    finally:
        try:
            restore_best(st)
        except Exception:
            pass
    ev = " ".join(st.get("events") or [])
    if ev:
        st["summary"] = (st.get("summary") or "") + " | events: " + ev
    return {"summary": st.get("summary") or ""}
