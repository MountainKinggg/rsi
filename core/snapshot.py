"""Reconstruct every headline from task rows. No credentials, datasets or provider calls."""

import hashlib
import json
import math
import random
from collections import Counter, defaultdict

from .accounting import bucket
from .evidence import RULE, decision, paired, records, summarize_arm
from .final import tree_hash, verify_frozen
from .paths import CONFIG, HARNESSES, HISTORY, LEDGER, ROOT, RUNS
from .runner import summarize
from .trace_audit import summarize_paths, verify_code_traces

SPLITS = ROOT / "splits"
PROVENANCE = ROOT / "provenance"
BASE = "h1_baseline"
HOLDOUTS = {"bird": ("test_seen", "test_unseen"), "perf": ("test",)}


def read(p):
    return json.loads(p.read_text())


def load_jsonl(path):
    with path.open() as f:
        return [json.loads(line) for line in f if line.endswith("\n")]


def splits(bench):
    return read(SPLITS / f"{bench}_splits.json")


def verify_partitions():
    sql, perf = splits("bird"), splits("perf")
    groups = read(SPLITS / "bird_databases.json")
    instances = read(SPLITS / "perf_instances.json")
    for partition, keys, universe in (
        (sql, ("train", "dev", "test_seen", "test_unseen"), set(map(int, groups))),
        (perf, ("train", "dev", "test"), {r["id"] for r in instances}),
    ):
        flat = [t for k in keys for t in partition[k]]
        if len(flat) != len(set(flat)) or set(flat) != universe:
            raise ValueError("Partition overlaps or is incomplete")
    early = set(sql["train"] + sql["dev"])
    if not set(sql["train2"] + sql["dev2"]) <= early:
        raise ValueError("Later SQL search used a holdout question")

    def dbs(split):
        return {groups[str(i)] for i in sql[split]}

    if dbs("test_unseen") & (dbs("train") | dbs("dev") | dbs("test_seen")) or dbs("train2") & dbs(
        "dev2"
    ):
        raise ValueError("Database split is not disjoint")
    return {
        "bird": {k: len(sql[k]) for k in sql if not k.endswith("_dbs")},
        "perf": {k: len(v) for k, v in perf.items()},
        "dev2_reused_train": len(set(sql["train"]) & set(sql["dev2"])),
    }


def checked(name, expected):
    data = records(name)
    manifest = RUNS / name / "manifest.json"
    meta = read(RUNS / name / "summary.json")
    actual = summarize(list(data.values()))
    if set(data) != set(expected) or any(meta.get(k) != v for k, v in actual.items()):
        raise ValueError(f"Summary or split mismatch for {name}")
    if manifest.is_file():
        m = read(manifest)
        bench, h, _ = name.split("-", 2)
        if m["tasks"] != list(data) or m["harness_sha256"] != tree_hash(HARNESSES / bench / h):
            raise ValueError(f"Manifest mismatch for {name}")
    shared = manifest.is_file() and "shared_prefix" in m
    if shared or any("cached_from" in r for r in data.values()):
        from .prefix import verify_rows, balanced_round, digest, PARENT

        if (
            not shared
            or bench != "bird"
            or m["shared_prefix"]["sha256"] != verify_frozen(PARENT)["sha256"]
        ):
            raise ValueError("Paired SQL records require an unchanged shared first stage")
        if (HARNESSES / bench / h / "base.py").read_bytes() != (PARENT / "harness.py").read_bytes():
            raise ValueError("Source does not match the shared first stage")
        if balanced_round(h) and m["shared_prefix"].get("pairing_sha256") != digest(
            (HISTORY / "transfer-pairing.json").read_text()
        ):
            raise ValueError("Paired SQL schedule changed after this run")
        verify_rows(name, data)
    for i, r in data.items():
        if not 0 <= r["score"] <= 1 or r["score"] != (r.get("grade") or {}).get("score", 0):
            raise ValueError(f"Invalid recorded grade for {name}/{i}")
    return data


def arm(bench, harness, split, k):
    ids = splits(bench)[split]
    return [checked(f"{bench}-{harness}-{split}-r{i}", ids) for i in range(1, k + 1)]


def subset(runs, ids):
    return [{i: x[i] for i in sorted(ids)} for x in runs]


def pool(*arms):
    if not arms or len({len(a) for a in arms}) != 1:
        raise ValueError("Mismatched number of repeats")
    runs = []
    for group in zip(*arms):
        combined = {i: r for sample in group for i, r in sample.items()}
        if len(combined) != sum(len(sample) for sample in group):
            raise ValueError("Pooling would count the same question twice")
        runs.append(combined)
    return runs


