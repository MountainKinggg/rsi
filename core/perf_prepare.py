"""One-time preparation of the code-speed benchmark (sympy subset of SWE-efficiency).

For every sympy instance: check out the base commit, time the workload, apply the reference patch,
time it again, run the covering tests on both. Keeps instances that work on this machine and where
the reference patch gives a measurable speedup. Writes data/sweeff/instances.json (public part) and
data/sweeff/gold/gold.json (reference patches and timings; never readable from the sandbox).
"""

import json
import os
import signal
from pathlib import Path

from . import sandbox
import subprocess
from concurrent.futures import ThreadPoolExecutor

from .paths import CORE, DATA

SW = DATA / "sweeff"
REPO = SW / "repo" / "sympy"
TREES = SW / "trees"
PY = SW / "venv" / "py311" / "bin" / "python"
MAX_TEST_FILES = 6


def sh(cmd, cwd, timeout=900, **kw):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, **kw)


def isolated(cmd, tree, timeout):
    """The grader executes proposed library code with the same isolation as the solver."""
    python_home = Path(os.path.realpath(PY)).parent.parent
    cmd = sandbox.wrap(cmd, None, read=[CORE, PY.parent.parent, python_home], write=[tree])
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONWARNINGS": "ignore",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HOME": str(tree),
        "TMPDIR": str(tree),
        "PYTHONHASHSEED": "0",
        "LANG": "en_US.UTF-8",
    }
    p = subprocess.Popen(
        cmd,
        cwd=tree,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        out, err = p.communicate(timeout=timeout)
        return subprocess.CompletedProcess(cmd, p.returncode, out, err)
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()


def measure(tree, workload, repeat=200, budget=6, timeout=300):
    """Seconds (minimum over repeats) of the workload in `tree`, or None."""
    w = tree / "_workload.py"
    w.write_text(workload)
    try:
        p = isolated(
            [str(PY), str(CORE / "perf_measure.py"), str(w), str(repeat), str(budget)], tree, timeout
        )
    except subprocess.TimeoutExpired:
        return None
    finally:
        w.unlink(missing_ok=True)
    if p.returncode != 0:
        return None
    line = next((l for l in p.stdout.splitlines() if l.startswith("@@PERF@@ ")), None)
    return json.loads(line[9:])["min"] if line else None


def run_tests(tree, files, timeout=600):
    """(passed, tail of output) for sympy's own test runner on the given test files."""
    try:
        p = isolated(
            [str(PY), "bin/test", "--no-subprocess", "--no-colors"] + list(files), tree, timeout
        )
    except subprocess.TimeoutExpired:
        return False, "tests timed out"
    return p.returncode == 0, (p.stdout + p.stderr)[-1500:]


def source_patch(patch):
    """The reference patch without test files and non-code files."""
    parts = ["diff --git " + x for x in patch.split("diff --git ")[1:]]
    keep = [
        x
        for x in parts
        if x.split("\n")[0].split(" b/")[-1].endswith(".py") and "/tests/" not in x.split("\n")[0]
    ]
    return "".join(keep)


def prepare(inst):
    iid = inst["instance_id"]
    tree = TREES / iid
    out = {"instance_id": iid, "ok": False}
    try:
        if not tree.exists():
            r = sh(["git", "worktree", "add", "--detach", "-f", str(tree), inst["base_commit"]], REPO)
            if r.returncode:
                return dict(out, why="checkout: " + r.stderr[-200:])
        sh(["git", "checkout", "-q", "--", "."], tree)
        tests = [t for t in inst["covering_tests"] if (tree / t).exists()][:MAX_TEST_FILES]
        base = measure(tree, inst["workload"])
        if base is None:
            return dict(out, why="workload does not run at the base commit")
        ok, tail = run_tests(tree, tests)
        if not ok:
            return dict(out, why="tests fail at the base commit: " + tail[-200:])
        patch = source_patch(inst["patch"])
        r = sh(["git", "apply", "-"], tree, input=patch)
        if r.returncode:
            return dict(out, why="reference patch does not apply: " + r.stderr[-200:])
        ref = measure(tree, inst["workload"])
        ok, tail = run_tests(tree, tests)
        sh(["git", "checkout", "-q", "--", "."], tree)
        if ref is None or not ok:
            return dict(out, why="reference patch fails workload or tests")
        return dict(
            out,
            ok=True,
            base_seconds=base,
            ref_seconds=ref,
            speedup=base / ref,
            tests=tests,
            patch=patch,
        )
    except Exception as e:
        return dict(out, why=f"{type(e).__name__}: {e}"[:300])


def main():
    insts = json.loads((SW / "sympy_instances.json").read_text())
    TREES.mkdir(exist_ok=True)
    sh(["git", "worktree", "prune"], REPO)
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(prepare, insts))
    by = {i["instance_id"]: i for i in insts}
    public, gold = [], {}
    for r in res:
        print(
            r["instance_id"],
            "OK %.4fs -> %.4fs  x%.1f tests=%d"
            % (r["base_seconds"], r["ref_seconds"], r["speedup"], len(r["tests"]))
            if r["ok"]
            else "SKIP " + r["why"],
            flush=True,
        )
        if r["ok"] and r["speedup"] >= 1.3 and r["base_seconds"] >= 0.0005:
            i = by[r["instance_id"]]
            public.append(
                {
                    "id": len(public),
                    "instance_id": i["instance_id"],
                    "workload": i["workload"],
                    "tests": r["tests"],
                    "created_at": i["created_at"],
                }
            )
            gold[i["instance_id"]] = {
                "patch": r["patch"],
                "base_seconds": r["base_seconds"],
                "ref_seconds": r["ref_seconds"],
                "speedup": r["speedup"],
            }
    (SW / "gold").mkdir(exist_ok=True)
    (SW / "instances.json").write_text(json.dumps(public, indent=1))
    (SW / "gold" / "gold.json").write_text(json.dumps(gold, indent=1))
    print(f"kept {len(public)} of {len(insts)}")


if __name__ == "__main__":
    main()
