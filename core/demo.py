"""An offline walk-through of real decisions and a scripted tool exchange with live SQLite."""

import importlib.util
import json
import sqlite3
import tempfile
import sys
from contextlib import closing
from pathlib import Path

from .evidence import decision, paired, records
from .final import verify_frozen
from .paths import HARNESSES, HISTORY, RUNS
from .snapshot import arm, read


class ScriptedExecutor:
    """Only model messages are scripted. The frozen SQL code executes both statements."""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools, **kwargs):
        self.calls += 1
        if self.calls == 1:
            query = "SELECT absent_column FROM books"
        elif self.calls == 2:
            feedback = messages[-1]["content"]
            if "no such column" not in feedback.lower():
                raise AssertionError("The SQL error did not reach the executor")
            print("    SQLite returned", feedback.strip().replace("\n", " ")[:115])
            query = "SELECT title FROM books ORDER BY copies DESC LIMIT 1"
        else:
            raise AssertionError("Unexpected extra model call")
        print(f"    submit #{self.calls}  {query}")
        return {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": str(self.calls),
                    "type": "function",
                    "function": {"name": "submit", "arguments": json.dumps({"sql": query})},
                }
            ],
        }


def sqlite_demo():
    folder = HARNESSES / "bird" / "final"
    verify_frozen(folder)
    spec = importlib.util.spec_from_file_location("frozen_sql_demo", folder / "harness.py")
    solver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(solver)
    with tempfile.TemporaryDirectory() as temp:
        db = Path(temp) / "books.sqlite"
        con = sqlite3.connect(db)
        try:
            con.executescript("""CREATE TABLE books(title TEXT, copies INTEGER);
              INSERT INTO books VALUES ('Waves',3),('Orbit',2);""")
            llm = ScriptedExecutor()
            result = solver.solve(
                {"db_path": str(db), "question": "Which book has the most copies?", "evidence": ""}, llm
            )
            rows = con.execute(result["sql"]).fetchall()
            if rows != [("Waves",)] or llm.calls != 2:
                raise AssertionError("Unexpected demo result")
            print("    Query result", rows)
        finally:
            con.close()


def load_solver(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def review_demo():
    """Run the exact two-stage application against a tiny database, with no API."""
    from diagnostics.transfer import verify_followup
    from .prefix import digest

    review = verify_followup()
    folder = HARNESSES / "bird" / review["name"]
    previous = sys.modules.get("base")
    try:
        sys.modules["base"] = load_solver("base", folder / "base.py")
        solver = load_solver("demo_review", folder / "harness.py")
    finally:
        if previous is None:
            sys.modules.pop("base", None)
        else:
            sys.modules["base"] = previous

    initial = "SELECT AVG(pages) FROM books JOIN loans ON books.id = loans.book_id"
    probe = "SELECT COUNT(*), COUNT(DISTINCT book_id) FROM loans"
    revised = "SELECT AVG(pages) FROM books WHERE id IN (SELECT book_id FROM loans)"
    question = "What is the average page count of books borrowed at least once? Count each book once."

    class Script:
        calls = 0

        def chat(self, messages, tools, **kwargs):
            self.calls += 1
            content = messages[-1]["content"]
            if self.calls == 1:
                name, args = "submit", dict(sql=initial)
            elif self.calls == 2:
                if "distinct non-null=2/3" not in content or "[[200.0]]" not in content:
                    raise AssertionError("Missing first answer or the profile of the repeated key")
                name = "challenge_result"
                args = dict(
                    contract="One row per borrowed book",
                    finding="wrong_grain",
                    evidence="Loan rows can repeat a book",
                    sql=revised,
                    probe=probe,
                )
            elif self.calls == 3:
                if "[[3, 2]]" not in content or "[[250.0]]" not in content:
                    raise AssertionError("The adjudicator did not receive the actual query results")
                name = "resolve_challenge"
                args = dict(
                    observation="Three loans refer to two books", choice="alternative", correction=""
                )
            else:
                raise AssertionError("Unexpected extra model call")
            if name not in {tool["function"]["name"] for tool in tools}:
                raise AssertionError("Tool missing from frozen solver")
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": str(self.calls),
                        "type": "function",
                        "function": dict(name=name, arguments=json.dumps(args)),
                    }
                ],
            }

    print("Frozen SQL review with local SQLite and scripted model replies")
    with tempfile.TemporaryDirectory() as temp:
        db = Path(temp) / "library.sqlite"
        with closing(sqlite3.connect(db)) as con:
            con.executescript("""CREATE TABLE books(id INTEGER PRIMARY KEY, pages INTEGER);
                     CREATE TABLE loans(book_id INTEGER REFERENCES books(id));
                     INSERT INTO books VALUES (1,100),(2,400),(3,700);
                     INSERT INTO loans VALUES (1),(1),(2);""")
            script = Script()
            result = solver.solve(dict(db_path=str(db), question=question, evidence=""), script)
            before, after = [con.execute(query).fetchone()[0] for query in (initial, result["sql"])]
            terms = con.execute(probe).fetchone()
            if (
                script.calls != 3
                or result["review"] != "alternate"
                or result["original_sha256"] != digest(initial)
                or (before, after, terms) != (200.0, 250.0, (3, 2))
            ):
                raise AssertionError("Frozen SQL review did not complete the planned check")
            print("    " + question)
            print(f"    First answer    {before:.0f} pages    {initial}")
            print(f"    Check           {terms[0]} loans, {terms[1]} books    {probe}")
            print(f"    Reviewed        {after:.0f} pages    {result['sql']}")
            print("    Each of the two borrowed books counts once. The third was never borrowed.")
            print(
                f"    The frozen {review['snapshot']['source']} code executed the queries. This example contributes no benchmark points."
            )
            return result