def describe(runs):
    info = summarize_arm(runs)
    rows = [r for run in runs for r in run.values()]
    info["positive_repeats"] = [
        sum(sum(run[i]["score"] > 0 for run in runs) == n for i in runs[0])
        for n in range(len(runs) + 1)
    ]
    info.update(
        positive=[sum(r["score"] > 0 for r in run.values()) for run in runs],
        usd=math.fsum(r["cost"] for r in rows),
        total_tokens=sum(r["prompt_tokens"] + r["completion_tokens"] for r in rows),
        seconds=math.fsum(r["wall_seconds"] for r in rows),
        tasks_with_errors=sum(r.get("errors", 0) > 0 for r in rows),
    )
    if any("cached_from" in r for r in rows):
        if not all("cached_from" in r for r in rows):
            raise ValueError("Cannot mix shared and independent SQL runs")
        info["shared"] = {
            "parent_usd": math.fsum(r["cached_usd"] for r in rows),
            "parent_calls": sum(r["cached_calls"] for r in rows),
            "added_calls": sum(r["calls"] - r["cached_calls"] for r in rows),
            "incremental_usd": math.fsum(r["cost"] - r["cached_usd"] for r in rows),
            "elapsed_per_task": math.fsum(r["actual_elapsed"] for r in rows) / len(rows),
            "decisions": dict(
                Counter((r.get("result") or {}).get("review", r["status"]) for r in rows)
            ),
        }
    return info


def compare(a, b):
    return {"baseline": describe(a), "frozen": describe(b), "paired": paired(a, b)}


def perf_check(arms):
    ref = read(SPLITS / "perf_reference.json")
    ids = {x["id"]: x["instance_id"] for x in read(SPLITS / "perf_instances.json")}
    for arm_runs in arms:
        for run in arm_runs:
            for i, r in run.items():
                g = r.get("grade") or {}
                if not r["score"]:
                    continue
                if not g.get("diff") or g["why"] not in ("partial", "full"):
                    raise ValueError("Positive score without tested edit")
                ratio = g["base_seconds"] / g["new_seconds"]
                expected = (
                    0 if ratio < 1.1 else min(1.0, math.log(ratio) / math.log(ref[ids[i]]["speedup"]))
                )
                if round(expected, 3) != r["score"]:
                    raise ValueError(f"Performance score mismatch for {i}")


def benchmark(bench):
    state = read(HISTORY / bench / "state.json")
    name = state["final"]
    freeze = verify_frozen(HARNESSES / bench / name)
    if tree_hash(HARNESSES / bench / freeze["source"]) != freeze["sha256"]:
        raise ValueError(f"Source and snapshot disagree for {bench}")
    data = {"snapshot": freeze, "name": name, "splits": {}, "groups": []}
    arms = {}
    if bench == "bird":
        data["actions"] = {}
        data["omit_database"] = {}
    for split in HOLDOUTS[bench]:
        a, b = [arm(bench, h, split, RULE["holdout_runs"]) for h in (BASE, name)]
        data["splits"][split] = compare(a, b)
        arms[split] = (a, b)
        if bench == "bird":
            groups = read(SPLITS / "bird_databases.json")
            data["actions"][split] = {
                "baseline": summarize_paths(BASE, split, a),
                "frozen": summarize_paths(name, split, b),
            }
            data["omit_database"][split] = {}
            for group in sorted({groups[str(i)] for i in a[0]}):
                ids = [i for i in a[0] if groups[str(i)] == group]
                rest = sorted(a[0].keys() - set(ids))
                if rest:
                    data["omit_database"][split][group] = dict(
                        n=len(rest),
                        delta=math.fsum(
                            (y[i]["score"] - x[i]["score"]) for i in rest for x, y in zip(a, b)
                        )
                        / (len(rest) * len(a)),
                    )
                data["groups"].append(
                    {"group": group, "split": split, **compare(subset(a, ids), subset(b, ids))}
                )
        else:
            perf_check([a, b])
            data["trace_usage"] = {
                "baseline": verify_code_traces(BASE, split, a),
                "frozen": verify_code_traces(name, split, b),
            }
            for i in sorted(a[0]):
                data["groups"].append(
                    {
                        "group": i,
                        "split": split,
                        **compare(subset(a, [i]), subset(b, [i])),
                        "speedups": [(r[i].get("grade") or {}).get("speedup") for r in b],
                    }
                )
    if bench == "bird":
        (a, b), (c, d) = arms.values()
        data["splits"]["pooled"] = compare(pool(a, c), pool(b, d))
    return data


