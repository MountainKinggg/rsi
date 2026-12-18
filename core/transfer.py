"""Train-only feedback for prospective SQL reviewer experiments.

The complete executable first stage stays pinned. A review policy can change the
result only through its own live executor calls. Rejected decisions are final.
"""

import json
from collections import Counter

from .evidence import records, summarize_arm
from .improve import Loop
from .paths import HISTORY, RUNS
from .policy import build, propose
from .prefix import SharedFirstStage, verify_rows
from .search import pilot, screen, training_ids


def training_feedback(bench, earlier):
    """Collect only the fixed pilot. Never read a development prompt or solution."""
    ids = training_ids(bench)
    parent = records("bird-g02-train2-r1")
    if set(parent) != set(bench.splits["train2"]) or not set(ids) <= set(parent):
        raise ValueError("Unexpected first-stage training cohort")
    history = []
    for source in earlier:
        path = RUNS / f"bird-{source}-gate"
        data = records(path.name)
        if sorted(data) != ids:
            raise ValueError("Review feedback requires the fixed training pilot")
        entry = dict(source=source, training=summarize_arm([data]))
        if source == earlier[-1]:

            def example(i):
                q = bench.rows[i]
                return dict(
                    question=q["question"][:600],
                    evidence=(q.get("evidence") or "")[:280],
                    prediction=(data[i].get("result") or {}).get("sql", "")[:500],
                    reference=q["SQL"][:500],
                )

            entry["fixed"] = sum(data[i]["score"] > parent[i]["score"] for i in ids)
            entry["broken"] = sum(data[i]["score"] < parent[i]["score"] for i in ids)
            entry["actions"] = dict(
                Counter((r["result"] or {}).get("review", "no action") for r in data.values())
            )
            prev = HISTORY / "bird" / "policies" / (source + ".json")
            if prev.is_file():
                entry["policy"] = json.loads(prev.read_text())["proposal"].get("policy")
            entry["regressions"] = [example(i) for i in ids if data[i]["score"] < parent[i]["score"]][
                :8
            ]
            other = [i for i in ids if not data[i]["score"] and not parent[i]["score"]]
            entry["other_failures"] = [example(i) for i in other[::2][:9]]
        history.append(entry)
    return history


def propose_reviewer(candidate, previous):
    bench = SharedFirstStage()
    return propose(bench, "g02", candidate, training_feedback(bench, previous))


def search_reviewers(rounds, workers):
    """An accepted review ends this search. Training evidence remains anchored to g02."""
    from .agent import ImproverAgent

    b = SharedFirstStage()
    loop = Loop(b, workers)
    if b.train_split != "train2" or b.dev_split != "dev2":
        raise ValueError("The paired search needs the fixed cross-database split")
    for _ in range(rounds):
        if loop.state["best"] != "g02":
            print(
                "A reviewer has already been accepted. A new search must develop that incumbent directly."
            )
            break
        n = loop.state["round"] + 1
        name = f"g{n:02d}"
        earlier = [r["candidate"] for r in loop.experiments() if r["round"] >= 13 and "pilot" in r]
        policy = propose_reviewer(name, earlier)
        build(b, name, policy)
        issue = ImproverAgent(loop, "g02", name, n).preflight()
        if issue:
            raise ValueError(issue)
        rows = pilot(loop, name)
        verify_rows(f"bird-{name}-gate", rows)
        screen(loop, name)
    return loop.state