def main():
    print("1   Frozen SQL solver with live SQLite and scripted model replies")
    sqlite_demo()
    print("\n2   Recorded model actions on training example 79")
    print("    Request in brief: total cards in 2017 sets with a foreign-language name.")
    for h in ["h1_baseline", "g02"]:
        name = f"bird-{h}-train-r1"
        r = records(name)[79]
        print(f"    {h}  {r['calls']} calls  EX={int(r['score'])}")
        print("    " + " ".join(r["grade"]["sql"].split()))
    print("    Inspect harnesses/bird/final/harness.py and runs/bird-g02-train-r1/traj/79.jsonl.")
    print("\n3   Replay a failed performance screen on the original eight development workloads")
    old = arm("perf", "h1_baseline", "dev", 1)
    trial = arm("perf", "g03d", "dev", 1)
    outcome = decision("perf", old, trial, screen=True)
    if outcome["decision"] != "rejected":
        raise AssertionError("The recorded rollback did not reproduce")
    print("    ", outcome["decision"], outcome["reason"])
    print("    The best pointer stayed on h1_baseline for that round.")
    print("    Inspect core/improve.py, core/evidence.py and history/design-v3.json.")
    print("\n4   What two SQL development repeats reveal about regressions")
    d = paired(arm("bird", "g01", "dev", 2), arm("bird", "g02", "dev", 2))
    print(f"    First run: {d['first_fixed']} fixes and {d['first_broken']} losses.")
    print(f"    Stable on both repeats: {d['stable_fixed']} fixes and {d['stable_broken']} losses.")
    print("    This is a retrospective calculation. The original one-run decision was revisited.")
    print("\n5   A faster patch with incorrect behavior")
    proof = read(HISTORY.parent / "provenance" / "guard_replay.json")
    broken = next(row for row in proof if row["source"] == "g06c" and row["task_id"] == 14)
    if not broken["differences"] or broken["original_hits"] or broken["workload_matches"]:
        raise AssertionError("The training counterexample changed")
    print(
        f"    Original probes reaching the edited lines: {broken['original_hits']} of {broken['original_examples']}"
    )
    print(
        f"    Expanded probes reaching the edited lines: {broken['expanded_hits']} of {broken['expanded_examples']}"
    )
    print(f"    Differences observed: {broken['differences']}")
    print("    Example", broken["example"]["call"])
    print("    Before", broken["example"]["base"], "    Patched", broken["example"]["changed"])
    print("    Inspect diagnostics/guard_replay.py and provenance/guard_replay.json.")
    if (RUNS / "study-bird-last-submit-r3" / "summary.json").exists():
        from diagnostics.last_turn import replay

        study = replay()
        print("\n6   Paired training diagnostic on 28 identical final-turn contexts")
        for variant, label in [("free", "Both tools"), ("submit", "Submission prompt and tool")]:
            m = study["arms"][variant]
            print(
                f"    {label:<28} {m['mean']:.2%} EX, {study['paths'][variant].get('last_submit', 0)} matching submissions in {m['tasks'] * m['repeats']} calls"
            )
        delta = study["paired"]
        print(
            f"    Difference {delta['delta'] * 100:+.2f} percentage points, 95% interval [{delta['ci95'][0] * 100:+.2f}, {delta['ci95'][1] * 100:+.2f}]."
        )
        print("    This selected training cohort cannot establish the effect on the whole holdout.")
    if (HISTORY / "bird/screens/g14.json").exists():
        print("\n7   A SQL review helped its starting answers but missed the development screen")
        from .snapshot import checked, splits

        sample = splits("bird")["dev2"]
        start = checked("bird-g02-dev2-r1", sample)
        trial = checked("bird-g14-dev2-r1", sample)
        initial = sum(int(r["score"]) for r in start.values())
        revised = sum(int(r["score"]) for r in trial.values())
        fixed = sum(r["score"] > start[i]["score"] for i, r in trial.items())
        lost = sum(r["score"] < start[i]["score"] for i, r in trial.items())
        parent = arm("bird", "g02", "dev2", 2)
        outcome = decision("bird", parent, [trial], screen=True)
        if outcome != read(HISTORY / "bird/screens/g14.json")["screen"]:
            raise ValueError("Different first-pass review decision")
        print(
            f"    Initial {initial}/{len(sample)}. Review corrected {fixed} answers and broke {lost}. Revised {revised}/{len(sample)}."
        )
        print("    ", outcome["decision"], outcome["reason"])
        print("    This is a paired development study. The original public holdout stays separate.")
    if (HISTORY / "transfer-frozen.json").exists():
        print("\n8   ", end="")
        review_demo()
    print("\n    Frozen snapshots")
    for bench in ("bird", "perf"):
        state = read(HISTORY / bench / "state.json")
        if "final" not in state:
            print(f"    {bench}  selection pending")
            continue
        info = verify_frozen(HARNESSES / bench / state["final"])
        print(f"    {bench}  {info['source']}  {info['sha256']}")
    if (HISTORY / "transfer-frozen.json").exists():
        info = verify_frozen(HARNESSES / "bird" / "final2")
        print(f"    bird  {info['source']}  {info['sha256']}")
    print(
        "\nNo network, model key or benchmark download needed. Use ./rsi replay for all recorded results."
    )
