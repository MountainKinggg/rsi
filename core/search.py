"""Budgeted policy search. A failed development screen cannot be rerun as a new decision."""

import json
import random
import re
from collections import Counter

from . import llm, runner
from .agent import ImproverAgent
from .evidence import records, summarize_arm
from .final import tree_hash
from .improve import Loop
from .paths import RUNS
from .policy import propose, build
from .revise import revise


def training_ids(bench):
    ids = bench.splits[bench.train_split]
    return sorted(random.Random(2026).sample(ids, min(32, len(ids)))) if bench.name == "bird" else ids


def pilot(loop, candidate):
    b = loop.bench
    suffix = "gate" if b.name == "bird" else "train-r1"
    name = f"{b.name}-{candidate}-{suffix}"
    path = RUNS / name
    ids = training_ids(b)
    tasks = b.tasks(ids)
    if not (path / "summary.json").exists():
        runner.run_eval(b, loop.hdir(candidate), tasks, path, loop.workers)
    mp = path / "manifest.json"
    if mp.exists() and json.loads(mp.read_text()) != runner.manifest(b, loop.hdir(candidate), tasks):
        raise ValueError("Cannot reuse a pilot with a different policy or task sample")
    data = records(name)
    if set(data) != set(ids):
        raise ValueError("Training pilot covers the wrong tasks")
    return data


def screen(loop, candidate):
    if not re.fullmatch(r"g\d{2,3}[a-z]?", candidate):
        raise ValueError("invalid generation name")
    b = loop.bench
    n = int(re.search(r"\d+", candidate).group())
    if n <= loop.state["round"] or any(e["candidate"] == candidate for e in loop.experiments()):
        raise ValueError("Decision already made. Submit a new generation.")
    parent = loop.state["best"]
    log = loop.hist / "policies" / f"g{n:02d}.json"
    design = json.loads(log.read_text())
    proposal = design["proposal"]
    source = design.get("source") or design.get("parent")
    if design.get("candidate") != f"g{n:02d}":
        raise ValueError("Mismatch between candidate and policy record")
    if (
        proposal.get("policy")
        and json.loads((loop.hdir(candidate) / "policy.json").read_text()) != proposal["policy"]
    ):
        raise ValueError("The installed policy differs from the recorded proposal")
    agent = ImproverAgent(loop, parent, candidate, n)
    issue = agent.preflight()
    if issue:
        raise ValueError(issue)
    data = pilot(loop, candidate)
    base = {i: agent.recs[i] for i in data}
    a, c = summarize_arm([base]), summarize_arm([data])
    details = proposal.get("change") or json.dumps(proposal.get("policy"), ensure_ascii=False)
    exp = {
        "round": n,
        "candidate": candidate,
        "parent": parent,
        "sha256": tree_hash(loop.hdir(candidate)),
        "proposal_source": source,
        "files_changed": loop.diff_files(parent, candidate),
        "proposal": {
            "hypothesis": proposal["diagnosis"],
            "expected": proposal["prediction"],
            "change": details,
        },
        "pilot": {"parent": a, "candidate": c},
    }
    unsafe = sum(r["status"] != "ok" for r in data.values()) >= 2
    improves = (
        c["mean"] >= a["mean"]
        if b.name == "bird"
        else (
            sum(r["score"] > 0 for r in data.values()) > sum(r["score"] > 0 for r in base.values())
            and c["cost"] < a["cost"]
        )
        or c["mean"] > a["mean"]
    )
    if unsafe or not improves:
        outcome, reason = "rejected", "pilot errors" if unsafe else "no training improvement"
    else:
        outcome, reason = loop.decide(parent, candidate, exp)
    exp.update(decision=outcome, reason=reason)
    where = "development" if "measured" in exp else "training"
    exp["lesson"] = (
        f"The training sample moved from {a['mean']:.4f} to {c['mean']:.4f} "
        f"with {c['calls']:.2f} calls per task. The {where} decision was {outcome} ({reason}). "
        f"Observed training outcomes were {json.dumps(c['outcomes'], sort_keys=True)}."
    )
    if b.name == "perf":
        observed = trial_summary(data)
        exp["pilot_diagnostics"] = observed
        exp["lesson"] += (
            " Training attempts by outcome: " + json.dumps(observed["attempts"], sort_keys=True) + "."
        )
    loop.record(exp)
    return exp


