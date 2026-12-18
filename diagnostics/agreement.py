"""What could repeat sampling buy on the same public questions?

This retrospective check uses all three recorded attempts in each existing
arm. If the first two SQLite result sets agree, stop. Otherwise obtain the
third and use the first answer supported twice. Without a majority keep the
first executable answer. Evaluate all six orders equally. Nothing in this
module is part of solver selection or changes a score. The six orderings
reuse the same three draws and are never counted as independent trials.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import permutations
import json
import math
from pathlib import Path

from core.bench_bird import execute
from core.evidence import paired, records
from core.paths import ROOT
from core.prefix import digest
from core.runner import atomic_json
from .sql_fidelity import GROUPS, versions

SAVED = ROOT / "provenance/sql_agreement.json"
ORDERS = tuple(permutations(range(3)))


def choose(outputs, order):
    """Return a draw index and number used, with no access to reference data."""
    seen = {}
    for used, i in enumerate(order, 1):
        key = outputs[i]
        if key is not None:
            if key in seen:
                return seen[key], used
            seen[key] = i
    return next(iter(seen.values()), order[0]), len(order)


def classes(database, queries):
    """Use exactly the local grader's unordered set equality. Never read gold SQL."""
    groups = {}
    result = []
    for i, sql in enumerate(queries):
        if not sql:
            result.append(None)
            continue
        rows, error = execute(database, sql)
        result.append(None if error else groups.setdefault(frozenset(rows), i))
    return result


def stream():
    ids = json.loads((ROOT / "splits/bird_splits.json").read_text())
    dbs = json.loads((ROOT / "splits/bird_databases.json").read_text())
    for arm in versions():
        for split in GROUPS:
            trials = [records(f"bird-{arm}-{split}-r{k}") for k in range(1, 4)]
            if any(set(r) != set(ids[split]) for r in trials):
                raise ValueError("Missing agreement trial")
            for i in sorted(ids[split]):
                rows = [r[i] for r in trials]
                sql = [(r["result"] or {}).get("sql", "") for r in rows]
                yield (
                    dict(arm=arm, split=split, id=i, db=dbs[str(i)], sql_sha256=list(map(digest, sql))),
                    sql,
                    rows,
                )


def measure(workers):
    def check(item):
        key, sql, _ = item
        return {**key, "outputs": classes(key["db"], sql)}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(check, stream()))
    return {"versions": versions(), "rows": rows}


def check_observation(key, saved, rows):
    outputs = saved.get("outputs", [])
    if len(outputs) != 3 or saved != {**key, "outputs": outputs}:
        raise ValueError("Agreement record or SQL changed")
    for i, ref in enumerate(outputs):
        if ref is None:
            if rows[i]["score"] or (rows[i].get("grade") or {}).get("why") not in (
                None,
                "exec_error",
                "no_sql",
            ):
                raise ValueError("Agreement could not reproduce a recorded execution")
        elif (
            type(ref) is not int
            or not 0 <= ref <= i
            or outputs[ref] != ref
            or rows[i]["score"] != rows[ref]["score"]
            or (rows[i].get("grade") or {}).get("why") in ("exec_error", "no_sql")
        ):
            raise ValueError("Invalid execution equivalence class")
        for j in range(i):
            if outputs[j] != ref and (
                rows[i]["score"] == rows[j]["score"] == 1
                or key["sql_sha256"][i] == key["sql_sha256"][j]
            ):
                raise ValueError("Equal SQL or correct answers disagree")
    return outputs


def summarize(receipt):
    if receipt["versions"] != versions():
        raise ValueError("Agreement study requires unchanged SQL versions")
    groups = {s: {a: [] for a in receipt["versions"]} for s in GROUPS}
    questions = []
    for (key, _, rows), saved in zip(stream(), receipt["rows"], strict=True):
        outputs = check_observation(key, saved, rows)
        choices = [choose(outputs, order) for order in ORDERS]
        scores = [int(r["score"]) for r in rows]
        if key["arm"] == "final2" and key["split"] == "test_unseen":
            questions.append(
                dict(
                    id=key["id"],
                    database=key["db"],
                    scores=scores,
                    outputs=outputs,
                    reasons=[(r.get("grade") or {}).get("why", r["status"]) for r in rows],
                    reviews=[(r["result"] or {}).get("review", r["status"]) for r in rows],
                )
            )
        groups[key["split"]][key["arm"]].append(
            dict(
                id=key["id"],
                db=key["db"],
                scores=scores,
                distinct=len(set(outputs)),
                choice_scores=[scores[j] for j, _ in choices],
                calls=[used for _, used in choices],
                costs=[
                    math.fsum(rows[k]["cost"] for k in order[:used])
                    for order, (_, used) in zip(ORDERS, choices)
                ],
                single_cost=math.fsum(r["cost"] for r in rows) / 3,
            )
        )
    return {
        "splits": {
            s: {arm: aggregate(items) for arm, items in arms.items()} for s, arms in groups.items()
        },
        "questions": questions,
    }


def aggregate(items):
    n = len(items)
    before = [
        {x["id"]: {"score": v} for x, v in zip(items, values)}
        for values in zip(*(i["scores"] for i in items))
    ]
    after = [
        {x["id"]: {"score": v} for x, v in zip(items, values)}
        for values in zip(*(i["choice_scores"] for i in items))
    ]
    repeat_counts = Counter(sum(x["scores"]) for x in items)
    missed = [x for x in items if not any(x["scores"])]
    return dict(
        paired=paired(before, after),
        by_order=[sum(i["score"] for i in order.values()) / n for order in after],
        correct_repeats=[repeat_counts[k] for k in range(4)],
        never_correct=len(missed),
        same_wrong=sum(x["distinct"] == 1 for x in missed),
        all_agree=sum(x["distinct"] == 1 for x in items),
        mean_draws=math.fsum(sum(x["calls"]) for x in items) / (n * len(ORDERS)),
        single_usd=math.fsum(x["single_cost"] for x in items) / n,
        vote_usd=math.fsum(math.fsum(x["costs"]) for x in items) / (n * len(ORDERS)),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        help="Re-execute saved queries with local databases and save the result groupings",
    )
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    if args.output:
        if args.output.exists():
            raise FileExistsError(args.output)
        observation = measure(args.workers)
        result = summarize(observation)
        atomic_json(args.output, observation)
    else:
        result = summarize(json.loads(SAVED.read_text()))
    print(json.dumps(result["splits"], indent=1))