def history(bench):
    results = []
    for e in load_jsonl(HISTORY / bench / "experiments.jsonl"):
        raw = e.get("measured", {})
        row = {
            k: e[k]
            for k in (
                "round",
                "parent",
                "candidate",
                "decision",
                "reason",
                "rejudged",
                "protocol",
                "screen",
                "lesson",
                "proposal_source",
                "sha256",
                "screen_parent_repeats",
            )
            if k in e
        }
        n = e["round"]
        if row.get("sha256") and tree_hash(HARNESSES / bench / e["candidate"]) != row["sha256"]:
            raise ValueError(f"Candidate code changed since {bench} {e['candidate']}")
        design = HISTORY / bench / "policies" / f"g{n:02d}.json"
        if design.is_file():
            proposal = read(design)
            row.setdefault("proposal_source", proposal.get("source") or proposal.get("parent"))
            if "policy" in proposal["proposal"]:
                if (
                    read(HARNESSES / bench / e["candidate"] / "policy.json")
                    != proposal["proposal"]["policy"]
                ):
                    raise ValueError(f"Policy does not match its proposal for {bench} {e['candidate']}")
        row["split"] = e.get("development_split") or ("dev2" if bench == "bird" and n >= 5 else "dev")
        if e.get("pilot"):
            row["pilot"] = {k: v["mean"] for k, v in e["pilot"].items()}
        if raw:
            # Historical rounds store rounded scores. Load the unrounded task evidence.
            a = arm(bench, e["parent"], row["split"], len(raw["parent_dev"]))
            b = arm(bench, e["candidate"], row["split"], len(raw["candidate_dev"]))
            row["result"] = compare(a, b)
            if "shared" in row["result"]["frozen"]:
                changes = []
                for draw in b:
                    original = {
                        name: records(name)
                        for name in sorted({r["cached_from"] for r in draw.values()})
                    }
                    prev = {i: original[r["cached_from"]][i] for i, r in draw.items()}
                    changes.append(
                        dict(
                            parent_correct=sum(int(r["score"]) for r in prev.values()),
                            fixed=sum(r["score"] > prev[i]["score"] for i, r in draw.items()),
                            lost=sum(r["score"] < prev[i]["score"] for i, r in draw.items()),
                            changed=sum(
                                r["result"]["sql"] != prev[i]["result"]["sql"] for i, r in draw.items()
                            ),
                        )
                    )
                row["shared_comparison"] = {"first": changes[0], "draws": changes}
            if e.get("protocol") == "design-v3":
                path = HISTORY / bench / "screens" / (e["candidate"] + ".json")
                if path.is_file():
                    proof = read(path)
                    count = proof["parent_repeats"]
                    first = decision(bench, a[:count], b[:1], screen=True)
                    if not (
                        0 < count <= len(a)
                        and proof["parent"] == e["parent"]
                        and proof["candidate"] == e["candidate"]
                        and proof["split"] == row["split"]
                        and proof["screen"] == first
                        and proof["parent_sha256"] == tree_hash(HARNESSES / bench / e["parent"])
                        and proof["candidate_sha256"] == tree_hash(HARNESSES / bench / e["candidate"])
                        and first["reason"] == e["screen"]
                        and (len(b) > 1) == (first["decision"] == "confirm")
                    ):
                        raise ValueError("Development screen and confirmation disagree")
                result = decision(bench, a, b, screen=len(b) == 1)
                if result["decision"] != e["decision"] or result["measured"]["paired"] != raw["paired"]:
                    raise ValueError(f"Decision replay failed for {bench} {e['candidate']}")
            else:
                row["retrospective"] = True
                # The comparison here is a sensitivity check, never a new decision.
                # Use exactly the repeats available at that point in the record.
                first = decision(bench, a, b[:1], screen=True)
                sensitivity = {"screen": first["decision"], "parent_repeats": len(a)}
                if min(len(a), len(b)) >= RULE["confirm_runs"][bench]:
                    recheck = decision(bench, a, b)
                    sensitivity.update(confirmation=recheck["decision"], reason=recheck["reason"])
                row["v3_sensitivity"] = sensitivity
        results.append(row)
    return results


