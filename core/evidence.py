"""Paired, task-level evidence. Repeats stay together when resampling."""
import json
import math
import random
import statistics
from collections import Counter
from pathlib import Path

from .paths import HISTORY, RUNS

RULE = json.loads((HISTORY / "design-v3.json").read_text())


def records(name):
    rows = [json.loads(line) for line in (RUNS / name / "results.jsonl").read_text().splitlines()]
    indexed = {r["id"]: r for r in rows}
    if not rows or len(indexed) != len(rows):
        raise ValueError(f"Empty or duplicate task in {name}")
    return indexed


def estimate(runs):
    ids = runs[0].keys()
    if not ids or any(r.keys() != ids for r in runs):
        raise ValueError("Repeated runs must cover the same nonempty task set")
    return {i: statistics.mean(r[i]["score"] for r in runs) for i in ids}


def summarize_arm(runs):
    means = estimate(runs)
    rows = [r for run in runs for r in run.values()]
    scores = [statistics.mean(r["score"] for r in run.values()) for run in runs]
    return {"tasks": len(means), "repeats": len(runs), "scores": scores, "mean": statistics.mean(scores),
            "sd": statistics.stdev(scores) if len(runs) > 1 else None,
            "status": dict(Counter(r["status"] for r in rows)),
            "outcomes": dict(Counter((r.get("grade") or {}).get("why", r["status"]) for r in rows)),
            **{k: statistics.mean(r.get(k, 0) for r in rows)
               for k in ("cost", "calls", "wall_seconds", "prompt_tokens", "completion_tokens")}}


def paired(control, trial, ids=None, draws=RULE["draws"]):
    a, b = estimate(control), estimate(trial)
    if a.keys() != b.keys():
        raise ValueError("A paired comparison requires matching task IDs")
    ids = sorted(a if ids is None else ids)
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("Empty group or duplicate task IDs")
    # Aggregate per-task scores first, never treat repeats as independent problems.
    d = [b[i] - a[i] for i in ids]
    rng = random.Random(RULE["seed"])
    boot = sorted(math.fsum(rng.choices(d, k=len(d))) / len(d) for _ in range(draws))
    def changes(key):
        return sum(key(i) for i in ids)
    def passed(runs, i):
        return all(r[i]["score"] > 0 for r in runs)
    def missed(runs, i):
        return all(r[i]["score"] == 0 for r in runs)
    return {"n":len(ids), "control":statistics.mean(a[i] for i in ids),
            "candidate":statistics.mean(b[i] for i in ids), "delta":statistics.mean(d),
            "ci95":[boot[int(.025*draws)],boot[int(.975*draws)-1]],
            "positive_share":sum(v > 1e-12 for v in boot)/draws,
            "first_fixed":changes(lambda i: control[0][i]["score"] == 0 < trial[0][i]["score"]),
            "first_broken":changes(lambda i: trial[0][i]["score"] == 0 < control[0][i]["score"]),
            "stable_fixed":changes(lambda i: missed(control,i) and passed(trial,i)),
            "stable_broken":changes(lambda i: missed(trial,i) and passed(control,i)),
            "within_control_flips":changes(lambda i:not (passed(control,i) or missed(control,i))),
            "within_candidate_flips":changes(lambda i:not (passed(trial,i) or missed(trial,i)))}


def decision(bench, control, trial, screen=False):
    p, c = summarize_arm(control), summarize_arm(trial)
    t = paired(control, trial)
    delta = t["delta"]
    cheap = (p["cost"] > 0 and c["cost"] <= RULE["cost_ratio_if_cheaper"] * p["cost"]
             and delta >= -RULE["max_score_loss_if_cheaper"])
    if not screen and min(len(control), len(trial)) < RULE["confirm_runs"][bench]:
        raise ValueError("A development screen cannot be promoted without repeats")
    gain = delta + 1e-12 >= RULE["absolute_gain"]
    if not screen and 2*t["stable_broken"] > t["stable_fixed"]:
        result, reason = "rejected", "stable regression guard"
    elif gain and (screen or t["positive_share"] >= RULE["bootstrap_positive_share"]):
        result, reason = ("confirm" if screen else "accepted"), "score"
    elif cheap:
        result, reason = ("confirm" if screen else "accepted"), "efficiency"
    else:
        result, reason = "rejected", ("screen" if screen else "unconfirmed gain")
    details = f"{reason} ({c['mean']:.4f} vs {p['mean']:.4f}, {len(trial)} vs {len(control)} runs)"
    return {"decision":result,"reason":details, "measured":{"parent":p,"candidate":c,"paired":t,
            "parent_dev":p["scores"],"candidate_dev":c["scores"],
            "parent_cost_per_task":p["cost"],"candidate_cost_per_task":c["cost"]}}
