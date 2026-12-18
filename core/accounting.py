"""Reconcile recorded provider usage. Names keep concurrent experiments separate."""

import json
import re
from collections import defaultdict
from .paths import LEDGER


def entries():
    if LEDGER.exists():
        with LEDGER.open() as f:
            for line in f:
                if line.endswith("\n"):
                    yield json.loads(line)


def candidate_spend(bench, candidate):
    """All requests bearing this candidate's label, including interrupted attempts."""
    number = candidate[1:].lstrip("0")
    tags = {
        f"improve-{bench}-{number}",
        f"lesson-{bench}-{number}",
        f"describe-{bench}-{candidate}",
        f"design-{bench}-{candidate}",
    }
    return sum(
        r["cost"]
        for r in entries()
        if r["tag"].startswith(f"{bench}-{candidate}-") or r["tag"].split(":")[0] in tags
    )


def bucket(row):
    tag = row["tag"].split(":")[0]
    if row["role"] == "improver":
        return "Development, GLM"
    if re.fullmatch(r"(bird|perf)-h1_baseline-test(?:_seen|_unseen)?-r\d+", tag):
        return "Holdout, baseline"
    if re.fullmatch(r"bird-final2-livecheck-r[123]", tag):
        return "Live check, SQL"
    if re.fullmatch(r"bird-final2-test_(?:seen|unseen)-r[123]", tag):
        return "Follow-up, SQL"
    if re.fullmatch(r"(bird|perf)-final\d*-test(?:_seen|_unseen)?-r\d+", tag):
        return "Holdout, frozen"
    return "Development, Qwen"


def spend():
    totals = defaultdict(
        lambda: dict(attempts=0, successful=0, prompt_tokens=0, completion_tokens=0, cost=0.0)
    )
    for r in entries():
        for key in [bucket(r), "Total"]:
            out = totals[key]
            out["attempts"] += 1
            out["successful"] += r["status"] == "ok"
            for k in ["prompt_tokens", "completion_tokens", "cost"]:
                out[k] += r[k] or 0
    return dict(totals)