def accounts():
    # The distributable keeps the old ledger separate from a new evaluator's spend limit.
    ledger = PROVENANCE / "ledger.jsonl"
    rows = load_jsonl(ledger if ledger.exists() else LEDGER)
    totals = defaultdict(
        lambda: dict(attempts=0, successful=0, prompt_tokens=0, completion_tokens=0, cost=0.0)
    )
    by_tag = defaultdict(float)
    models = Counter()
    providers = defaultdict(Counter)
    for r in rows:
        tag = r["tag"].split(":")[0]
        label = bucket(r)
        if label.startswith("Holdout") and r["role"] != "executor":
            raise ValueError("Improvement call in a holdout run")
        if ("-test" in tag or "-livecheck-" in tag) and (
            r["role"] != "executor" or (r["model"] and r["model"] != EXECUTOR)
        ):
            raise ValueError("Wrong role or model for holdout")
        for key in [label, "Total"]:
            line = totals[key]
            line["attempts"] += 1
            line["successful"] += r["status"] == "ok"
            for k in ("prompt_tokens", "completion_tokens", "cost"):
                line[k] += r[k] or 0
        if r.get("model"):
            models[r["model"]] += 1
            providers[label][r.get("provider") or "unknown"] += 1
        by_tag[tag] += r["cost"]
    return {
        "ledger": dict(totals),
        "tags": dict(sorted(by_tag.items())),
        "models": dict(models),
        "providers": {k: dict(v) for k, v in providers.items()},
    }


EXECUTOR = read(CONFIG)["executor"]["model"]


def design_charges(attempt, ledger):
    """Reconcile the original design before any later use of that generation number."""
    charges = [r for r in ledger if r["tag"] == attempt["tag"]][: attempt["attempts"]]
    actual = math.fsum(r["cost"] for r in charges)
    if (
        len(charges) != attempt["attempts"]
        or any(r["role"] != "improver" for r in charges)
        or [r["completion_tokens"] for r in charges] != attempt["completion_tokens"]
        or not math.isclose(actual, attempt["cost_usd"], abs_tol=1e-9)
    ):
        raise ValueError("Unexecuted SQL design cost disagrees with ledger")
    return {"attempts": len(charges), "cost": actual}


