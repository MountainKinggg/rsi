"""Check the entire frozen SQL deployment on a prespecified sample.

Every model call in these separate smoke tests is live. Scored results remain
independent of the main accounting and are never added to the primary sample.
"""

import argparse
import json
import math
from collections import Counter

from core import llm, runner
from core.bench_bird import Bird
from core.paths import HISTORY, HARNESSES, ROOT, RUNS
from core.prefix import digest, proposal_present, same_actions
from core.trace_audit import normalize
from .transfer import verify_followup

PLAN = HISTORY / "transfer-live-check.json"
RECEIPT = ROOT / "provenance" / "live_check.json"


def selection(questions, databases):
    groups = sorted({databases[str(i)] for i in questions})
    return {
        name: sorted(
            [i for i in questions if databases[str(i)] == name], key=lambda i: digest(f"2026:live:{i}")
        )[:3]
        for name in groups
    }


def cohort():
    spec = json.loads(PLAN.read_text())
    meta = verify_followup()
    ids = json.loads((ROOT / "splits/bird_splits.json").read_text())["test_unseen"]
    groups = json.loads((ROOT / "splits/bird_databases.json").read_text())
    chosen = selection(ids, groups)
    if (
        len(chosen) != 3
        or any(len(v) != 3 for v in chosen.values())
        or spec["by_database"] != chosen
        or spec["version"] != meta["name"]
        or spec["sha256"] != meta["snapshot"]["sha256"]
        or spec["repeats"] != 3
        or spec["minimum_balance"] != 0.40
    ):
        raise ValueError("Sample, repetitions or frozen version changed")
    return spec, [i for targets in chosen.values() for i in targets]


def names(spec):
    return [f"bird-{spec['version']}-livecheck-r{k}" for k in range(1, spec["repeats"] + 1)]


def match_answer(row, log):
    """Verify public action and usage records without requiring any source data."""
    if any("cached_from" in r for r in [row, *log]):
        raise ValueError("Live test cannot use replayed requests")
    if len(log) != row["calls"] - row.get("errors", 0):
        raise ValueError("Missing live calls")
    for field in ("prompt_tokens", "completion_tokens", "cost"):
        total = math.fsum(step["usage"][field] for step in log)
        if not math.isclose(total, row[field], rel_tol=0, abs_tol=1e-6):
            raise ValueError("Live request usage mismatch")
    if row["status"] != "ok":
        return None
    result = row["result"]
    original = None
    boundary = len(log)
    for j, item in enumerate(log):
        for action in same_actions(item):
            if action["name"] in {"challenge_result", "resolve_challenge"}:
                boundary = min(j, boundary)
                continue
            if action["name"] not in {"submit", "run_sql"}:
                continue
            if j >= boundary:
                raise ValueError("Interleaved primary and review actions")
            try:
                args = json.loads(action["arguments"])
            except (ValueError, TypeError):
                continue
            if not isinstance(args, dict):
                continue
            sql = normalize(args.get("query" if action["name"] == "run_sql" else "sql"))
            if sql and digest(sql) == result["original_sha256"]:
                original = sql
    if original is None:
        if result["original_sha256"] == digest("SELECT 1"):
            original = "SELECT 1"  # Published g02 fallback for no executable action.
        else:
            raise ValueError("Initial answer absent from live actions")
    if result["sql"] != original and not proposal_present(result["sql"], log[boundary:]):
        raise ValueError("Final answer absent from live review")
    return original


def collect(grade=None):
    from core.snapshot import checked, load_jsonl, describe

    spec, ids = cohort()
    attempts = []
    results = []
    before = []
    receipt = None
    if grade is None:
        receipt = json.loads(RECEIPT.read_text())
    for name in names(spec):
        rows = checked(name, ids)
        results.append(rows)
        hits = 0
        for i in ids:
            row = rows[i]
            path = RUNS / name / "traj" / f"{i}.jsonl"
            sql = match_answer(row, load_jsonl(path) if path.is_file() else [])
            output = (row["result"] or {}).get("sql", "")
            if grade is not None:
                prior = grade({"id": i}, {"sql": sql})["score"] if sql else 0
                final = grade({"id": i}, row["result"])["score"] if sql else 0
            else:
                saved = receipt["attempts"][len(attempts)]
                prior, final = saved["initial"], saved["reviewed"]
            if prior not in (0, 1) or final != row["score"] or (sql == output and prior != final):
                raise ValueError("Grade disagreement in live comparison")
            hits += int(prior)
            attempts.append(
                dict(
                    run=name,
                    id=i,
                    original_sha256=digest(sql or ""),
                    final_sha256=digest(output),
                    initial=prior,
                    reviewed=final,
                    changed=sql != output if sql else False,
                )
            )
        before.append(hits)
    info = dict(sha256=spec["sha256"], plan_sha256=digest(PLAN.read_text()), attempts=attempts)
    if receipt is not None and info != receipt:
        raise ValueError("Live answers or comparison receipt changed")
    if grade is not None:
        if RECEIPT.exists():
            raise FileExistsError(RECEIPT)
        runner.atomic_json(RECEIPT, info)
    # Compare exactly these questions to the primary study. This overlapping
    # subset is descriptive only and is never combined with fresh trials.
    from core.evidence import paired, records

    initial = [
        {e["id"]: {"score": e["initial"]} for e in attempts if e["run"] == name} for name in names(spec)
    ]
    earlier = {}
    for variant in ("h1_baseline", "final", spec["version"]):
        totals = []
        for k in range(1, spec["repeats"] + 1):
            rows = records(f"bird-{variant}-test_unseen-r{k}")
            totals.append(sum(int(rows[i]["score"]) for i in ids))
        earlier[variant] = totals
    return dict(
        initial=before,
        previous_on_same_ids=earlier,
        paired=paired(initial, results),
        reviewed=describe(results),
        changed=sum(r["changed"] for r in attempts),
        fixes=sum(r["initial"] < r["reviewed"] for r in attempts),
        losses=sum(r["initial"] > r["reviewed"] for r in attempts),
        actions=dict(
            Counter((r["result"] or {}).get("review", r["status"]) for a in results for r in a.values())
        ),
    )


def live(workers):
    spec, ids = cohort()
    if RECEIPT.exists():
        return collect()
    if (
        not (ROOT / "provenance/transfer_regrade.json").is_file()
        or not (ROOT / "provenance/perf_regrade.json").is_file()
    ):
        raise ValueError("This extra live check follows the two primary measurements")
    if not any((RUNS / name / "manifest.json").exists() for name in names(spec)):
        if llm.config()["budget_usd"] - llm.spent_usd() < spec["minimum_balance"]:
            raise llm.BudgetExceeded("Reserved balance for the optional sample is unavailable")
    bench = Bird()
    for name in names(spec):
        path = RUNS / name
        if not (path / "summary.json").exists():
            runner.run_eval(
                bench, HARNESSES / "bird" / spec["version"], bench.tasks(ids), path, workers
            )
    return collect(bench.grade)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--live", action="store_true", help="Finish any unmeasured calls. Requires data and API access."
    )
    cli.add_argument("--workers", type=int, default=3)
    args = cli.parse_args()
    print(json.dumps(live(args.workers) if args.live else collect(), indent=1))
