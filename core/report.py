"""Render the English report and machine-readable evidence from the same recorded tasks."""

from collections import Counter

from .accounting import spend
from .paths import ROOT
from .runner import atomic_json
from .snapshot import PROVENANCE, accounts, compile_snapshot, read


def cost_table():
    def render(report):
        lines = [f"{'category':26} {'attempts':>8} {'input tok':>12} {'output tok':>12} {'USD':>9}"]
        for key, row in sorted(report.items()):
            lines.append(
                f"{key:26} {row['attempts']:8} {row['prompt_tokens']:12} {row['completion_tokens']:12} {row['cost']:9.4f}"
            )
        return "\n".join(lines)

    live = spend()
    if (PROVENANCE / "ledger.jsonl").exists():
        return (
            "Recorded experiment\n"
            + render(accounts()["ledger"])
            + ("\n\nNew requests\n" + render(live) if live else "")
        )
    return render(live)


def score(v, sql):
    return f"{100 * v:.2f}%" if sql else f"{v:.4f}"


def change(v, sql):
    return f"{100 * v:+.2f} pp" if sql else f"{v:+.4f}"


def interval(row, sql):
    l, h = row["ci95"]
    return f"[{l * 100:+.2f}, {h * 100:+.2f}] pp" if sql else f"[{l:+.4f}, {h:+.4f}]"


def named_cost(tags, bench, candidate):
    # A generation owns its trials and revisions, but a concurrent run with a different tag never contributes.
    group = candidate[:3]
    idx = int(group[1:])
    extra = {
        f"improve-{bench}-{idx}",
        f"lesson-{bench}-{idx}",
        f"describe-{bench}-{group}",
        f"design-{bench}-{group}",
    }
    return sum(v for key, v in tags.items() if key in extra or key.startswith(f"{bench}-{group}"))