def trial_summary(data):
    """Keep a compact account of why edits were discarded. All inputs are training rows."""
    counts = Counter()
    examples = []
    for _, r in sorted(data.items()):
        result = r.get("result") or {}
        if not isinstance(result, dict):
            continue
        best = None
        for e in result.get("events", []):
            if not isinstance(e, dict):
                continue
            if e.get("error"):
                err = str(e["error"])
                label = next(
                    (
                        label
                        for substring, label in (
                            ("Workload output", "value changed"),
                            ("Behavior regression", "extra example failed"),
                            ("adjacent tests", "adjacent tests failed"),
                            ("boundary", "line range"),
                            ("line numbers", "line range"),
                            ("visible", "line range"),
                            ("inclusive range", "line range"),
                            ("Edit only", "interface changed"),
                            ("No new global", "persistent state"),
                            ("Repeated patch", "duplicate"),
                            ("No code", "unchanged"),
                            ("repeats the original", "unchanged"),
                            ("Syntax", "syntax"),
                            ("JSONDecodeError", "truncated edit"),
                            ("No independent", "missing independent check"),
                        )
                        if substring in err
                    ),
                    "tool or execution error",
                )
            else:
                label = e.get("outcome", "other")
            counts[label] += 1
            if e.get("ratio") and (best is None or best["ratio"] < e["ratio"]):
                best = {"ratio": e["ratio"], "idea": e.get("idea", "")[:160], "outcome": label}
        examples.append({"score": r["score"], "best_timed_attempt": best})
    return {"attempts": dict(counts), "tasks": examples}


def feedback(loop):
    """Feed the next policy the observed effects of recent changes, including failures."""
    history = []
    for e in loop.experiments()[-5:]:
        item = {
            "candidate": e["candidate"],
            "decision": e["decision"],
            "reason": e["reason"],
            "lesson": e.get("lesson", "")[:720],
            "prediction": (e.get("proposal") or {}).get("expected", "")[:380],
        }
        if e.get("pilot_diagnostics"):
            item["training"] = e["pilot_diagnostics"]
        history.append(item)
    return history


def run(bench, rounds, workers, mode):
    if mode == "paired":
        if bench.name != "bird":
            raise ValueError("Shared SQL first stages apply to bird only")
        from .transfer import search_reviewers

        return search_reviewers(rounds, workers)
    loop = Loop(bench, workers)
    for _ in range(rounds):
        if llm.spent_usd() >= llm.config()["budget_usd"]:
            break
        candidate = f"g{loop.state['round'] + 1:02d}"
        parent = loop.state["best"]
        loop.run(parent, bench.train_split)
        previous = feedback(loop)
        if mode == "edit":
            if bench.name != "bird":
                raise ValueError("Use policy mode for performance, or improve for a free-form editor")
            revise(bench, parent, candidate, previous)
        else:
            if (loop.hdir(parent) / "policy.json").exists():
                previous.append({"policy": json.loads((loop.hdir(parent) / "policy.json").read_text())})
            proposal = propose(bench, parent, candidate, previous)
            build(bench, candidate, proposal)
        screen(loop, candidate)
    return loop.state


def add_parser(sub):
    from .cli import get_bench

    p = sub.add_parser("search", help="generate and test new policies using only training feedback")
    p.add_argument("--bench", choices=["perf", "bird"], required=True)
    p.add_argument("--mode", choices=["policy", "edit", "paired"], default="policy")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--rounds", type=int, default=1)
    p.set_defaults(fn=lambda a: print(run(get_bench(a.bench), a.rounds, a.workers, a.mode)))
