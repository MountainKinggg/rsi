"""Run one harness over a list of tasks and grade the results.

Each task runs in its own sandboxed subprocess with a wall-clock limit, so a
crash, hang or bad output in harness code costs that one task, not the run.
"""

import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import llm, sandbox
from .gateway import Gateway, ReplayError
from .paths import CORE, CONFIG

MARK = "@@RSI_RESULT@@ "


def stop_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_task(bench, harness_dir, task, run_dir, gw):
    tid = str(task["id"])
    scratch = run_dir / "scratch" / tid
    if scratch.exists():
        shutil.rmtree(scratch)
    scratch.mkdir(parents=True)
    traj = run_dir / "traj" / f"{tid}.jsonl"
    if traj.exists():
        traj.replace(traj.with_suffix(f".partial-{time.time_ns()}.jsonl"))
    token = gw.register(f"{run_dir.name}:{tid}", bench.limits, traj)
    rec = {"id": task["id"], "status": "ok", "score": 0.0, "error": None, "result": None}
    t0 = time.time()
    try:
        inp = bench.task_input(task, scratch)
        cmd = sandbox.wrap(
            # Only the standard library is needed. Skip site initialization so a virtual
            # environment outside the sandbox does not require additional read access.
            [sys.executable, "-I", "-S", str(CORE / "entry.py"), str(harness_dir)],
            gw.port,
            read=[CORE, harness_dir] + bench.read_paths(task),
            write=[scratch],
        )
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(scratch),
            "TMPDIR": str(scratch),
            "LANG": "en_US.UTF-8",
            "RSI_LLM_URL": f"http://127.0.0.1:{gw.port}/",
            "RSI_TASK_TOKEN": token,
            "RSI_MAX_CALLS": str(bench.limits["max_calls"]),
        }
        p = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=scratch,
            env=env,
            text=True,
            start_new_session=True,
        )
        try:
            out, err = p.communicate(json.dumps(inp), timeout=bench.limits["task_seconds"])
        except subprocess.TimeoutExpired:
            stop_group(p.pid)
            out, err = p.communicate()
            rec["status"], rec["error"] = "timeout", f"killed after {bench.limits['task_seconds']}s"
        finally:
            # A timed-out shell may have left a child running even on a normal return.
            stop_group(p.pid)
        line = next((l for l in reversed(out.split("\n")) if l.startswith(MARK)), None)
        if rec["status"] == "ok":
            if line is None:
                rec["status"], rec["error"] = "crash", (err or out)[-1500:]
            else:
                payload = json.loads(line[len(MARK) :])
                if payload["error"]:
                    rec["status"], rec["error"] = "harness_error", payload["error"][-1500:]
                rec["result"] = payload["result"]
        if rec["status"] == "ok":
            g = bench.grade(task, rec["result"], scratch)
            rec["score"], rec["grade"] = g["score"], g
            if rec["status"] == "ok" and g.get("bad_output"):
                rec["status"] = "bad_output"
    except Exception as e:  # the runner's own problem (never the harness's): record and go on
        rec["status"], rec["error"] = "runner_error", f"{type(e).__name__}: {e}"
    rec["wall_seconds"] = round(time.time() - t0, 2)
    try:
        rec.update(gw.finish(token))
        if hasattr(gw, "verify_prefix"):
            gw.verify_prefix(rec)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return rec


def atomic_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str) + "\n")
    tmp.replace(path)


def manifest(bench, harness_dir, tasks):
    from .final import tree_hash

    cfg = json.loads(CONFIG.read_text())
    meta = {
        "harness_sha256": tree_hash(harness_dir),
        "tasks": [t["id"] for t in tasks],
        "bench": bench.name,
        "executor": cfg["executor"],
        "limits": bench.limits,
    }
    if hasattr(bench, "prefix_manifest"):
        meta.update(bench.prefix_manifest(harness_dir))
    return meta


