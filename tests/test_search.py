"""Rehearse consecutive improvement rounds with scripted messages and real SQLite execution."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import accounting, evidence, improve, llm, revise, sandbox, search
from core.improve import Loop
from tests.fixture import tiny_bird


def make_arm(score):
    return {i: {"id": i, "score": score, "status": "ok", "cost": 1.0} for i in range(4)}


class RepeatedSearch(unittest.TestCase):
    def test_confirmation_resumes_the_original_screen(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            class Benchmark:
                name = "perf"
                baseline = "incumbent"
                dev_split = "dev"

            def deploy(name):
                directory = root / name
                directory.mkdir()
                (directory / "harness.py").write_text(name)

            deploy("incumbent")
            deploy("g01")
            stage = 0

            def measure(name, split, k=1):
                if k == 3 and stage == 0:
                    raise llm.BudgetExceeded("interrupted confirmation")
                # The third parent pass makes the first candidate repeat look poor.
                # A resumed run must still collect candidate repeats 2 and 3.
                scores = [0.1, 0.8, 0.9] if name == "incumbent" else [0.2, 0.95, 0.95]
                return {}, make_arm(scores[k - 1])

            with patch.object(improve, "HARNESSES", root), patch.object(improve, "HISTORY", root):
                loop = Loop(Benchmark(), output=root)
                loop.hdir = lambda n: root / n
                loop.run = measure
                loop.n_runs = lambda n: 1 if stage == 0 else 3
                with self.assertRaises(llm.BudgetExceeded):
                    loop.decide("incumbent", "g01", {})
                stage = 1
                evidence_row = {}
                verdict, _ = loop.decide("incumbent", "g01", evidence_row)
                self.assertEqual(verdict, "accepted")
                self.assertEqual(evidence_row["screen_parent_repeats"], 1)
                self.assertEqual(evidence_row["measured"]["candidate_dev"], [0.2, 0.95, 0.95])
                (root / "g01/harness.py").write_text("drift")
                with self.assertRaisesRegex(ValueError, "saved first screen"):
                    loop.decide("incumbent", "g01", {})

    @unittest.skipUnless(sandbox.HAVE_SANDBOX, "needs sandbox-exec (macOS)")
    def test_two_rounds_keep_the_stronger_solver(self):
        with tiny_bird() as (bench, root):
            runs = root / "runs"
            harnesses = root / "harnesses"
            history = root / "history"
            initial = harnesses / "bird" / bench.baseline
            initial.mkdir(parents=True)
            (initial / "harness.py").write_text(
                "def solve(task,llm):\n"
                '    reply=llm.chat([{"role":"system","content":"draft"},'
                '{"role":"user","content":task["question"]}])\n'
                '    return {"sql": reply["content"]}\n'
            )
            for i in bench.splits[bench.dev_split]:
                bench.rows[i]["question"] = "Which title has the highest number of copies?"
            seen = []

            def provider(role, payload, tag="", **options):
                usage = dict(
                    cost=0.02,
                    seconds=0.01,
                    prompt_tokens=10,
                    completion_tokens=10,
                    finish_reason="stop",
                )
                if role == "improver":
                    message = payload["messages"][-1]["content"]
                    self.assertNotIn("highest number of copies", message)
                    seen.append(json.loads(message))
                    prior, new = ("draft", "verify") if len(seen) == 1 else ("verify", "shorten")
                    proposal = {
                        "diagnosis": "The current instruction loses information.",
                        "prediction": "Check the requested column.",
                        "change": "Update the instruction.",
                        "edits": [{"old": prior, "new": new}],
                    }
                    return {
                        "tool_calls": [
                            {"function": {"name": "edit_candidate", "arguments": json.dumps(proposal)}}
                        ]
                    }, usage
                system, question = [m["content"] for m in payload["messages"]]
                # Script an edit that fails to transfer to a different phrasing.
                good = system == "verify" or (system == "shorten" and "most copies" in question)
                sql = (
                    "SELECT title FROM books ORDER BY copies DESC LIMIT 1"
                    if good
                    else "SELECT count(*) FROM books"
                )
                return {"role": "assistant", "content": sql}, usage

            original = improve.Loop

            def get_loop(b, workers):
                return original(b, workers, output=runs)

            with (
                patch.multiple(improve, HISTORY=history, HARNESSES=harnesses),
                patch.multiple(revise, HISTORY=history, HARNESSES=harnesses),
                patch.multiple(search, Loop=get_loop, RUNS=runs),
                patch.object(evidence, "RUNS", runs),
                patch.object(accounting, "LEDGER", root / "ledger.jsonl"),
                patch.object(llm, "config", return_value={"budget_usd": 100}),
                patch.object(llm, "spent_usd", return_value=0),
                patch.object(llm, "chat", side_effect=provider),
            ):
                state = search.run(bench, 2, 2, "edit")
                self.assertEqual(state, {"round": 2, "best": "g01"})
                loop = get_loop(bench, 2)
                experiments = loop.experiments()
                self.assertEqual([e["decision"] for e in experiments], ["accepted", "rejected"])
                self.assertEqual(len(seen), 2)
                self.assertEqual(seen[1]["experiments"][0]["candidate"], "g01")
                self.assertIn("accepted", seen[1]["experiments"][0]["lesson"])
                self.assertTrue((runs / "bird-g01-dev2-r2/summary.json").exists())
                self.assertFalse((runs / "bird-g02-dev2-r2/summary.json").exists())
                with self.assertRaisesRegex(ValueError, "Decision already"):
                    search.screen(loop, "g02")


if __name__ == "__main__":
    unittest.main()