def compile_snapshot():
    from diagnostics.last_turn import replay

    out = {
        "splits": verify_partitions(),
        "rule": RULE,
        "config": read(CONFIG),
        "accounting": accounts(),
    }
    out["last_turn"] = replay()
    for bench in HOLDOUTS:
        out[bench] = benchmark(bench)
        out[bench]["history"] = history(bench)
    if (HISTORY / "transfer-frozen.json").exists():
        out["transfer"] = followup(out["bird"])
        spent = out["accounting"]["ledger"]["Follow-up, SQL"]["cost"]
        incremental = out["transfer"]["splits"]["pooled"]["frozen"]["shared"]["incremental_usd"]
        if spent + 0.001 < incremental:
            raise ValueError("Follow-up recorded use exceeds billed charges")
        out["transfer"].update(provider_usd=spent, additional=spent - incremental)
        from diagnostics.live_check import RECEIPT, collect

        if RECEIPT.is_file():
            check = collect()
            live_spend = out["accounting"]["ledger"]["Live check, SQL"]["cost"]
            if live_spend + 0.0001 < check["reviewed"]["usd"]:
                raise ValueError("Fresh sample usage exceeds the billed live requests")
            out["live_check"] = {**check, "provider_usd": live_spend}
    if (HISTORY / "transfer-design-attempt.json").exists():
        attempt = read(HISTORY / "transfer-design-attempt.json")
        archive = PROVENANCE / "ledger.jsonl"
        out["design_only"] = design_charges(
            attempt, load_jsonl(archive if archive.is_file() else LEDGER)
        )
    engine = HARNESSES / "perf" / out["perf"]["name"]
    out["capabilities"] = {
        k: (engine / (k + ".py")).is_file() for k in ("examples", "review", "edits", "probe")
    }
    for key, category in (("baseline", "Holdout, baseline"), ("frozen", "Holdout, frozen")):
        saved = math.fsum(
            out[bench]["splits"][split][key]["usd"] for bench in HOLDOUTS for split in HOLDOUTS[bench]
        )
        out["accounting"][key] = {
            "retained": saved,
            "additional": out["accounting"]["ledger"][category]["cost"] - saved,
        }
    extra = math.fsum(r["baseline"]["extra"].get("usd", 0.0) for r in out["bird"]["actions"].values())
    out["accounting"]["baseline"]["trace_prefix_usd"] = extra
    if any(
        x["additional"] < -0.001 for x in (out["accounting"]["baseline"], out["accounting"]["frozen"])
    ):
        raise ValueError("Holdout spending exceeds ledger total")
    if not math.isclose(out["accounting"]["baseline"]["additional"], extra, abs_tol=0.001):
        raise ValueError("Additional baseline cost cannot be reconciled to duplicate SQL traces")
    out["audits"] = {}
    for name in ["bird", "perf"]:
        p = PROVENANCE / f"{name}_regrade.json"
        if p.is_file():
            rows = read(p)
            if len({(r["run"], r["id"]) for r in rows}) != len(rows):
                raise ValueError("Duplicate regrade record")
            expected = {}
            for split in HOLDOUTS[name]:
                for harness in (BASE, out[name]["name"]):
                    for k in range(1, RULE["holdout_runs"] + 1):
                        run = f"{name}-{harness}-{split}-r{k}"
                        expected.update({(run, i): r["score"] for i, r in records(run).items()})
            if {(r["run"], r["id"]): r["original"] for r in rows} != expected:
                raise ValueError("Audit does not cover the precise holdout records")
            for row in rows:
                if "regraded" not in row:
                    continue
                same = (
                    row["original"] == row["regraded"]
                    if name == "bird"
                    else (row["original"] > 0) == (row["regraded"] > 0)
                )
                if same != (row["status"] in ("match", "same_side")):
                    raise ValueError("Inconsistent audit status")
            out["audits"][name] = dict(Counter(r["status"] for r in rows))
            if name == "perf":
                out["audits"]["perf_details"] = rows
    for name in (
        "training_checks",
        "module_tests",
        "guard_replay",
        "holdout_checks",
        "behavior_checks",
        "symbolic_checks",
        "guard_comparison",
        "column_docs",
    ):
        p = PROVENANCE / f"{name}.json"
        if p.is_file():
            out["audits"][name] = read(p)
    if (PROVENANCE / "sql_fidelity.json").is_file():
        from diagnostics.sql_fidelity import SAVED, summarize as fidelity_summary

        out["audits"]["fidelity"] = fidelity_summary(read(SAVED))
    if (PROVENANCE / "sql_agreement.json").is_file():
        from diagnostics.agreement import SAVED as AGREEMENT, summarize as agreement_summary

        agreement = agreement_summary(read(AGREEMENT))
        for group, rows in agreement["splits"].items():
            for version, details in rows.items():
                source = (
                    out["transfer"]["splits"][group]["frozen"]
                    if version == "final2"
                    else (out["bird"]["splits"][group]["baseline" if version == BASE else "frozen"])
                )
                if details["correct_repeats"] != source["positive_repeats"] or not math.isclose(
                    details["single_usd"], source["cost"], abs_tol=1e-9
                ):
                    raise ValueError("Inconsistent repeat counts or cost in SQL agreement study")
        out["audits"]["agreement"] = agreement
    if (PROVENANCE / "selection.json").exists():
        selection = read(PROVENANCE / "selection.json")
        included = {r["instance_id"] for r in selection["candidates"] if r["disposition"] == "included"}
        if (
            included != set(read(SPLITS / "perf_reference.json"))
            or len({r["instance_id"] for r in selection["candidates"]}) != len(selection["candidates"])
            or selection["counts"] != dict(Counter(r["disposition"] for r in selection["candidates"]))
        ):
            raise ValueError("Local task selection does not agree with the performance split")
        out["audits"]["selection"] = selection["counts"]
    if "holdout_checks" in out["audits"]:
        verify_code_checks(out["audits"]["holdout_checks"], out["perf"])
    if "behavior_checks" in out["audits"]:
        evidence = out["audits"]["behavior_checks"]
        verify_code_checks(evidence, out["perf"], behavior=True)
        evidence["sensitivity"] = sensitivity_after_checks(evidence, out["perf"])
    if "symbolic_checks" in out["audits"]:
        extra = out["audits"]["symbolic_checks"]
        failures = verify_symbolic_checks(extra, out["audits"]["holdout_checks"])
        extra["failures"] = failures
        extra["sensitivity"] = sensitivity_after_checks(
            out["audits"]["behavior_checks"], out["perf"], failures
        )
    docs = out["audits"].get("column_docs", {})
    if docs:
        groups = read(SPLITS / "bird_databases.json")
        expected = Counter(groups[str(i)] for split in HOLDOUTS["bird"] for i in splits("bird")[split])
        if {group: row["verified_attempts"] for group, row in docs.items()} != {
            group: n * RULE["holdout_runs"] for group, n in expected.items()
        }:
            raise ValueError("Column documentation audit is incomplete")
        for split in HOLDOUTS["bird"]:
            for k in range(1, RULE["holdout_runs"] + 1):
                name = f"bird-{out['bird']['name']}-{split}-r{k}"
                for tid, r in records(name).items():
                    start = (
                        (RUNS / name / "traj" / f"{tid}.jsonl").read_text().splitlines()[-r["calls"]]
                    )
                    trace = json.loads(start)
                    if "column_docs_sha256" in trace:
                        checksum = trace["column_docs_sha256"]
                    else:
                        prompt = next(
                            m["content"] for m in trace["new_messages"] if m["role"] == "user"
                        )
                        block = prompt.partition("\n\nColumn meanings (what each column contains):\n")[
                            2
                        ].partition("\n\nQuestion: ")[0]
                        checksum = hashlib.sha256(block.encode()).hexdigest()
                    if checksum != docs[groups[str(tid)]]["sha256"]:
                        raise ValueError(f"Column metadata mismatch in {name}/{tid}")
    out["pilots"] = {}
    for key in ("bird", "perf"):
        suffix = "gate" if key == "bird" else "train-r1"
        data = {}
        ids = (
            sorted(random.Random(2026).sample(splits(key)["train2"], 32))
            if key == "bird"
            else splits(key)["train"]
        )
        for d in sorted(RUNS.glob(f"{key}-*-{suffix}")):
            if not (d / "summary.json").exists():
                continue
            if read(d / "summary.json")["n"] != len(ids):
                continue
            rows = checked(d.name, ids)
            gen = d.name.split("-")[1]
            data[gen] = describe([rows])
        if key == "bird":
            for gen in {e["parent"] for e in out[key]["history"] if "pilot" in e} | {"g02"}:
                if gen not in data:
                    data[gen] = describe(subset(arm("bird", gen, "train2", 1), ids))
        for row in out[key]["history"]:
            for k, v in row.get("pilot", {}).items():
                if not math.isclose(data[row[k]]["mean"], v, abs_tol=1e-12):
                    raise ValueError(f"Pilot values changed for {key} {row['candidate']}")
        out["pilots"][key] = dict(sorted(data.items()))
    return out