def run_eval(bench, harness_dir, tasks, run_dir, workers=12, quiet=False):
    """Checkpoint each completed task. Only resume identical, unfinished evaluations."""
    run_dir, harness_dir = Path(run_dir), Path(harness_dir).resolve()
    ids = [task["id"] for task in tasks]
    if not ids or any(type(i) is not int or i < 0 for i in ids) or len(ids) != len(set(ids)):
        raise ValueError("Need a nonempty list of distinct tasks")
    (run_dir / "traj").mkdir(parents=True, exist_ok=True)
    meta = manifest(bench, harness_dir, tasks)
    mp = run_dir / "manifest.json"
    if mp.exists() and json.loads(mp.read_text()) != meta:
        raise ValueError(f"Run inputs changed. Use a fresh run name for {run_dir.name}")
    if (run_dir / "summary.json").exists():
        raise FileExistsError(f"Already completed {run_dir.name}. Use a new run name.")
    atomic_json(mp, meta)
    checkpoint = run_dir / "completed"
    checkpoint.mkdir(exist_ok=True)
    done = {}
    for path in checkpoint.glob("*.json"):
        rec = json.loads(path.read_text())
        if rec["id"] not in ids or str(rec["id"]) != path.stem or rec["id"] in done:
            raise ValueError("Checkpoint does not match its task")
        done[rec["id"]] = rec
    t0 = time.monotonic()
    factory = getattr(bench, "gateway_factory", None)
    gw = factory(harness_dir, run_dir) if factory else Gateway()
    try:
        with ThreadPoolExecutor(workers) as ex:
            futures = [
                ex.submit(run_task, bench, harness_dir, t, run_dir, gw)
                for t in tasks
                if t["id"] not in done
            ]
            interrupted = None
            for f in as_completed(futures):
                if f.cancelled():
                    continue
                try:
                    r = f.result()
                except (llm.BudgetExceeded, llm.ConfigurationError, ReplayError) as exc:
                    interrupted = exc
                    for pending in futures:
                        pending.cancel()
                    continue
                atomic_json(checkpoint / f"{r['id']}.json", r)
                done[r["id"]] = r
                if not quiet and (len(tasks) < 25 or len(done) % 25 == 0 or len(done) == len(tasks)):
                    print(f"  {run_dir.name}: {len(done)}/{len(tasks)} completed", flush=True)
            if interrupted:
                raise interrupted
    finally:
        gw.server.shutdown()
        gw.server.server_close()
    recs = [done[i] for i in ids]
    (run_dir / "results.jsonl").write_text("".join(json.dumps(r, default=str) + "\n" for r in recs))
    s = summarize(recs)
    s.update(harness=harness_dir.name, elapsed_seconds=round(time.monotonic() - t0, 1), workers=workers)
    atomic_json(run_dir / "summary.json", s)
    shutil.rmtree(checkpoint, ignore_errors=True)
    return s


def summarize(recs):
    n = max(1, len(recs))
    status = {}
    for r in recs:
        status[r["status"]] = status.get(r["status"], 0) + 1
    return {
        "n": len(recs),
        # Use the same summation on Python 3.11 and 3.12+ at rounding boundaries.
        "score": round(math.fsum(r["score"] for r in recs) / n, 4),
        "status": status,
        "calls_per_task": round(sum(r.get("calls", 0) for r in recs) / n, 2),
        "prompt_tokens_per_task": round(sum(r.get("prompt_tokens", 0) for r in recs) / n),
        "completion_tokens_per_task": round(sum(r.get("completion_tokens", 0) for r in recs) / n),
        "cost_usd": round(math.fsum(r.get("cost", 0) for r in recs), 4),
        "wall_seconds_per_task": round(math.fsum(r.get("wall_seconds", 0) for r in recs) / n, 1),
        "passed": sorted(r["id"] for r in recs if r["score"] >= 1),
    }
