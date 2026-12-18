"""Freeze an accepted SQL reviewer separately and re-execute its paired comparisons.

A previous public holdout has already been summarized. These follow-up measurements
cannot serve as a second blind test. Each initial query and every charged action
is checked against the first published snapshot before accepting the comparison.
"""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from core import audit
from core.bench_bird import Bird
from core.evidence import RULE, records
from core.final import freeze, measure, table, verify_frozen, tree_hash
from core.paths import HISTORY, HARNESSES, RUNS
from core.prefix import SharedFirstStage, verify_rows
from core.runner import atomic_json


NAME = "final2"
ORIGINAL = HARNESSES / "bird" / "final"
RECEIPT = HISTORY / "transfer-frozen.json"
PLAN = HISTORY / "transfer-plan.json"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_followup():
    info = json.loads(RECEIPT.read_text())
    parent = verify_frozen(ORIGINAL)
    dest = ORIGINAL.parent / NAME
    new = verify_frozen(dest)
    if (
        info["name"] != NAME
        or info["original_sha256"] != parent["sha256"]
        or info["snapshot"] != new
        or info["plan_sha256"] != sha(PLAN)
        or tree_hash(ORIGINAL.parent / new["source"]) != new["sha256"]
        or info["screen_sha256"] != sha(HISTORY / "bird" / "screens" / (new["source"] + ".json"))
        or (dest / "base.py").read_bytes() != (ORIGINAL / "harness.py").read_bytes()
    ):
        raise ValueError("SQL follow-up files do not match the pre-evaluation receipt")
    return info


def select():
    if RECEIPT.exists():
        return verify_followup()
    from core.snapshot import history, read

    b = Bird()
    state = read(HISTORY / "bird" / "state.json")
    rows = history("bird")
    accepted = [r for r in rows if r["decision"] == "accepted"]
    if not accepted:
        raise ValueError("No accepted version")
    row = accepted[-1]
    if (
        state["best"] != row["candidate"]
        or state["final"] != "final"
        or row["round"] < 14
        or row.get("protocol") != "design-v3"
        or row["split"] != "dev2"
        or "shared_comparison" not in row
        or row["result"]["frozen"]["repeats"] != RULE["confirm_runs"]["bird"]
    ):
        raise ValueError("A prospective, confirmed cross-database decision is required")
    if any(RUNS.glob(f"bird-{NAME}-test_*")):
        raise ValueError("Do not freeze after starting a follow-up comparison")
    snapshot = freeze(b, NAME, activate=False)
    if snapshot["sha256"] != row["sha256"]:
        raise ValueError("Trial changed since selection")
    info = dict(
        name=NAME,
        snapshot=snapshot,
        plan_sha256=sha(PLAN),
        original_sha256=verify_frozen(ORIGINAL)["sha256"],
        screen_sha256=sha(HISTORY / "bird" / "screens" / (snapshot["source"] + ".json")),
        status="Public follow-up, no selection on subsequent holdout results",
        measurement="Three original first-stage draws with SQLite re-execution and new Qwen review calls. The full two-stage cost counts the original usage once per answer.",
    )
    atomic_json(RECEIPT, info)
    return verify_followup()


def evaluate(workers):
    verify_followup()
    b = SharedFirstStage(holdout=True)
    # Finish the reserved-database comparison first. Selection is immutable in both groups.
    rows = measure(b, workers, harnesses=[NAME], splits=["test_unseen", "test_seen"])
    for split in b.heldout:
        for i in range(1, RULE["holdout_runs"] + 1):
            name = f"bird-{NAME}-{split}-r{i}"
            verify_rows(name, records(name))
    atomic_json(RUNS / "final-bird-review.json", rows)
    print(table(rows))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["freeze", "evaluate", "audit"])
    ap.add_argument("--output", type=Path)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    if args.action == "freeze":
        print(select())
    elif args.action == "evaluate":
        evaluate(args.workers)
    else:
        verify_followup()
        if args.output and args.output.exists():
            raise FileExistsError(args.output)
        rows = audit.audit_bird(Bird(), args.workers, [NAME])
        print(dict(Counter(r["status"] for r in rows)))
        if args.output:
            atomic_json(args.output, rows)


if __name__ == "__main__":
    main()
