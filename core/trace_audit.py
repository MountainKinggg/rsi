"""Match the chosen SQL to a recorded action. Only inspect decisions after selection is over."""

import json
import math
from collections import Counter, defaultdict

from .paths import RUNS


def normalize(sql):
    return sql.strip().rstrip(";").strip() if isinstance(sql, str) else ""


def chosen_action(log, row, limit):
    """A trace may have earlier attempts appended before the run represented in the task row."""
    used = row["calls"]
    if not used or used > len(log):
        raise ValueError("Missing SQL call records")
    prefix, accepted = log[:-used], log[-used:]
    for k in ("prompt_tokens", "completion_tokens", "cost"):
        saved = math.fsum(e["usage"][k] for e in accepted)
        if not math.isclose(saved, row[k], abs_tol=1e-6):
            raise ValueError(f"{k} does not match the retained SQL attempt")
    expected = normalize(row["grade"]["sql"])
    matches = []
    for turn, trace in enumerate(accepted, 1):
        for entry in trace["response"].get("tool_calls") or []:
            function = entry.get("function") or {}
            name = function.get("name")
            try:
                args = json.loads(function.get("arguments") or "{}")
                if not isinstance(args, dict) or name not in ("submit", "run_sql"):
                    continue
                text = args.get("sql" if name == "submit" else "query")
            except (TypeError, ValueError):
                continue
            if expected and normalize(text) == expected:
                matches.append((name, turn))
    submitted = [turn for name, turn in matches if name == "submit"]
    if submitted:
        path = "last_submit" if max(submitted) == limit else "earlier_submit"
    elif matches:
        path = "probe_only"
    else:
        path = "unmatched"
    return {
        "path": path,
        "extra_calls": len(prefix),
        "extra_usd": math.fsum(e["usage"]["cost"] for e in prefix),
    }


def summarize_paths(harness, split, passes):
    stats = defaultdict(Counter)
    extras = Counter()
    cap = 10 if harness == "h1_baseline" else 12
    for k, rows in enumerate(passes, 1):
        folder = RUNS / f"bird-{harness}-{split}-r{k}" / "traj"
        for tid, r in rows.items():
            with (folder / f"{tid}.jsonl").open() as f:
                log = list(map(json.loads, f))
            item = chosen_action(log, r, cap)
            stats[item["path"]].update(attempts=1, correct=int(r["score"]))
            if item["extra_calls"]:
                extras.update(tasks=1, calls=item["extra_calls"], usd=item["extra_usd"])
    return {"paths": {key: dict(value) for key, value in sorted(stats.items())}, "extra": dict(extras)}


def verify_code_traces(harness, split, passes):
    """Reconcile successful code-task responses against saved per-task usage."""
    totals = Counter()
    for k, rows in enumerate(passes, 1):
        folder = RUNS / f"perf-{harness}-{split}-r{k}" / "traj"
        for tid, row in rows.items():
            path = folder / f"{tid}.jsonl"
            log = list(map(json.loads, path.read_text().splitlines())) if path.is_file() else []
            usable = row["calls"] - row.get("errors", 0)
            if not usable and row["calls"] == 0 and not log:
                totals["no_calls"] += 1
                continue
            if row["status"] == "timeout" and len(log) + 1 == usable:
                # One call can be in flight when the subprocess is killed.
                totals["pending_at_timeout"] += 1
                usable -= 1
            if len(log) != usable:
                raise ValueError(f"Incorrect code response count in {folder.name}/{tid}")
            for key in ("prompt_tokens", "completion_tokens", "cost"):
                actual = math.fsum(e["usage"][key] for e in log)
                if not math.isclose(row[key], actual, abs_tol=1e-6):
                    raise ValueError(
                        f"Incorrect code usage for {key} in {harness} repeat {k}, task {tid}"
                    )
            totals.update(
                verified_tasks=1, successful_requests=len(log), api_errors=row.get("errors", 0)
            )
    return dict(totals)