def show(data):
    for bench in HOLDOUTS:
        meta = data[bench]["snapshot"]
        print(f"\n{bench}  {meta['source']}  SHA-256 {meta['sha256']}")
        for split, row in data[bench]["splits"].items():
            a, b, d = row["baseline"], row["frozen"], row["paired"]
            print(
                f"  {split:12}  n={d['n']:3}  {a['mean']:.4f} -> {b['mean']:.4f}  "
                f"delta {d['delta']:+.4f}  paired 95% [{d['ci95'][0]:+.4f}, {d['ci95'][1]:+.4f}]"
            )
            for name, r in (("base", a), ("final", b)):
                print(
                    f"    {name:5}  {' '.join(f'{x:.4f}' for x in r['scores'])}  "
                    f"SD {r['sd']:.4f}  {r['calls']:.2f} calls  {r['wall_seconds']:.1f}s  ${r['cost']:.5f} per task"
                )
    if "transfer" in data:
        trial = data["transfer"]
        print(
            f"\nSQL follow-up with shared first stages, {trial['snapshot']['source']}    SHA-256 {trial['snapshot']['sha256']}"
        )
        for split, x in trial["splits"].items():
            p = x["paired"]
            rev = trial["reviews"][split]
            print(
                f"  {split:12}  baseline {p['control']:.4f} -> original {rev['paired']['control']:.4f} -> reviewed {p['candidate']:.4f}"
                f"  baseline delta {p['delta']:+.4f} [{p['ci95'][0]:+.4f}, {p['ci95'][1]:+.4f}]"
                f"  review delta {rev['paired']['delta']:+.4f} [{rev['paired']['ci95'][0]:+.4f}, {rev['paired']['ci95'][1]:+.4f}]"
                f"  fixed {rev['corrected']}, lost {rev['lost']}"
            )
            f = x["frozen"]
            print(
                f"    reviewed   {'  '.join(f'{v:.4f}' for v in f['scores'])}  SD {f['sd']:.4f}"
                f"  {f['calls']:.2f} calls  {f['wall_seconds']:.1f}s  ${f['cost']:.5f} per task"
            )
        print(
            "  Prior public comparison was known. This is a paired follow-up, with full two-stage usage estimated."
        )
    if "live_check" in data:
        live = data["live_check"]
        r = live["reviewed"]
        print(
            f"Separate fresh SQL check   {r['tasks']} questions x {r['repeats']} runs    "
            f"initial {sum(live['initial'])} -> reviewed {sum(r['positive'])} correct    "
            f"{r['calls']:.2f} calls  {r['wall_seconds']:.1f}s  ${r['cost']:.5f} per task"
        )
    if "agreement" in data["audits"]:
        s = data["audits"]["agreement"]["splits"]["test_unseen"]["final2"]
        print(
            f"  New databases   {s['never_correct']} missed all three times, {s['same_wrong']} returned the same wrong rows."
        )
        print(
            f"  Retrospective vote only   {s['paired']['candidate']:.2%} for {s['mean_draws']:.2f} draws per question. Excluded from headline."
        )
    if "symbolic_checks" in data["audits"]:
        t = data["audits"]["symbolic_checks"]["sensitivity"]
        print(
            f"  Separate performance check   {t['flagged']} positive attempts failed extra examples. Mean if zeroed {t['frozen']['mean']:.4f}."
        )
    print("\nRecorded API spend, including retries and interrupted evaluations")
    for key, line in data["accounting"]["ledger"].items():
        print(f"  {key:28} ${line['cost']:.4f}")
    print(
        "Validated partitions, repeated task IDs, task grades, summary arithmetic, frozen code and v3 decisions."
    )


