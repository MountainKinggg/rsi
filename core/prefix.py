"""Reuse an unchanged Qwen first stage in a paired SQL follow-up.

The gateway replays original tool calls and otherwise makes live calls. The
submitted solver has no access to stored rows, scores or the source run name.
Fresh evaluations use the ordinary gateway and call both stages from scratch.
"""

import hashlib
import json
import math
import re
import time

from .bench_bird import Bird
from .evidence import records
from .final import verify_frozen, tree_hash
from .gateway import Gateway, ReplayError
from .paths import HARNESSES, RUNS, HISTORY, ROOT

PARENT = HARNESSES / "bird" / "final"


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def same_actions(item):
    return [
        {"name": c["function"]["name"], "arguments": c["function"]["arguments"]}
        for c in item["response"].get("tool_calls") or []
    ]


def public_turn(item, turn, source):
    actions = [
        {"id": f"act_{turn}_{j}", "function": f, "type": "function"}
        for j, f in enumerate(same_actions(item))
    ]
    return {
        "response": {"role": "assistant", "content": "", "tool_calls": actions},
        "new_messages": [],
        "usage": item["usage"],
        "cached_from": source,
    }


def original_name(name, allow_holdout=False):
    match = re.fullmatch(
        r"bird-(?:g\d+[a-z]?|final\d+)-(gate|train2-r1|dev2-r[12]|test_(?:seen|unseen)-r[123])", name
    )
    if not match:
        raise ValueError("Unknown SQL reuse target")
    key = match[1]
    if key.startswith("test_"):
        if not allow_holdout or not name.startswith("bird-final"):
            raise ValueError("Only a separately frozen finalist can reuse a scored holdout prefix")
        return "bird-final-" + key
    return "bird-g02-" + ("train2-r1" if key == "gate" else key)


def balanced_round(candidate):
    m = re.fullmatch(r"g(\d+)[a-z]?", candidate)
    return bool(m and int(m[1]) >= 17)


