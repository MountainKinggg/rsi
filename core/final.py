"""Freeze an immutable snapshot. Evaluate Qwen on three repeats or start a separate live replay."""

import hashlib
import json
import shutil
import re
import statistics
import time

from .improve import Loop
from .paths import RUNS, ROOT
from .runner import atomic_json

REPEATS = 3


def tree_hash(d):
    h = hashlib.sha256()
    for p in sorted(
        x
        for x in d.rglob("*")
        if x.is_file() and "__pycache__" not in x.parts and x.name != "FROZEN.json"
    ):
        h.update(str(p.relative_to(d)).encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def freeze(bench, name="final", activate=True):
    loop = Loop(bench)
    best, dst = loop.state["best"], loop.hdir(name)
    if not re.fullmatch("final[0-9]*", name):
        raise ValueError("Use final, final2, etc. to preserve the recorded versions")
    source = loop.hdir(best)
    if not (source / "harness.py").is_file():
        raise ValueError("Best harness missing")
    if dst.exists():
        info = verify_frozen(dst)
        if info["source"] != best or info["sha256"] != tree_hash(source):
            raise FileExistsError("Frozen snapshots are immutable. Choose another --name.")
    else:
        shutil.copytree(source, dst, ignore=shutil.ignore_patterns("__pycache__"))
        info = {
            "source": best,
            "sha256": tree_hash(dst),
            "frozen_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        atomic_json(dst / "FROZEN.json", info)
    if activate:
        loop.state["final"] = name
        atomic_json(loop.state_path, loop.state)
    print("frozen", name, info)
    return info


def verify_frozen(path):
    if not (path / "FROZEN.json").is_file() or not (path / "harness.py").is_file():
        raise ValueError(f"Missing frozen harness at {path}")
    metadata = json.loads((path / "FROZEN.json").read_text())
    if tree_hash(path) != metadata["sha256"]:
        raise ValueError(f"Frozen code changed at {path}")
    return metadata


def measure(bench, workers, harnesses=None, splits=None, repeats=REPEATS, output=RUNS):
    loop = Loop(bench, workers=workers, output=output)
    name = loop.state.get("final", "final")
    names = [name]
    verify_frozen(loop.hdir(name))
    for candidate in harnesses or []:
        if candidate.startswith("final"):
            verify_frozen(loop.hdir(candidate))
    rows = []
    for split in splits or bench.heldout:
        for h in harnesses or [bench.baseline] + names:
            ss = [loop.run(h, split, k)[0] for k in range(1, repeats + 1)]
            rows.append(row(h, split, ss))
    return rows


def row(harness, split, ss):
    sc = [s["score"] for s in ss]
    mean = lambda key: statistics.mean(s[key] for s in ss)
    bad = sum(v for s in ss for k, v in s["status"].items() if k != "ok")
    return {
        "harness": harness,
        "split": split,
        "n": ss[0]["n"],
        "runs": len(ss),
        "scores": sc,
        "mean": round(statistics.mean(sc), 4),
        "sd": round(statistics.stdev(sc), 4) if len(sc) > 1 else 0.0,
        "calls": round(mean("calls_per_task"), 2),
        "prompt_tokens": round(mean("prompt_tokens_per_task")),
        "completion_tokens": round(mean("completion_tokens_per_task")),
        "seconds": round(mean("wall_seconds_per_task"), 1),
        "usd_per_task": round(statistics.mean(s["cost_usd"] / s["n"] for s in ss), 5),
        "not_ok_tasks": bad,
    }


def table(rows):
    out = [
        f"{'harness':12} {'split':12} {'n':>4} {'mean':>6} {'sd':>6}  {'runs':22} {'calls':>6} {'in tok':>8} {'out tok':>8} {'sec':>6} {'$/task':>8} {'not ok':>6}"
    ]
    for r in rows:
        out.append(
            f"{r['harness']:12} {r['split']:12} {r['n']:4d} {r['mean']:6.3f} {r['sd']:6.3f}  "
            f"{' '.join(f'{x:.3f}' for x in r['scores']):22} {r['calls']:6.2f} {r['prompt_tokens']:8d} "
            f"{r['completion_tokens']:8d} {r['seconds']:6.1f} {r['usd_per_task']:8.5f} {r['not_ok_tasks']:6d}"
        )
    return "\n".join(out)


def add_parser(sub):
    from .cli import get_bench

    def cmd_final(a):
        output = RUNS
        if a.fresh or a.resume:
            label = a.resume or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            if not re.fullmatch("[A-Za-z0-9_-]+", label):
                raise ValueError("Invalid replay label")
            output = ROOT / "replays" / label
            if a.resume and not output.is_dir():
                raise FileNotFoundError(output)
            output.mkdir(parents=True, exist_ok=bool(a.resume))
            print(f"Live replay in {output.relative_to(ROOT)}", flush=True)
        for key in ["bird", "perf"] if a.bench == "all" else [a.bench]:
            bench = get_bench(key)
            selected = None
            if key == "bird" and a.sql_version != "original":
                from .paths import HISTORY

                receipt = HISTORY / "transfer-frozen.json"
                if receipt.exists():
                    from diagnostics.transfer import verify_followup

                    trial = verify_followup()["name"]
                    selected = (
                        [bench.baseline] + (["final"] if a.sql_version == "all" else []) + [trial]
                    )
                    if output == RUNS:
                        from .prefix import SharedFirstStage

                        bench = SharedFirstStage(holdout=True)
                elif a.sql_version == "review":
                    raise ValueError("No confirmed SQL follow-up has been frozen")
            rows = measure(
                bench, a.workers or (12 if key == "bird" else 4), harnesses=selected, output=output
            )
            atomic_json(output / f"final-{key}.json", rows)
            print(table(rows))

    f = sub.add_parser("freeze", help="copy the best harness to harnesses/<bench>/final")
    f.add_argument("--bench", required=True, choices=["bird", "perf"])
    f.add_argument("--name", default="final")
    f.set_defaults(fn=lambda a: freeze(get_bench(a.bench), a.name))
    p = sub.add_parser("final", help="baseline vs frozen harness on the held-out splits, 3 runs each")
    p.add_argument("--bench", required=True, choices=["bird", "perf", "all"])
    p.add_argument("--workers", type=int)
    p.add_argument(
        "--sql-version",
        choices=("all", "original", "review"),
        default="all",
        help="include the original SQL freeze, a separately confirmed reviewer, or both when present",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--fresh", action="store_true", help="start a separate live run, ignoring all archived scores"
    )
    mode.add_argument("--resume", metavar="LABEL", help="continue an interrupted live replay")
    p.set_defaults(fn=cmd_final)