def verify_code_checks(checks, perf, behavior=False):
    """Prove every positive patch is represented, including repeated identical diffs."""
    if checks["frozen_sha256"] != perf["snapshot"]["sha256"]:
        raise ValueError("Extra performance checks are from a different frozen version")
    expected = {}
    for solver in (BASE, perf["name"]):
        for k in range(1, RULE["holdout_runs"] + 1):
            run = f"perf-{solver}-test-r{k}"
            for i, r in records(run).items():
                if r["score"] > 0:
                    expected[run, i] = hashlib.sha256(r["grade"]["diff"].encode()).hexdigest()
    actual = {(r["run"], r["id"]): r["patch_sha256"] for r in checks["rows"]}
    if (
        expected != actual
        or len(actual) != len(checks["rows"])
        or len(expected) != checks["scoring_patches"]
        or len({(i, h) for (_, i), h in expected.items()}) != checks["distinct_patches"]
    ):
        raise ValueError("Missing or changed performance patch in independent checks")
    if behavior:
        unique = {}
        for row in checks["rows"]:
            key = row["id"], row["patch_sha256"]
            result = {k: row[k] for k in ("comparisons", "differences", "examples")}
            if (
                unique.setdefault(key, result) != result
                or not 0 <= result["differences"] <= result["comparisons"]
                or result["comparisons"] <= 0
                or len(result["examples"]) != min(6, result["differences"])
            ):
                raise ValueError("Inconsistent independent comparison")
        for name in ("comparisons", "differences"):
            if checks["distinct_" + name] != sum(v[name] for v in unique.values()):
                raise ValueError("Invalid independent observation counts")
        return
    by_run = {(r["run"], r["id"]): r for r in checks["rows"]}
    for r in checks["rows"]:
        measured = by_run.get((r["measured_run"], r["id"]))
        if measured is None or any(
            r[k] != measured[k]
            for k in ("patch_sha256", "module_tests", "observation", "neighbor_status", "measured_run")
        ):
            raise ValueError("Independent checks can be shared only for identical edits")


def verify_symbolic_checks(checks, fingerprints):
    """Every inconclusive matrix fingerprint must have matched source and input coverage."""
    from diagnostics.symbolic_checks import SEEDS, INVERSE_INPUTS

    expected = {
        (r["run"], r["id"]): r["patch_sha256"]
        for r in fingerprints["rows"]
        if r["observation"] != "match"
    }
    actual = {(r["run"], r["id"]): r["patch_sha256"] for r in checks["rows"]}
    if (
        checks["frozen_sha256"] != fingerprints["frozen_sha256"]
        or checks["seeds"] != list(SEEDS)
        or len(actual) != len(checks["rows"])
        or actual != expected
    ):
        raise ValueError("Symbolic checks must cover the precise unresolved patches")
    labels = {15: list(map(str, SEEDS)), 16: list(INVERSE_INPUTS)}
    failed = []
    for row in checks["rows"]:
        tests = row["checks"]
        if [t["input"] for t in tests] != labels.get(row["id"]):
            raise ValueError("Missing or reordered symbolic input")
        failures = []
        for t in tests:
            if t.get("pristine_check") is not True or any(
                type(t.get(field)) is not bool for field in ("same_value", "edited_check")
            ):
                raise ValueError("Invalid original or incomplete symbolic comparison")
            if not t["same_value"] and (
                not t.get("before") or not t.get("after") or t["before"] == t["after"]
            ):
                raise ValueError("Missing evidence of the symbolic discrepancy")
            if not t["same_value"] or not t["edited_check"]:
                failures.append(t["input"])
        if failures:
            failed.append(dict(run=row["run"], id=row["id"], inputs=failures))
    return failed


def sensitivity_after_checks(info, perf, additional=()):
    """Retain all tasks and repeats. Count each flagged attempt at most once."""
    flagged = {(r["run"], r["id"]) for r in info["rows"] if r["differences"]}
    flagged.update((r["run"], r["id"]) for r in additional)
    result = {"flagged": len(flagged)}
    arms = []
    for key, h in (("baseline", BASE), ("frozen", perf["name"])):
        trials = []
        for k in range(1, RULE["holdout_runs"] + 1):
            name = f"perf-{h}-test-r{k}"
            rows = records(name)
            trials.append(
                {i: {"score": 0 if (name, i) in flagged else row["score"]} for i, row in rows.items()}
            )
        arms.append(trials)
        rates = [math.fsum(r["score"] for r in draw.values()) / len(draw) for draw in trials]
        result[key] = {
            "scores": rates,
            "mean": math.fsum(rates) / len(rates),
            "positive": sum(r["score"] > 0 for draw in trials for r in draw.values()),
        }
    result["paired"] = paired(*arms)
    return result


