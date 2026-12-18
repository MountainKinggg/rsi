"""Paired last-turn intervention on the original g02 training trajectories.

Rebuild the first eleven tool interactions with SQLite. The executor generates just
the last action. Both arms use identical earlier tool calls and blank assistant prose.
"""

import argparse
import hashlib
import json
import random
import tempfile
from collections import Counter
from pathlib import Path

from core import runner
from core.bench_bird import Bird
from core.evidence import paired, records, summarize_arm
from core.final import tree_hash, verify_frozen
from core.paths import HARNESSES, HISTORY, ROOT, RUNS
from core.trace_audit import chosen_action

TRAIN = "bird-g02-train2-r1"
PLAN = HISTORY / "sql-last-turn.json"
SOLVER = HARNESSES / "bird" / "g02"
ORDER = ("free", "submit")
WRAPPER = """
import hashlib

class Replay:
    def __init__(self,actions,model):
        self.actions=actions
        self.model=model
        self.index=0
        self.prefix=None

    def chat(self,messages,tools=None,**kwargs):
        self.index+=1
        if self.index<=len(self.actions):
            return self.actions[self.index-1]
        if self.index!=12:
            raise RuntimeError("Expected one new inference at turn 12")
        base=messages[:-1] if messages[-1]["role"]=="user" else messages
        self.prefix=hashlib.sha256(json.dumps(base,sort_keys=True).encode()).hexdigest()
        return self.model.chat(messages,tools=tools,**kwargs)

def solve(task,llm):
    replay=Replay(task.pop("prior_calls"),llm)
    result=execute_policy(task,replay)
    result.update(prefix_sha256=replay.prefix,turns=replay.index)
    return result
"""


def selection():
    source = records(TRAIN)
    allowed = json.loads((ROOT / "splits/bird_splits.json").read_text())["train2"]
    if set(source) != set(allowed):
        raise ValueError("Use training transcripts only")
    return sorted(i for i, r in source.items() if r["calls"] == 12)


def prefix(tid):
    # Use only the observable calls in turns 1 through 11. Exclude all grades and assistant prose.
    if tid not in selection():
        raise ValueError("Not a training prefix in the original study")
    lines = (RUNS / TRAIN / "traj" / f"{tid}.jsonl").read_text().splitlines()
    if len(lines) != 12:
        raise ValueError("Incomplete or repeated source trajectory")
    actions = []
    for k, line in enumerate(lines[:11], 1):
        calls = []
        for j, tool in enumerate(json.loads(line)["response"].get("tool_calls") or []):
            f = tool["function"]
            calls.append(
                {
                    "id": f"call_{k}_{j}",
                    "type": "function",
                    "function": {"name": f["name"], "arguments": f["arguments"]},
                }
            )
        if not calls:
            raise ValueError(f"Missing action in prefix {tid}")
        actions.append({"role": "assistant", "content": "", "tool_calls": calls})
    return actions


def variant(arm):
    src = (
        (SOLVER / "harness.py")
        .read_text()
        .replace("def solve(task, llm):", "def execute_policy(task, llm):")
    )
    if arm == "free":
        start = src.index("            if step == MAX_STEPS - 1:")
        end = src.index("        except Exception:", start)
        src = src[:start] + "            msg = llm.chat(messages, tools=TOOLS)\n" + src[end:]
    elif arm != "submit":
        raise ValueError(arm)
    return src + "\n" + WRAPPER


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def make_plan():
    ids = selection()
    expected = verify_frozen(HARNESSES / "bird" / "final")["sha256"]
    if tree_hash(SOLVER) != expected:
        raise ValueError("Expected the frozen g02 source")
    return {
        "purpose": "Post-selection training diagnostic only. Neither labels nor outcomes can select a solver.",
        "cohort": "All g02 train2 attempts reaching turn twelve. Replay calls 1 to 11 without assistant prose.",
        "change": "At turn twelve only, give both tools or a final-turn instruction with submit only.",
        "outcome": "Mean execution accuracy on identical training prefixes. Average repeats before bootstrapping.",
        "limits": "This estimates the combined last-turn intervention for this selected cohort. It cannot identify the effect of column metadata or the overall holdout effect.",
        "source": TRAIN,
        "ids": ids,
        "repeats": 3,
        "order": [["free", "submit"], ["submit", "free"], ["free", "submit"]],
        "prefix_sha256": digest({i: prefix(i) for i in ids}),
        "source_sha256": expected,
        "variant_sha256": {a: hashlib.sha256(variant(a).encode()).hexdigest() for a in ORDER},
    }


