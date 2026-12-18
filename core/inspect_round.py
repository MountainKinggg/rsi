"""Read a historical decision, including revisions, without creating a new experiment."""

import difflib
import re
from pathlib import Path

from .final import tree_hash
from .paths import HARNESSES, HISTORY, ROOT
from .snapshot import history, load_jsonl, read


def compact(text, n):
    text = " ".join(str(text or "").split())
    return text[:n] + "…" if len(text) > n else text


def print_source(path, pattern):
    if not path.is_file():
        return
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if re.search(pattern, line):
            print(f"  {path.relative_to(ROOT)}:{n}   {line.strip()[:75]}")
            break


def inspect_round(bench, candidate=None, diff=False):
    directory = HISTORY / bench
    state = read(directory / "state.json")
    frozen = state.get("final")
    if bench == "bird" and (HISTORY / "transfer-frozen.json").is_file():
        from diagnostics.transfer import verify_followup

        trial = verify_followup()
        original = read(HARNESSES / bench / "final" / "FROZEN.json")["source"]
        followup = trial["snapshot"]["source"]
        print(
            f"Published SQL snapshot   final = {original}    Paired follow-up   {trial['name']} = {followup}"
        )
        print(f"Inspect either generation with --candidate {original} or --candidate {followup}.")
        if candidate is None:
            candidate = followup
    if candidate is None:
        candidate = (
            read(HARNESSES / bench / frozen / "FROZEN.json")["source"] if frozen else state["best"]
        )
    items = history(bench)
    details = load_jsonl(directory / "experiments.jsonl")
    pairs = [(a, b) for a, b in zip(items, details, strict=True) if a["candidate"] == candidate]
    if not pairs:
        choices = ", ".join(dict.fromkeys(r["candidate"] for r in items))
        raise ValueError(f"No recorded decision for {candidate}. Choose one of {choices}.")
    latest, raw = pairs[-1]
    parent = latest["parent"]
    old, new = [HARNESSES / bench / key for key in (parent, candidate)]
    print(f"{bench}   {parent} -> {candidate}   {len(pairs)} recorded decision(s)")
    print("SHA-256", tree_hash(new))
    print("Changed files", ", ".join(raw.get("files_changed", [])) or "none")
    design = directory / "policies" / f"g{latest['round']:02d}.json"
    if design.exists():
        print("Design evidence", design.relative_to(ROOT), "   Source", latest.get("proposal_source"))
    p = raw.get("proposal") or {}
    for key, label in (("hypothesis", "Diagnosis"), ("expected", "Prediction"), ("change", "Change")):
        if p.get(key):
            print(f"\n{label}\n  {compact(p[key], 440)}")
    if latest.get("pilot"):
        f = latest["pilot"]
        print(f"\nTraining pilot   {f['parent']:.4f} -> {f['candidate']:.4f}")
    for n, (row, _) in enumerate(pairs, 1):
        print(f"\nDecision {n}   {row['decision'].upper()}   {row['reason']}")
        if "result" not in row:
            continue
        summary = row["result"]
        a, b, p = summary["baseline"], summary["frozen"], summary["paired"]
        print(
            f"  {row['split']}   {p['n']} tasks    {p['control']:.4f} -> {p['candidate']:.4f}   change {p['delta']:+.4f}"
        )
        for label, r in (("Parent", a), ("Candidate", b)):
            print(
                f"  {label:<11} {'  '.join(f'{x:.4f}' for x in r['scores'])}    {r['calls']:.2f} calls/task   USD {r['cost']:.5f}/task"
            )
        if "shared_comparison" in row:
            for k, v in enumerate(row["shared_comparison"]["draws"], 1):
                print(
                    f"  Starting answers for pass {k}   {v['parent_correct']}/{p['n']} correct, "
                    f"corrected {v['fixed']}, broke {v['lost']}, changed {v['changed']} queries"
                )
            print("  The decision compares with the mean of all available parent repeats.")
        else:
            print(f"  First run   {p['first_fixed']} fixes, {p['first_broken']} losses")
        if min(a["repeats"], b["repeats"]) > 1:
            print(f"  All runs    {p['stable_fixed']} stable fixes, {p['stable_broken']} stable losses")
            print(f"  Positive paired bootstrap draws   {p['positive_share']:.2%}")
        if row.get("retrospective"):
            print("  Historical evaluation. Paired statistics here are retrospective.")
    if raw.get("lesson"):
        print("\nRecorded lesson\n ", compact(raw["lesson"], 520))
    print("\nSource locations")
    for path, token in [
        (new / "harness.py", r"^def solve"),
        (ROOT / "core/agent.py", r"def check_train"),
        (ROOT / "core/search.py", r"^def screen"),
        (ROOT / "core/improve.py", r"def decide"),
        (ROOT / "core/evidence.py", r"^def decision"),
        (ROOT / "core/final.py", r"^def freeze"),
    ]:
        print_source(path, token)
    if diff:
        for path in raw.get("files_changed", []):
            if (
                path.endswith((".json", ".py", ".md"))
                and not Path(path).is_absolute()
                and ".." not in Path(path).parts
            ):
                before, after = old / path, new / path
                lines = lambda f: f.read_text().splitlines() if f.is_file() else []
                print(
                    "\n".join(
                        difflib.unified_diff(
                            lines(before),
                            lines(after),
                            str(before.relative_to(ROOT)),
                            str(after.relative_to(ROOT)),
                            lineterm="",
                        )
                    )
                )


def add_parser(sub):
    def run(opts):
        try:
            inspect_round(opts.bench, opts.candidate, opts.diff)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc

    p = sub.add_parser(
        "inspect",
        help="show an archived proposal, its decisions, measured changes and source locations",
    )
    p.add_argument("--bench", required=True, choices=["bird", "perf"])
    p.add_argument(
        "--candidate", help="generation, defaults to the most recently confirmed frozen version"
    )
    p.add_argument(
        "--diff", action="store_true", help="also print the source diff against the measured parent"
    )
    p.set_defaults(fn=run)