def schedule():
    """Rebuild the one prospective, score-independent development permutation."""
    plan = json.loads((HISTORY / "transfer-pairing.json").read_text())
    ids = json.loads((ROOT / "splits/bird_splits.json").read_text())["dev2"]
    order = sorted(ids, key=lambda i: digest(f"2026:{i}"))
    chosen = sorted(order[: (len(order) + 1) // 2])
    if (
        plan["first_generation"] != 17
        or plan["seed"] != 2026
        or plan["split"] != "dev2"
        or plan["first_pass_parent_one"] != chosen
    ):
        raise ValueError("The prospectively fixed SQL draw assignment changed")
    return {i: 1 if i in chosen else 2 for i in ids}


def alternate_sources(name):
    m = re.fullmatch(r"bird-(g\d+[a-z]?)-dev2-r([12])", name)
    if m is None or not balanced_round(m[1]):
        return {}
    return {i: f"bird-g02-dev2-r{r if m[2] == '1' else 3 - r}" for i, r in schedule().items()}


class PrefixGateway(Gateway):
    def __init__(self, source, assignments=None):
        self.source = source
        self.assignments = assignments or {}
        self.passes = {r: records(r) for r in sorted({source, *self.assignments.values()})}
        self.expected = {}
        super().__init__()

    def register(self, tag, limits, traj_path):
        tid = int(tag.rsplit(":", 1)[1])
        source = self.assignments[tid] if self.assignments else self.source
        row = self.passes[source][tid]
        if row["status"] != "ok" or row["errors"] or not row["calls"]:
            raise ReplayError("Only complete, error-free first stages can be shared")
        log = RUNS / source / "traj" / f"{tid}.jsonl"
        steps = list(map(json.loads, log.read_text().splitlines()))[-row["calls"] :]
        if len(steps) != row["calls"]:
            raise ReplayError("Incomplete SQL prefix")
        for name in ("cost", "completion_tokens", "prompt_tokens"):
            if not math.isclose(
                math.fsum(step["usage"][name] for step in steps), row[name], abs_tol=0.000001
            ):
                raise ReplayError("SQL prefix usage mismatch")
        # Only public tool actions enter the replay. The expected digest stays in the host.
        replay = [public_turn(step, n, source) for n, step in enumerate(steps, 1)]
        self.expected[tid] = (digest(row["result"]["sql"]), row["calls"], row["wall_seconds"])
        token = super().register(tag, limits, traj_path)
        self.tasks[token].update(replay=replay, replayed=0, start=time.monotonic(), source=source)
        return token

    def handle(self, token, body):
        st = self.tasks.get(token)
        if st is None:
            return super().handle(token, body)
        names = [t.get("function", {}).get("name") for t in body.get("tools", [])]
        n = st["replayed"]
        if n >= len(st["replay"]):
            if names in (["run_sql", "submit"], ["submit"]):
                raise ReplayError("The replay consumed more first-stage calls than expected")
            st.setdefault("prefix_seconds", time.monotonic() - st["start"])
            return super().handle(token, body)
        if names not in (["run_sql", "submit"], ["submit"]):
            raise ReplayError("The shared first stage did not finish")
        step = st["replay"][n]
        if not n:
            prompt = next(m["content"] for m in body["messages"] if m["role"] == "user")
            docs = prompt.partition("\n\nColumn meanings (what each column contains):\n")[2].partition(
                "\n\nQuestion: "
            )[0]
            step["column_docs_sha256"] = digest(docs)
        with self.lock:
            st["replayed"] += 1
            st["calls"] += 1
            for key in ("prompt_tokens", "completion_tokens", "cost"):
                st[key] += step["usage"][key]
            st["llm_seconds"] += step["usage"]["seconds"]
            with st["traj"].open("a") as f:
                f.write(json.dumps(step) + "\n")
        return 200, {"message": step["response"], "usage": step["usage"]}

    def finish(self, token):
        saved = self.tasks[token]
        out = super().finish(token)
        n = saved["replayed"]
        out.update(
            cached_from=saved["source"],
            cached_calls=n,
            cached_usd=round(math.fsum(t["usage"]["cost"] for t in saved["replay"][:n]), 6),
            replay_elapsed=round(saved.get("prefix_seconds", time.monotonic() - saved["start"]), 2),
        )
        return out

    def verify_prefix(self, rec):
        expected, calls, original_time = self.expected[rec["id"]]
        if rec["status"] == "ok" and (
            rec["cached_calls"] != calls or (rec.get("result") or {}).get("original_sha256") != expected
        ):
            raise ReplayError(
                f"Replayed first stage disagrees with the original SQL answer for task {rec['id']} "
                f"({rec['cached_calls']}/{calls} actions)"
            )
        rec["actual_elapsed"] = rec["wall_seconds"]
        # A conservative estimate combines the measured independent parent time with
        # the incremental suffix. It can include the cost of an extra SQL grade.
        rec["wall_seconds"] = round(
            original_time + max(0, rec["actual_elapsed"] - rec["replay_elapsed"]), 2
        )


class SharedFirstStage(Bird):
    def __init__(self, holdout=False):
        super().__init__()
        self.holdout = holdout

    @staticmethod
    def prefix_manifest(folder):
        if not (folder / "base.py").is_file():
            return {}
        return {
            "shared_prefix": {
                "sha256": verify_frozen(PARENT)["sha256"],
                "mode": "stored tool calls with SQL re-execution",
                "duration": "parent plus incremental suffix",
                **(
                    {"pairing_sha256": digest((HISTORY / "transfer-pairing.json").read_text())}
                    if balanced_round(folder.name)
                    else {}
                ),
            }
        }

    def gateway_factory(self, folder, run_dir):
        if not (folder / "base.py").is_file():
            return Gateway()
        meta = verify_frozen(PARENT)
        if (
            tree_hash(HARNESSES / "bird" / "g02") != meta["sha256"]
            or (folder / "base.py").read_bytes() != (PARENT / "harness.py").read_bytes()
        ):
            raise ValueError("Can only share the unchanged original solver")
        source = original_name(run_dir.name, self.holdout)
        if "-test_" in source:
            verify_frozen(folder)
        return PrefixGateway(source, alternate_sources(run_dir.name))


def verify_rows(name, rows):
    """Prove lineage after export, including agreement on observable actions and charged usage."""
    default = original_name(name, allow_holdout=True)
    assignments = alternate_sources(name)
    truth = {s: records(s) for s in sorted({default, *assignments.values()})}
    for tid, row in rows.items():
        source = assignments[tid] if assignments else default
        expected = truth[source][tid]
        if row["cached_from"] != source or row["cached_calls"] != expected["calls"]:
            raise ValueError(f"Unexpected prefix metadata {name}/{tid}")
        if row["status"] == "ok" and row["result"]["original_sha256"] != digest(
            expected["result"]["sql"]
        ):
            raise ValueError(f"Changed prefix result {name}/{tid}")

        def load(run):
            return [
                json.loads(l) for l in (RUNS / run / "traj" / f"{tid}.jsonl").read_text().splitlines()
            ]

        first = load(source)[-expected["calls"] :]
        second = load(name)
        # The parent and the replay round the sum to six decimals separately.
        # Check both against the original unrounded line items, including exact ties.
        raw = math.fsum(t["usage"]["cost"] for t in first)
        if len(first) != expected["calls"] or any(
            abs(raw - value) > 0.000000500001 for value in [expected["cost"], row["cached_usd"]]
        ):
            raise ValueError("Prefix cost disagrees with the original line items")
        if len(second) != row["calls"] - row.get("errors", 0):
            raise ValueError("Missing SQL suffix requests")
        for t, u in zip(first, second[: expected["calls"]], strict=True):
            if (
                u.get("cached_from") != source
                or same_actions(t) != same_actions(u)
                or t["usage"] != u["usage"]
            ):
                raise ValueError("Cached actions or usage do not match")
        suffix = second[expected["calls"] :]
        if any("cached_from" in t for t in suffix):
            raise ValueError("A review must have independent calls")
        if row["status"] == "ok" and row["result"].get("sql") != expected["result"]["sql"]:
            # Every change must occur in a model's proposed SQL. Fail closed on an
            # unrecorded answer, even if the prefix and the cost both look plausible.
            if not proposal_present(row["result"]["sql"], suffix):
                raise ValueError("New answer has no matching review action")
        for k in ("prompt_tokens", "completion_tokens", "cost"):
            if not math.isclose(math.fsum(t["usage"][k] for t in second), row[k], abs_tol=1e-6):
                raise ValueError("Full composite usage mismatch")


def proposal_present(sql, suffix):
    for entry in suffix:
        for call in same_actions(entry):
            try:
                args = json.loads(call["arguments"])
            except (TypeError, ValueError):
                continue
            if not isinstance(args, dict):
                continue
            for field in ("sql", "correction"):
                q = args.get(field)
                if isinstance(q, str) and q.strip().rstrip(";").strip() == sql:
                    return True
    return False