def label(arm, k):
    return f"study-bird-last-{arm}-r{k}"


class Continuation(Bird):
    def task_input(self, task, scratch):
        inp = super().task_input(task, scratch)
        inp["prior_calls"] = prefix(task["id"])
        return inp


def check_plan():
    plan = json.loads(PLAN.read_text())
    if plan != make_plan():
        raise ValueError("Study configuration or earlier tool calls changed")
    return plan


def run(workers):
    plan = check_plan()
    bench = Continuation()
    if not set(plan["ids"]) <= set(bench.splits["train2"]):
        raise ValueError("The diagnostic requires the recorded SQL training split")
    with tempfile.TemporaryDirectory(prefix=".last-turn-", dir=ROOT) as tmp:
        for k, order in enumerate(plan["order"], 1):
            ids = plan["ids"][:]
            random.Random(2026 + k).shuffle(ids)
            for arm in order:
                folder = Path(tmp) / arm
                folder.mkdir(exist_ok=True)
                (folder / "harness.py").write_text(variant(arm))
                out = RUNS / label(arm, k)
                if (out / "summary.json").exists():
                    continue
                print("Evaluating", out.name, flush=True)
                runner.run_eval(bench, folder, bench.tasks(ids), out, workers)
    print(json.dumps(replay(), indent=1))


def replay():
    plan = check_plan()
    all_runs = {a: [] for a in ORDER}
    prefixes = {}
    paths = {a: Counter() for a in ORDER}
    for arm in ORDER:
        for k in range(1, plan["repeats"] + 1):
            name = label(arm, k)
            rows = records(name)
            summary = json.loads((RUNS / name / "summary.json").read_text())
            if any(
                summary.get(key) != value
                for key, value in runner.summarize(list(rows.values())).items()
            ):
                raise ValueError(f"Study summary does not match records for {name}")
            if set(rows) != set(plan["ids"]):
                raise ValueError("Wrong last-turn study inputs")
            manifest = json.loads((RUNS / name / "manifest.json").read_text())
            expected = hashlib.sha256(b"harness.py\0" + variant(arm).encode()).hexdigest()
            if manifest["harness_sha256"] != expected or manifest["tasks"] != list(rows):
                raise ValueError("Wrong last-turn study manifest")
            for i, row in rows.items():
                if row["score"] != (row.get("grade") or {}).get("score", 0) or row["score"] not in (
                    0,
                    1,
                ):
                    raise ValueError("Last-turn task score mismatch")
                result = row.get("result") or {}
                checksum = result.get("prefix_sha256")
                if result.get("turns") != 12 or row["calls"] != 1 or not checksum:
                    raise ValueError(f"Failed to rebuild the first eleven turns for {name}/{i}")
                if prefixes.setdefault(i, checksum) != checksum:
                    raise ValueError(f"Changed prefix for {i}")
                if row.get("errors", 0):
                    paths[arm]["api_error"] += 1
                    continue
                trace = list(map(json.loads, (RUNS / name / "traj" / f"{i}.jsonl").open()))
                if len(trace) != 1:
                    raise ValueError("Expected one model message")
                route = (
                    chosen_action(trace, row, 1)["path"]
                    if row.get("grade", {}).get("sql")
                    else "unmatched"
                )
                paths[arm][route] += 1
            all_runs[arm].append(rows)
    return {
        "cohort": len(prefixes),
        "repeats": plan["repeats"],
        "paths": {a: dict(c) for a, c in paths.items()},
        "arms": {a: summarize_arm(r) for a, r in all_runs.items()},
        "paired": paired(all_runs["free"], all_runs["submit"]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", help="Make new model requests for unfinished arms"
    )
    parser.add_argument("--workers", type=int, default=6)
    opts = parser.parse_args()
    if opts.live:
        run(opts.workers)
    else:
        print(json.dumps(replay(), indent=1))