def results_md(d):
    bird, perf = d["bird"], d["perf"]
    rows = [
        ("Familiar databases", bird["splits"]["test_seen"], True),
        ("New databases", bird["splits"]["test_unseen"], True),
        ("All SQL questions", bird["splits"]["pooled"], True),
        ("SymPy performance", perf["splits"]["test"], False),
    ]
    ledger = d["accounting"]["ledger"]
    dev_cost = sum(ledger[k]["cost"] for k in ("Development, Qwen", "Development, GLM"))
    paired = rows[-1][1]["paired"]
    perf_result = (
        "The local performance score improved"
        if paired["delta"] > 0
        else "The local performance comparison showed no gain"
    )
    out = [
        "# Evaluation results",
        "",
        "The original frozen SQL harness answered 62.53% of questions correctly across three runs, up from 51.73%. "
        "The increase came mainly from new questions on familiar databases. That first comparison alone did not establish a gain on new databases.",
        "",
        f"{perf_result} from {paired['control']:.4f} to {paired['candidate']:.4f} across seven reserved SymPy workloads. "
        "All estimates use public tasks. The evaluator's private holdout has never been available.",
        "",
        "## Holdout results",
        "",
        "SQL uses execution accuracy, abbreviated EX. A percentage point is written as pp. Code uses a normalized continuous score. "
        "Each task appeared in all three paired evaluations. The combined SQL row weights each question equally.",
        "",
        "| Split | Tasks | Baseline | Frozen | Change | Paired 95% interval |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    if d.get("transfer"):
        trial = d["transfer"]
        a = trial["splits"]["test_unseen"]
        review = trial["reviews"]["test_unseen"]
        p = review["paired"]
        pooled = trial["splits"]["pooled"]["paired"]
        out[2:2] = [
            f"**After review, new-database accuracy was {score(p['candidate'], True)}** "
            f"({sum(a['frozen']['positive'])}/{p['n'] * a['frozen']['repeats']} attempts). This was "
            f"{change(p['delta'], True)} versus the original solver and {change(a['paired']['delta'], True)} versus the baseline. "
            f"The review fixed {review['corrected']} attempts and lost {review['lost']}. "
            f"Across all 250 SQL questions, the reviewed solver reached {score(pooled['candidate'], True)}.",
            "",
            "The original public results below were known before the follow-up. The follow-up version was selected on development data and frozen before rescoring. "
            "The initial SQLite actions were replayed and each review used new Qwen requests. "
            "[The paired follow-up](#frozen-follow-up-on-the-same-public-sql-questions) reports both comparisons separately.",
            "",
        ]
    if "symbolic_checks" in d["audits"]:
        diag = d["audits"]["symbolic_checks"]["sensitivity"]
        title = out.index("## Holdout results")
        out[title:title] = [
            f"Extra behavioral checks found errors in {diag['flagged']} positively scored edits. "
            f"Giving them zero credit lowers the performance mean to **{diag['frozen']['mean']:.4f}**. "
            "All attempts remain in the denominator. [See the counterexamples](#resolving-the-matrix-comparisons).",
            "",
        ]
    for label, r, sql in rows:
        p = r["paired"]
        out.append(
            f"| {label} | {p['n']} | {score(p['control'], sql)} | {score(p['candidate'], sql)} | {change(p['delta'], sql)} | {interval(p, sql)} |"
        )
    out += [
        "",
        "The intervals resample tasks 10,000 times with seed 2026 after averaging repeats within each task. "
        "They describe the sampled questions or workloads and ignore clustering within databases. "
        "Three databases and seven code tasks give limited evidence for transfer. SD below is the sample standard deviation of the three run means.",
        "",
        "## What each run cost",
        "",
        "Time, calls, token counts and API cost are averages per task. Time includes sandbox startup, model waits, tool execution and grading. "
        "Concurrent workers and provider latency varied. Wall time does not isolate solver speed.",
        "",
        "| Split | Arm | Run 1 | Run 2 | Run 3 | SD | Calls | Input tokens | Output tokens | Seconds | USD |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, r, sql in rows:
        for name in ["baseline", "frozen"]:
            a = r[name]
            runs = " | ".join(score(x, sql) for x in a["scores"])
            out.append(
                f"| {label} | {name} | {runs} | {score(a['sd'], sql)} | {a['calls']:.2f} | {a['prompt_tokens']:,.0f} | {a['completion_tokens']:,.0f} | {a['wall_seconds']:.1f} | {a['cost']:.5f} |"
            )
    sqlrow = bird["splits"]["pooled"]
    code = perf["splits"]["test"]
    out += [
        "",
        f"SQL API cost per question changed by {sqlrow['frozen']['cost'] / sqlrow['baseline']['cost'] - 1:+.1%}. "
        f"Performance API cost per task changed by {code['frozen']['cost'] / code['baseline']['cost'] - 1:+.1%}. "
        "Cost uses provider-reported USD. Model hosting hardware and electricity use were unavailable. "
        "The local grader used an Apple M4 Max with 14 logical CPUs and 36 GiB of memory. No local GPU job was used.",
        "",
        "## Regressions and variability",
        "",
        "For SQL, positive means correct. For performance, it includes partial credit. A stable fix moves from zero in all three baseline runs to positive in all three frozen runs. A stable loss reverses this. A flip means the same arm had both positive and zero outcomes across repeats.",
        "",
        "| Split | First fixes | First losses | Stable fixes | Stable losses | Baseline flips | Frozen flips |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for label, r, sql in rows:
        p = r["paired"]
        out.append(
            f"| {label} | {p['first_fixed']} | {p['first_broken']} | {p['stable_fixed']} | {p['stable_broken']} | {p['within_control_flips']} | {p['within_candidate_flips']} |"
        )
    out += [
        "",
        "## SQL transfer by database",
        "",
        "| Database | Exposure | Questions | Baseline EX | Frozen EX | Change |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for r in bird["groups"]:
        p = r["paired"]
        out.append(
            f"| {r['group']} | {'new' if r['split'] == 'test_unseen' else 'familiar'} | {p['n']} | {score(p['control'], True)} | {score(p['candidate'], True)} | {change(p['delta'], True)} |"
        )
    out += [
        "",
        "The frozen SQL solver reduced wrong column counts by 54 on familiar databases across 450 attempts. "
        "On the 300 new-database attempts, 16 fewer wrong column counts coincided with 14 more wrong values and seven more wrong row counts. "
        "One error category per attempt describes the first detected difference. The counts do not identify a causal effect of any one prompt change.",
        "",
        "| SQL outcome | Familiar baseline | Familiar frozen | New baseline | New frozen |",
        "|---|---:|---:|---:|---:|",
    ]
    counts = [x[arm]["outcomes"] for x in (rows[0][1], rows[1][1]) for arm in ("baseline", "frozen")]
    for name in sorted(set().union(*counts)):
        out.append(f"| {name} | " + " | ".join(str(c.get(name, 0)) for c in counts) + " |")
    out += sql_diagnostics(d)
    out += revision_evidence(d)
    out += transfer_evidence(d)
    out += extra_evidence(d)
    out += [
        "",
        "## Performance by workload",
        "",
        "The code comparison covers a reproducible subset of SWE-efficiency. For a patch with passing covering tests and speedup of at least 1.10×, "
        "the score is `min(1, log(speedup) / log(reference speedup))`. All other outcomes score zero. "
        "Speedup divides the pristine minimum time by the edited minimum time on the same machine. A dash means there is no measured patch speedup. "
        "This local proxy does not establish full benchmark performance or equivalence on all inputs.",
        "",
        "| Instance | Baseline mean | Frozen mean | Frozen scores in order | Frozen speedups in order |",
        "|---|---:|---:|---|---|",
    ]
    insts = {x["id"]: x["instance_id"] for x in read(ROOT / "splits/perf_instances.json")}
    for r in perf["groups"]:
        speeds = ", ".join(("-" if s is None else f"{s:.2f}×") for s in r["speedups"])
        scores = ", ".join(f"{s:.3f}" for s in r["frozen"]["scores"])
        out.append(
            f"| {insts[r['group']]} | {r['baseline']['mean']:.4f} | {r['frozen']['mean']:.4f} | {scores} | {speeds} |"
        )
    out.append("")
    for name in ("baseline", "frozen"):
        outcomes = code[name]["outcomes"]
        out.append(
            f"- The {name} arm produced "
            + ", ".join(f"{n} {why.replace('_', ' ')}" for why, n in sorted(outcomes.items()))
            + "."
        )
    out += code_diagnostics(d)
    out += independent_patch_evidence(d)
    out += [
        "",
        "## Selection history",
        "",
        "The original SQL g02 failed its first decision. After changing the rule, the original run and one more run per arm were averaged and g02 was accepted. "
        "This decision was retrospective. In those two development runs, g02 versus g01 showed 23 first-run fixes and 21 losses, with 10 stable fixes and three stable losses. "
        "The g02 snapshot predates its public holdout measurements.",
        "",
        "The second SQL development pool separated entire databases within that phase. Fifty of its 125 questions had previously appeared in training. "
        "A historical phase-two operator note included aggregate public scores after the g02 freeze. "
        "Treat subsequent SQL work as exploration. The current feedback path excludes operator notes and uses structured training and development records.",
        "",
        "The prospective rule in `history/design-v3.json` applies from performance g02 and SQL g07. After one screen, a candidate must confirm on three performance repeats or two SQL development repeats. "
        "Acceptance requires a gain of at least 0.02 with at least 90% positive task-bootstrap draws, or a cost ratio at most 0.70 with a score loss no larger than 0.005. "
        "Stable losses cannot exceed half the stable fixes. A rejected update leaves the incumbent intact.",
        "",
    ]
    out += rule_sensitivity(d)
    for bench in ("bird", "perf"):
        out += [
            f"### {'SQL' if bench == 'bird' else 'Performance'} decisions",
            "",
            "| Candidate | Parent | Data | Parent mean | Trial mean | Decision | Tagged USD |",
            "|---|---|---|---:|---:|---|---:|",
        ]
        seen = set()
        for row in d[bench]["history"]:
            g = row["candidate"]
            reasons = row["reason"].split(" (")[0]
            if "result" in row:
                p = row["result"]["paired"]
                values = f"{p['control']:.4f} | {p['candidate']:.4f}"
                split = row["split"] + " × " + str(row["result"]["frozen"]["repeats"])
            elif "pilot" in row:
                values = f"{row['pilot']['parent']:.4f} | {row['pilot']['candidate']:.4f}"
                split = "training pilot"
            else:
                values = "— | —"
                split = "incomplete"
            tagged = (
                f"{named_cost(d['accounting']['tags'], bench, g):.4f}"
                if g[:3] not in seen
                else "included above"
            )
            seen.add(g[:3])
            verdict = row["decision"] + (" after review" if row.get("rejudged") else "")
            if row.get("protocol") == "design-v3":
                verdict += " on " + reasons
            out.append(f"| {g} | {row['parent']} | {split} | {values} | {verdict} | {tagged} |")
        out += [
            "",
            "Training pilots used the same 32 sampled SQL questions or all eight code tasks. Variant suffixes identify execution-engine changes within a policy generation. "
            "Training evidence is exploratory.",
            "",
            "| Solver | Pilot mean | Positive tasks | Calls per task | USD per task |",
            "|---|---:|---:|---:|---:|",
        ]
        for g, r in d["pilots"][bench].items():
            out.append(
                f"| {g} | {r['mean']:.4f} | {r['positive'][0]}/{r['tasks']} | {r['calls']:.2f} | {r['cost']:.5f} |"
            )
        out.append("")
    out += [
        "Each cost above covers the requests tagged to that generation, including variants, development measurements and abandoned attempts. "
        "Parent runs and setup calls are outside the candidate totals. Some earlier history rows used a concurrent wall-clock window and can double-count other work. The request ledger controls the figures here.",
        "",
        "## API accounting",
        "",
        "| Purpose | Attempts | Successful requests | Input tokens | Output tokens | USD |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for label in [
        "Development, GLM",
        "Development, Qwen",
        "Holdout, baseline",
        "Holdout, frozen",
        "Follow-up, SQL",
        "Live check, SQL",
        "Total",
    ]:
        if label not in ledger:
            continue
        row = ledger[label]
        out.append(
            f"| {label} | {row['attempts']:,} | {row['successful']:,} | {row['prompt_tokens']:,} | {row['completion_tokens']:,} | {row['cost']:.4f} |"
        )
    out += [
        "",
        f"Development cost ${dev_cost:.4f}. Scored baseline attempts cost ${d['accounting']['baseline']['retained']:.4f}. "
        f"Scored frozen attempts cost ${d['accounting']['frozen']['retained']:.4f}. "
        f"The ledger contains ${d['accounting']['baseline']['additional']:.4f} of extra baseline charges beyond retained task rows, mainly under the first familiar-database run tag. "
        "For 122 first-run tasks, the logs contained 867 successful calls before the scored trajectory. "
        f"These cost ${d['accounting']['baseline']['trace_prefix_usd']:.6f}. Every retained SQL request suffix matches the scored usage totals. "
        "All charges remain in total spend. Direct provider calls outside the captured ledger cannot be audited.",
        "",
        f"The initial performance g01 round accounts for ${named_cost(d['accounting']['tags'], 'perf', 'g01'):.4f} by request tag. "
        "Its legacy estimate included simultaneous SQL work. The historical figure remains in the experiment log.",
        "",
        "Successful requests by route are recorded under accounting.providers in metrics.json. No improvement-model request appears in either holdout arm.",
        "",
        "## Independent checks",
        "",
    ]
    if "bird" in d["audits"]:
        sql_check = d["audits"]["bird"]
        out.append(
            f"- Rerunning SQLite reproduced {sql_check.get('match', 0):,} of {sum(sql_check.values()):,} original SQL grades."
        )
    if "transfer" in d:
        follow = d["transfer"]["audit"]
        out.append(
            f"- Rerunning the reviewed SQL reproduced {follow.get('match', 0):,} of {sum(follow.values()):,} grades."
        )
    if "perf" in d["audits"]:
        timed = d["audits"]["perf"]
        out.append(
            f"- Independent timing and covering tests kept {timed.get('same_side', 0)} edits on the same side of the scoring threshold. "
            f"The other {timed.get('no_patch', 0)} attempts had no patch to time."
        )
    out += [
        "- Additional training probes exposed semantic errors that covering tests missed. The g04 rational-number patch differed on four of twelve extra calls. The g06 replacement matched all twelve. "
        "A g06 symbolic product patch changed three of seven extra outputs. The probes were designed after inspecting training changes and have no role in the reported score.",
        "- The original workload timer is limited to 200 repeats and a six-second target after at least three repeats. Long setup or single calls can exceed the target. Measurements run one graded pair at a time, but other processes may still compete for CPU.",
        "",
        "## Submitted code",
        "",
    ]
    for bench in ("bird", "perf"):
        x = d[bench]["snapshot"]
        out.append(
            f"- `harnesses/{bench}/{d[bench]['name']}/` came from `{x['source']}`. SHA-256 `{x['sha256']}`."
        )
    if d.get("transfer"):
        info = d["transfer"]
        out.append(
            f"- `harnesses/bird/{info['name']}/` came from `{info['snapshot']['source']}`. SHA-256 `{info['snapshot']['sha256']}`."
        )
    out += [
        "",
        "Run `./rsi replay` for an offline check. Run `./rsi report` to rebuild this report and `metrics.json`. "
        "Live reproduction and patch regrading instructions are in `README.md`.",
    ]
    return "\n".join(out) + "\n"


def write_report():
    data = compile_snapshot()
    text = results_md(data)
    atomic_json(ROOT / "metrics.json", data)
    (ROOT / "RESULTS.md").write_text(text)
    print("Rebuilt RESULTS.md and metrics.json from task rows.")


def sql_diagnostics(d):
    bird = d["bird"]
    lines = [
        "",
        "### Sensitivity to one database",
        "",
        "Remove each database in turn and recompute the gain across the remaining questions in the split. "
        "The documentation audit matches the block in each frozen request against a digest of the CSV-derived text. "
        "Text beyond a data type or an empty placeholder does not guarantee useful guidance.",
        "",
        "| Database omitted | Remaining questions | Change without it | Entries beyond type | Frozen attempts checked |",
        "|---|---:|---:|---:|---:|",
    ]
    for r in bird["groups"]:
        group = r["group"]
        omission = bird["omit_database"][r["split"]][group]
        docs = d["audits"]["column_docs"][group]
        c = docs["counts"]
        lines.append(
            f"| {group} | {omission['n']} | {change(omission['delta'], True)} | {c.get('more_than_type', 0)}/{c['listed']} | {docs['verified_attempts']} |"
        )
    lines += [
        "",
        "All eight familiar databases improved in the sample. Removing one leaves a gain between 16.67 and 19.38 points. "
        "Across the three new databases the corresponding range is −2.90 to +5.29 points. "
        "The uncertainty interval for each individual new database includes zero.",
        "",
        "On student club, correct answers fell from 73 to 65 of 111, while wrong values rose from 18 to 27. "
        "All 48 listed column entries had documentation beyond type information. "
        "Question 306 illustrates an aggregation error. Two frozen runs summed distinct monetary values and one counted repeated budget lines. "
        "The question needs one entry per member and budget identifier before summing. "
        "This inspection took place after freezing and had no role in solver selection.",
        "",
        "### Where the final SQL came from",
        "",
        "An answer counts as submitted if its SQL matches a submit action after trimming whitespace and a final semicolon. "
        "The last-turn limit is ten calls for the baseline and twelve for the frozen solver. A probe-only answer matches a run_sql call and no submission.",
        "",
        "| Split | Harness | Earlier submission | Final-turn submission | Probe only | Correct among probe only |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for split, s in bird["actions"].items():
        for arm, r in s.items():
            p = r["paths"]
            lines.append(
                f"| {split} | {arm} | {p.get('earlier_submit', {}).get('attempts', 0)} | "
                f"{p.get('last_submit', {}).get('attempts', 0)} | {p.get('probe_only', {}).get('attempts', 0)} | {p.get('probe_only', {}).get('correct', 0)} |"
            )
    study = d["last_turn"]
    p = study["paired"]
    lines += [
        "",
        "The two versions each produced 750 scored answers. Probe-only answers fell from 160 to 27. "
        "This association covers all harness changes together. The last-turn experiment below asks a narrower question.",
        "",
        "### Training experiment on the last turn",
        "",
        f"The pre-run plan selected every g02 train2 task reaching turn twelve ({p['n']} tasks). "
        "Replay restored the same first eleven tool calls with SQLite and blank assistant prose. "
        "The prefix digest matched for each task across six continuations. At the last turn Qwen could use both tools "
        "or receive a final instruction with only the submission tool. The order of arms alternated between repeats.",
        "",
        "| Final turn | Run 1 | Run 2 | Run 3 | Mean EX | Matching new submissions | Mean USD for this turn |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for k, label in (("free", "Both tools"), ("submit", "Submission prompt and tool")):
        a = study["arms"][k]
        rates = " | ".join(score(v, True) for v in a["scores"])
        lines.append(
            f"| {label} | {rates} | {score(a['mean'], True)} | {study['paths'][k].get('last_submit', 0)}/{a['tasks'] * a['repeats']} | {a['cost']:.6f} |"
        )
    result = (
        "The interval includes zero."
        if p["ci95"][0] <= 0 <= p["ci95"][1]
        else "The interval excludes zero in this cohort."
    )
    lines += [
        "",
        f"The task-paired change was {change(p['delta'], True)} with a 95% interval of {interval(p, True)}. {result} "
        "A submission counts only when the new response contains a matching submit action. An earlier valid query may be used as a fallback. "
        "This intervention combines an instruction and a tool restriction on long training cases. It cannot attribute the pooled holdout gain or measure the effect of column descriptions alone. "
        "The pre-run plan and offline replay are in history/sql-last-turn.json and diagnostics/last_turn.py.",
    ]
    return lines


def rule_sensitivity(d):
    rows = [
        "### Applying the later rule to earlier SQL evidence",
        "",
        "This calculation leaves the historical decisions untouched. It uses only the repeats recorded for each decision at that point. "
        "The confirmation column applies the numerical criterion whenever both sides have two repeats, even if a single screen would have stopped the trial.",
        "",
        "| Candidate | Repeats, parent / trial | First screen | Positive draws | Stable fixes / losses | Confirmation |",
        "|---|---:|---|---:|---:|---|",
    ]
    for r in d["bird"]["history"]:
        if "v3_sensitivity" not in r:
            continue
        v = r["v3_sensitivity"]
        x = r["result"]
        n, m = x["baseline"]["repeats"], x["frozen"]["repeats"]
        p = x["paired"]
        stable = f"{p['stable_fixed']} / {p['stable_broken']}" if min(m, n) >= 2 else "—"
        rows.append(
            f"| {r['candidate']}{' after review' if r.get('rejudged') else ''} | {n} / {m} | {v['screen']} | {p['positive_share']:.2%} | {stable} | {v.get('confirmation', 'insufficient repeats')} |"
        )
    rows += [
        "",
        "The initial g02 comparison still fails the screen. When both arms have two recorded runs it clears the later criteria. "
        "The single g03 run fails the screen. The g04 gain of 2.01 points has only 71.88% positive draws. "
        "The later g05 trial has five stable losses and no stable fixes. These figures help explain the decisions without converting them into prospective tests.",
        "",
    ]
    return rows


def code_diagnostics(d):
    rows = d["audits"].get("perf_details", [])
    if not rows:
        return []
    lines = [
        "",
        "### Reapplying the saved performance patches",
        "",
        "Each available patch was applied to a clean checkout for a second timing and test run. The recorded evaluation above stays fixed. "
        "Threshold crossings show sensitivity to a fresh measurement. No-patch outcomes remained in the original denominator.",
        "",
        "| Run | Task | Original ratio | New ratio | Original score | New score | Outcome |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]

    def ratio(x):
        return "—" if x is None else f"{x:.2f}×"

    for r in rows:
        if r["status"] == "no_patch":
            continue
        lines.append(
            f"| {r['run']} | {r['id']} | {ratio(r.get('original_ratio'))} | {ratio(r.get('ratio'))} | "
            f"{r['original']:.3f} | {r.get('regraded', '—')} | {r['status'].replace('_', ' ')} |"
        )
    for arm, h in (("baseline", "h1_baseline"), ("frozen", d["perf"]["name"])):
        subset = [r for r in rows if r["run"].startswith(f"perf-{h}-")]
        measured = sum("regraded" in r for r in subset)
        count = sum(r.get("regraded", 0) > 0 for r in subset)
        missing = sum(r["status"] == "incomplete_patch" for r in subset)
        lines += [
            "",
            f"The {arm} arm had {measured} regraded edits, {count} positive retimings and {missing} unavailable diffs. "
            f"All {len(subset)} recorded tasks are included in the audit.",
        ]
    return lines


def revision_evidence(d):
    trials = [r for r in d["bird"]["history"] if r["round"] >= 13 and "pilot" in r]
    if not trials:
        return []
    out = [
        "",
        "### Follow-up on cross-database SQL",
        "",
        "This work began after the public comparison above was known. The four development databases were separate from the four training databases for this stage. They are part of the original public development pool. No candidate received the questions, answers or individual errors of the development split through the improvement interface.",
        "",
        "The first alternative, g13, condensed exploration into a proposal and a check. The later candidates keep the entire g02 solver. Each task re-executes its recorded SQLite actions, verifies the original SQL digest, then makes new Qwen requests for review. The gateway never provides a score to the solver. This pairing separates review corrections from variation in the first answer. A fresh invocation makes all requests live.",
        "",
        "| Candidate | Pilot correct of 32 | First development pass | Same-pass fixes | Same-pass losses | Full USD per question | New USD per question | Decision |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in trials:
        k = row["candidate"]
        x = d["pilots"]["bird"][k]
        pilot = x["positive"][0]
        if "result" not in row:
            out.append(f"| {k} | {pilot} | — | — | — | — | — | {row['decision']} on training |")
            continue
        a = row["result"]["frozen"]
        detail = row.get("shared_comparison", {})
        f = detail.get("first", {})
        added = a.get("shared", {}).get("incremental_usd")
        cost = f"{added / (a['tasks'] * a['repeats']):.5f}" if added is not None else "—"
        out.append(
            f"| {k} | {pilot} | {a['positive'][0]}/{a['tasks']} | {f.get('fixed', '—')} | {f.get('lost', '—')} | {a['cost']:.5f} | {cost} | {row['decision']} |"
        )
    out += [
        "",
        "The original g02 development passes were 65/125 and 80/125. The screen requires 75/125 or a qualifying efficiency improvement against the two-pass mean of 58%. g14 fixed eight answers and lost one relative to the same 65 initial successes. Its 72/125 missed the screen, so no second g14 development run was authorized by the protocol. The first-stage draw affects whether a candidate reaches confirmation.",
        "",
        "Full cost includes the original request usage and new inference. Only newly issued requests add to the provider ledger. The time estimate combines the original recorded duration with the elapsed time after replay. Execution and fallback details, including any failed review, appear in the per-task records.",
        "",
        "g15 wrote an independent second solution before comparison. g16 instead specified the required columns, counting unit and population before examining the existing answer. g17 added measured column profiles. A draw assignment was recorded for future development screens from g17 onwards. It mixes the original two draws by a fixed hash of task IDs and swaps them on confirmation. It cannot change the decisions of g14 through g16. The holdout always retains the original repeat order.",
        "",
        "| Version | Development run | Original correct | Revised correct | Changed SQL | Fixed | Lost |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in trials:
        if "shared_comparison" not in row:
            continue
        for i, v in enumerate(row["shared_comparison"]["draws"], 1):
            out.append(
                f"| {row['candidate']} | {i} | {v['parent_correct']} | {v['parent_correct'] + v['fixed'] - v['lost']} | {v['changed']} | {v['fixed']} | {v['lost']} |"
            )
    for row in trials:
        if "shared_comparison" in row:
            m = row["result"]["frozen"]
            q = m["shared"]
            out.append(
                f"\n{row['candidate']} averaged {m['calls']:.2f} calls per question, including initial requests. "
                f"Review fell back to the original answer {q['decisions'].get('fallback', 0)} times across {m['tasks'] * m['repeats']} attempts."
            )
    for row in trials:
        if row.get("shared_comparison") and row["result"]["frozen"]["repeats"] == 2:
            p = row["result"]["paired"]
            actual = row["shared_comparison"]["draws"]
            fixed = sum(a["fixed"] for a in actual)
            lost = sum(a["lost"] for a in actual)
            out.append(
                f"\nAcross two development passes, {row['candidate']} fixed {fixed} attempts and lost {lost}, giving {change(p['delta'], True)} {interval(p, True)}. "
                f"Stable fixes numbered {p['stable_fixed']} and stable losses numbered {p['stable_broken']}. "
                f"The estimated difference was positive in {p['positive_share']:.2%} of paired resamples. The recorded decision was {row['decision']}."
            )
    if any(r["candidate"] == "g17" for r in trials):
        out.extend(
            [
                "",
                "The g17 reviewer sampled up to 2,048 rows from referenced tables, computed column profiles and tested a proposed replacement against SQLite. "
                "On the first confirmation attempt the prefix check stopped the run. Ten completed results were retained. "
                "The local request queue was enlarged and concurrency reduced before resuming the uncompleted tasks. The first-stage checks and promotion criteria stayed unchanged.",
            ]
        )
    if d.get("design_only"):
        skipped = d["design_only"]
        out.extend(
            [
                "",
                f"A concurrent design request for g18 returned no usable tool call in {skipped['attempts']} attempts. "
                f"These GLM calls cost USD {skipped['cost']:.4f} and appear in the development ledger. No g18 solver ran or entered selection.",
            ]
        )
    out.extend(
        [
            "",
            "In the g16 training pilot six second-stage arguments were truncated inside a string. The gateway reported a tool response but the JSON was incomplete. The first answer was retained in all six cases. These attempts stay in both the score and cost totals.",
        ]
    )
    return out


def independent_patch_evidence(d):
    info = d["audits"].get("holdout_checks")
    if info is None:
        return []
    out = [
        "",
        "### Independent behavior checks on positive patches",
        "",
        f"The independent audit covered all {info['scoring_patches']} positive attempts and {info['distinct_patches']} distinct task and patch pairs. "
        "It ran each available neighboring test module on pristine and edited source, excluding modules already in the covering suite. "
        "It also compared an observable result after two original runs agreed. Some workloads expose no stable return value. These checks leave the recorded local proxy score unchanged.",
    ]
    if info["rows"]:
        out += ["", "| Run | Task | Workload output | Additional test modules |", "|---|---:|---|---|"]
        for r in info["rows"]:
            out.append(f"| {r['run']} | {r['id']} | {r['observation']} | {r['neighbor_status']} |")
    out += [
        "",
        "A passing fingerprint cannot exclude changes on other inputs or side effects. Unavailable checks provide no behavioral assurance.",
    ]
    extra = d["audits"].get("behavior_checks")
    if extra:
        flags = [x for x in extra["rows"] if x["differences"]]
        sensitivity = extra["sensitivity"]
        out.extend(
            [
                "",
                "### Extra inputs after freezing",
                "",
                f"The {extra['distinct_patches']} distinct task and patch pairs were compared on {extra['distinct_comparisons']} additional inputs. "
                f"There were {extra['distinct_differences']} differences. {len(flags)} of the {extra['scoring_patches']} scoring attempts had at least one difference.",
                "",
                "These probes were designed after inspecting patches. Each ran on the pristine source twice and then on an edited copy. "
                "They compare return types and representations or exception classes. The Boolean simplification checks compare truth tables. "
                "Matching observations leave untested behavior, side effects and resource use unresolved.",
                "",
                f"Giving zero credit to every attempt with a detected difference would yield {sensitivity['baseline']['mean']:.4f} for the baseline and {sensitivity['frozen']['mean']:.4f} for the frozen solver. "
                "All tasks and attempts stay in the denominator. This sensitivity check leaves the original scores unchanged.",
            ]
        )
        if flags:
            out.extend(
                [
                    "",
                    "| Run | Task | Differences | Example | Pristine | Edited |",
                    "|---|---:|---:|---|---|---|",
                ]
            )
            for row in flags:
                ex = row["examples"][0]
                fields = [
                    str(ex[k]).replace("|", "&#124;").replace("\n", " ")[:84]
                    for k in ("case", "before", "after")
                ]
                out.append(
                    f"| {row['run']} | {row['id']} | {row['differences']}/{row['comparisons']} | "
                    + " | ".join(fields)
                    + " |"
                )
        out.extend(
            [
                "",
                "The largest measured speedup deserves particular caution. A prime-number edit extends and reuses a process-wide sieve. "
                "Repeated calls after initialization may be very fast while the first call and larger inputs can have different runtime and memory costs. "
                "The local benchmark uses minimum repeat time and caps the score at 1. The timing ratio is workload-specific.",
            ]
        )
    symbolic = d["audits"].get("symbolic_checks")
    if symbolic:
        adjusted = symbolic["sensitivity"]
        out.extend(
            [
                "",
                "### Resolving the matrix comparisons",
                "",
                "Two determinant fingerprints varied even on pristine code because the workload draws random inputs. "
                "For each patch, four fixed seeds produced the same expanded polynomial as the original and a second determinant computation. "
                "The recorded inverse also agreed after algebraic cancellation. Its printed denominator differed because one form was factored.",
                "",
                "| Run | Task | Matched checks | Failed inputs |",
                "|---|---:|---:|---|",
            ]
        )
        for row in symbolic["rows"]:
            tests = row["checks"]
            failures = [t["input"] for t in tests if not t["same_value"] or not t["edited_check"]]
            out.append(
                f"| {row['run']} | {row['id']} | {len(tests) - len(failures)}/{len(tests)} | {', '.join(failures) or 'None'} |"
            )
        out.extend(
            [
                "",
                "Two singular matrices revealed a real error. The original raised `NonInvertibleMatrixError` in both cases. "
                "The edit returned a matrix of complex infinities in one case and an expression with a zero denominator in the other.",
                "",
                f"**Combined sensitivity.** Assigning zero to all {adjusted['flagged']} positive attempts with a confirmed discrepancy "
                f"leaves {adjusted['frozen']['positive']} positive attempts out of 21. The adjusted mean is {adjusted['frozen']['mean']:.4f} "
                f"versus {adjusted['baseline']['mean']:.4f} for the baseline, with a task-paired 95% interval for the change of {interval(adjusted['paired'], False)}. "
                "The interval conditions on the examples tested. Other defects could still be present. Neither this calculation nor the extra cases entered selection or changed the recorded proxy score.",
            ]
        )
    return out


def transfer_evidence(d):
    trial = d.get("transfer")
    if not trial:
        return []
    source = trial["snapshot"]["source"]
    cohorts = [
        ("test_unseen", "New databases"),
        ("test_seen", "Familiar databases"),
        ("pooled", "All SQL"),
    ]
    out = [
        "",
        "### Frozen follow-up on the same public SQL questions",
        "",
        f"The development rule selected {source}. The reviewer was frozen as {trial['name']} before this comparison. "
        "The earlier public aggregate was already known. Each of the three original first stages was replayed with SQLite, then a separate Qwen review was generated. "
        "The table distinguishes the gain over the human baseline from the effect of review on the same initial answers. "
        "Intervals resample questions with all three repeats together.",
        "",
        "| Group | Baseline | Original g02 | With review | Change vs baseline | Review effect | Review fixes | Review losses |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for split, label in cohorts:
        p = trial["splits"][split]["paired"]
        r = trial["reviews"][split]
        q = r["paired"]
        out.append(
            f"| {label} | {score(p['control'], True)} | {score(q['control'], True)} | {score(q['candidate'], True)} | "
            f"{change(p['delta'], True)} {interval(p, True).removesuffix(' pp')} | {change(q['delta'], True)} {interval(q, True).removesuffix(' pp')} | "
            f"{r['corrected']} | {r['lost']} |"
        )
    out += [
        "",
        "Changes are percentage points with paired 95% intervals. Fixes and losses count individual attempts over all repeats.",
        "",
        "| Database | Exposure | Baseline | Original | Review | Change vs baseline | Change vs original |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for group in trial["groups"]:
        p = group["paired"]
        q = group["review"]["paired"]
        out.append(
            f"| {group['group']} | {'new' if group['split'] == 'test_unseen' else 'familiar'} | "
            f"{score(p['control'], True)} | {score(q['control'], True)} | {score(q['candidate'], True)} | "
            f"{change(p['delta'], True)} | {change(q['delta'], True)} |"
        )
    leave = [trial["omissions"][r["group"]] for r in trial["groups"] if r["split"] == "test_unseen"]
    out += [
        "",
        f"Removing one of the three new databases gives a baseline comparison from {change(min(leave), True)} to {change(max(leave), True)}.",
        "",
        "| Reviewed cohort | EX in run order | EX SD | Calls | Input tokens | Output tokens | Estimated seconds | Full USD per answer |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for split, label in cohorts:
        s = trial["splits"][split]["frozen"]
        out.append(
            f"| {label} | {', '.join(score(x, True) for x in s['scores'])} | {score(s['sd'], True)} | "
            f"{s['calls']:.2f} | {s['prompt_tokens']:,.0f} | {s['completion_tokens']:,.0f} | {s['wall_seconds']:.1f} | {s['cost']:.5f} |"
        )
    s = trial["splits"]["pooled"]["frozen"]
    a = s["shared"]
    count = s["tasks"] * s["repeats"]
    out += [
        "",
        f"The two-stage estimate counts {a['parent_calls']:,} initial and {a['added_calls']:,} additional requests. "
        f"The mean actual elapsed time during paired replay was {a['elapsed_per_task']:.1f} seconds per answer. "
        "The full estimate combines prior elapsed time with the incremental time after replay. Fresh end-to-end timing may differ.",
        "",
        f"The full estimated cost across {count} scored attempts was USD {s['usd']:.4f}, including USD {a['parent_usd']:.4f} of original first-stage usage. "
        f"Only USD {trial['provider_usd']:.4f} was newly billed for follow-up inference. Replayed calls are excluded from new provider spend.",
        "",
        f"Review ended in a fallback to the original on {a['decisions'].get('fallback', 0)} of {count} attempts. "
        "Malformed or truncated tool output can trigger that fallback. Execution failures and kept answers stay in the denominator. "
        f"Re-execution outcomes were {', '.join(str(v) + ' ' + k for k, v in sorted(trial['audit'].items()))}.",
        "",
        f"The follow-up solver is in `harnesses/bird/{trial['name']}/`. SHA-256 `{trial['snapshot']['sha256']}`. "
        "The original solver and all original comparisons remain available.",
    ]
    review = trial["reviews"]["test_unseen"]
    data = trial["splits"]["test_unseen"]
    out.extend(
        [
            "",
            "#### Where the new-database gains came from",
            "",
            "| Pass | Original correct | Reviewed correct | Queries changed | Fixed | Lost |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for i, change_row in enumerate(review["draws"]):
        hits = data["frozen"]["positive"][i]
        initial = hits - change_row["corrected"] + change_row["lost"]
        out.append(
            f"| {i + 1} | {initial} | {hits} | {change_row['changed']} | {change_row['corrected']} | {change_row['lost']} |"
        )
    p = review["paired"]
    old = review["origin"].get("submitted", {})
    extra = review["origin"].get("unfinished", {})
    out.extend(
        [
            "",
            f"Among {p['n']} questions, {review['better_questions']} gained at least one successful run, "
            f"{review['worse_questions']} lost at least one on net and {review['same_questions']} had the same total. "
            f"{p['stable_fixed']} moved from three misses to three hits and {p['stable_broken']} moved in the other direction.",
            "",
            f"Of the {review['corrected']} corrected attempts, {old.get('corrected', 0)} already had a submitted answer. "
            f"The other {extra.get('corrected', 0)} came from {extra.get('attempts', 0)} unfinished attempts. "
            "Review helped beyond the original last-turn intervention.",
            "",
            "| Initial outcome | Correct after review | Incorrect after review |",
            "|---|---:|---:|",
        ]
    )
    for kind, counts in review["transitions"].items():
        fixed = counts.get("correct", 0)
        out.append(f"| {kind.replace('_', ' ')} | {fixed} | {sum(counts.values()) - fixed} |")
    out.extend(
        [
            "",
            "The numeric-format diagnostic means near-equality under a 1% heuristic. It may include calculation differences. It does not award partial credit.",
            "",
            "The following cases were inspected after the follow-up was frozen. Each can be traced by question ID in the original and reviewed test_unseen records.",
            "",
            "- **Repeated fix, question 172.** Averaging over matches gave players with many appearances more weight. Selecting distinct player identifiers before averaging height changed 187.05 cm to 186.43 cm on all three passes.",
            "- **Incomplete fix, question 306.** On the third pass the reviewer retained distinct member and budget pairs and removed the second deduplication on the amount. The other two passes remained wrong.",
            "- **Both losses, pass two.** Question 167 asked only for a name. The revision included the average as an extra column. On question 493 the revised join included both bond endpoints but counted repeated bonds. It returned 4.05 instead of 2.02.",
            "",
            "The official private tasks were unavailable. This follow-up addresses performance on the same public sample, with three databases and no selection on the new scores.",
        ]
    )
    return out


def extra_evidence(d):
    out = []
    if d.get("live_check"):
        x = d["live_check"]
        a = x["reviewed"]
        n = a["tasks"] * a["repeats"]
        out.extend(
            [
                "",
                "### Fresh end-to-end spot check",
                "",
                f"A separate check generated both stages live on {a['tasks']} prespecified public questions, three per reserved database. "
                f"It began with {sum(x['initial'])}/{n} correct and ended with {sum(a['positive'])}/{n}. "
                f"The reviewed rate was {score(a['mean'], True)}, with {', '.join(str(v) for v in a['positive'])} correct out of {a['tasks']} across runs. "
                f"There were {x['fixes']} fixes and {x['losses']} losses. "
                f"The change was {change(x['paired']['delta'], True)} with a task-paired 95% interval of {interval(x['paired'], True)}.",
                "",
                f"On the same {a['tasks']} questions in the main comparison, the baseline had {sum(x['previous_on_same_ids']['h1_baseline'])}/{n} correct. "
                f"The original solver had {sum(x['previous_on_same_ids']['final'])}/{n} and review had {sum(x['previous_on_same_ids']['final2'])}/{n}. "
                "These are overlapping subsets of the primary runs. The live check generated no new baseline.",
                "",
                f"These attempts averaged {a['calls']:.2f} requests, {a['prompt_tokens']:,.0f} input tokens, {a['completion_tokens']:,.0f} output tokens, "
                f"{a['wall_seconds']:.1f} seconds and USD {a['cost']:.5f} each. They added USD {x['provider_usd']:.4f} to provider spend.",
                "",
                "The selection hash and schedule were fixed while the main follow-up was in progress. No outcomes entered the sampling function. "
                "The check verifies live execution without cached calls. It reuses nine public questions and is too small to estimate an independent effect. "
                "It is excluded from all primary comparisons. See history/transfer-live-check.json and diagnostics/live_check.py.",
            ]
        )
    if "fidelity" in d["audits"]:
        out.extend(
            [
                "",
                "### SQL score sensitivity",
                "",
                "As a stricter retrospective check, require the final SQL to read a table and match the reference row multiplicities, while still ignoring order. "
                "A model may have learned the right literal during exploration and submitted it as a constant. An observed table read alone cannot establish semantic correctness. "
                "The two exclusion counts may overlap. The original execution score stays unchanged.",
                "",
                "| Split | Solver | EX hits | No table read | Different multiplicity | Both checks passed | Stricter rate |",
                "|---|---|---:|---:|---:|---:|---:|",
            ]
        )
        for split, arms in d["audits"]["fidelity"].items():
            for arm, t in arms.items():
                out.append(
                    f"| {split} | {arm} | {t['correct']} | {t['no_table_read']} | {t['different_multiplicity']} | "
                    f"{t['both']}/{t['total']} | {score(t['rate'], True)} |"
                )
    agreement = d["audits"].get("agreement")
    if agreement:
        out += repeat_evidence(agreement)
    return out


def repeat_evidence(agreement):
    data = agreement["splits"]["test_unseen"]["final2"]
    questions = agreement["questions"]
    n = data["paired"]["n"]
    counts = data["correct_repeats"]
    out = [
        "",
        "### What still fails on new databases",
        "",
        f"Of {n} questions, the reviewed solver answered {counts[3]} correctly in all three runs "
        f"and {counts[1] + counts[2]} correctly some of the time. "
        f"It missed {counts[0]} every time. In {data['same_wrong']} of those cases all three queries returned the same wrong rows.",
        "",
        "| Database | Always correct | Two hits | One hit | All missed | Same wrong result three times |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for db in sorted({r["database"] for r in questions}):
        block = [r for r in questions if r["database"] == db]
        row = Counter(sum(r["scores"]) for r in block)
        repeat = sum(not any(r["scores"]) and len(set(r["outputs"])) == 1 for r in block)
        out.append(f"| {db} | {row[3]} | {row[2]} | {row[1]} | {row[0]} | {repeat} |")
    misses = Counter(reason for q in questions for reason in q["reasons"] if reason != "correct")
    out.extend(
        [
            "",
            f"Among the {sum(misses.values())} misses, the first discrepancy was a wrong value "
            f"{misses['wrong_value']} times, a row count mismatch {misses['wrong_row_count']} times, a near numeric mismatch "
            f"{misses['numeric_format']} times or a column count mismatch {misses['wrong_column_count']} times.",
            "",
            "### Would voting over multiple attempts help?",
            "",
            "This is a retrospective calculation with the same three attempts. Stop if two executed answers return the same set of rows. "
            "Otherwise try the third and take the majority, retaining the first executable query if there is no majority. An execution failure gets no vote. "
            "The selector sees only result groupings. All six orderings receive equal weight and the interval resamples questions. "
            "Cost is the sum of the consumed attempts, including initial requests. No model was called for this calculation.",
            "",
            "| Split | Solver | Single EX | Vote EX | Difference and 95% interval | Mean attempts | Single USD | Vote USD |",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    labels = {"h1_baseline": "Baseline", "final": "Original", "final2": "Reviewed"}
    for group, rows in agreement["splits"].items():
        for arm, r in rows.items():
            p = r["paired"]
            out.append(
                f"| {'New' if group == 'test_unseen' else 'Familiar'} | {labels[arm]} | "
                f"{score(p['control'], True)} | {score(p['candidate'], True)} | {change(p['delta'], True)} {interval(p, True).removesuffix(' pp')} | "
                f"{r['mean_draws']:.2f} | {r['single_usd']:.5f} | {r['vote_usd']:.5f} |"
            )
    out.extend(
        [
            "",
            f"The new-database estimate for the reviewer costs {data['vote_usd'] / data['single_usd']:.2f}× as much per question. "
            "The interval for the change includes zero. These are overlapping orders of the same three draws. "
            "The calculation was performed after evaluation, was never eligible for selection and is excluded from the frozen results. "
            "An independent deployment would require new requests and a separate evaluation.",
        ]
    )
    return out