def review_summary(original, reviewed):
    counts = Counter()
    question_effects = Counter()
    transitions = defaultdict(Counter)
    by_origin = defaultdict(Counter)
    draws = []
    for before, after in zip(original, reviewed, strict=True):
        per_run = Counter()
        for i, r in after.items():
            a = before[i]
            result = r.get("result") or {}
            x, y = int(a["score"]), int(r["score"])
            question_effects[i] += y - x
            kind = (
                ("submitted" if result["submitted"] else "unfinished")
                if "submitted" in result
                else "unavailable"
            )
            stage = by_origin[kind]
            stage.update(attempts=1, initial=x, reviewed=y)
            old = (a.get("grade") or {}).get("why", a.get("status", "unknown"))
            new = (r.get("grade") or {}).get("why", r.get("status", "unknown"))
            transitions[old][new] += 1
            changed = int((a.get("result") or {}).get("sql") != result.get("sql"))
            per_run.update(
                changed=changed,
                corrected=int(y > x),
                lost=int(y < x),
                same_sql_flip=int(not changed and y != x),
            )
            stage.update(changed=changed, corrected=int(y > x), lost=int(y < x))
        counts.update(per_run)
        draws.append(dict(per_run))
    return {
        **dict(counts),
        "draws": draws,
        "paired": paired(original, reviewed),
        "better_questions": sum(x > 0 for x in question_effects.values()),
        "worse_questions": sum(x < 0 for x in question_effects.values()),
        "same_questions": sum(x == 0 for x in question_effects.values()),
        "transitions": {k: dict(v) for k, v in sorted(transitions.items())},
        "origin": {k: dict(v) for k, v in sorted(by_origin.items())},
    }


def followup(original):
    from diagnostics.transfer import verify_followup

    receipt = verify_followup()
    name = receipt["name"]
    source = receipt["snapshot"]["source"]
    decision_rows = [r for r in original["history"] if r["decision"] == "accepted"]
    if (
        not decision_rows
        or decision_rows[-1]["candidate"] != source
        or not decision_rows[-1].get("shared_comparison")
    ):
        raise ValueError("The follow-up must match the last confirmed prospective review")
    meta = {
        "name": name,
        "snapshot": receipt["snapshot"],
        "splits": {},
        "groups": [],
        "reviews": {},
        "omissions": {},
    }
    dbs = read(SPLITS / "bird_databases.json")
    all_runs = []
    expected = {}
    for split in HOLDOUTS["bird"]:
        trio = [arm("bird", h, split, RULE["holdout_runs"]) for h in (BASE, "final", name)]
        before, initial, after = trio
        all_runs.append(trio)
        meta["splits"][split] = compare(before, after)
        meta["reviews"][split] = review_summary(initial, after)
        for j, trial in enumerate(after, 1):
            run = f"bird-{name}-{split}-r{j}"
            expected.update({(run, i): r["score"] for i, r in trial.items()})
            if not all(r.get("cached_from") == f"bird-final-{split}-r{j}" for r in trial.values()):
                raise ValueError("Mismatched follow-up draw")
        for group in sorted({dbs[str(i)] for i in before[0]}):
            ids = [i for i in before[0] if dbs[str(i)] == group]
            a, b, c = [subset(stage, ids) for stage in trio]
            meta["groups"].append(
                dict(group=group, split=split, **compare(a, c), review=review_summary(b, c))
            )
            rest = before[0].keys() - set(ids)
            if rest:
                delta = math.fsum(
                    c[i]["score"] - a[i]["score"] for a, c in zip(before, after) for i in rest
                )
                meta["omissions"][group] = delta / (len(rest) * len(after))
    a, b, c = [pool(x, y) for x, y in zip(*all_runs)]
    meta["splits"]["pooled"] = compare(a, c)
    meta["reviews"]["pooled"] = review_summary(b, c)
    audit = read(PROVENANCE / "transfer_regrade.json")
    if len(audit) != len(expected) or {(r["run"], r["id"]): r["original"] for r in audit} != expected:
        raise ValueError("Follow-up regrade must cover every trial")
    for r in audit:
        if "regraded" in r and (r["regraded"] == r["original"]) != (r["status"] == "match"):
            raise ValueError("Follow-up regrade mismatch")
    meta["audit"] = dict(Counter(r["status"] for r in audit))
    return meta
