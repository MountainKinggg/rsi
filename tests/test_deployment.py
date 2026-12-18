"""Exercise the deployed SQL reviewer and the handoff to the next iteration without a key."""

import sys
from unittest import TestCase
from unittest.mock import patch

from core import prefix
from core.improve import Loop
from core.paths import HARNESSES, ROOT, RUNS
from core.snapshot import read
from tests.fixture import tiny_bird
from tests.test_prefix import action, load_file, SQL, BAD


def followup_module():
    folder = HARNESSES / "bird/final2"
    with patch.dict(sys.modules, {"base": load_file("base", folder / "base.py")}):
        return load_file("reviewer", folder / "harness.py")


def answer(task, actions):
    iterator = iter(actions)
    seen = []

    class Client:
        def chat(self, messages, **options):
            seen.append((messages, options))
            return next(iterator)

    return followup_module().solve(task, Client()), seen


class DeployedReviewTests(TestCase):
    def test_profiled_review_uses_sql_evidence_and_filters_failures(self):
        with tiny_bird() as (bench, root):
            task = bench.task_input({"id": 0}, root)
            for draft, choice, expected in [
                (SQL, "alternative", "alternate"),
                (SQL, "original", "keep"),
                ("SELECT title FROM books WHERE id=2", "original", "equivalent"),
                ("SELECT title FROM nodata", "alternative", "keep"),
                ("DELETE FROM books", "repair", "invalid"),
            ]:
                suggestion = action(
                    "challenge_result",
                    finding="wrong_population",
                    contract="book title",
                    sql=draft,
                    evidence="initial count is too small",
                    probe="SELECT max(copies) FROM books",
                )
                decision = action(
                    "resolve_challenge", observation="largest is 3", choice=choice, correction=draft
                )
                result, calls = answer(task, [action("submit", sql=BAD), suggestion, decision])
                self.assertEqual(result["review"], expected)
                self.assertEqual(result["sql"], SQL if expected == "alternate" else BAD)
                self.assertEqual(result["original_sha256"], prefix.digest(BAD))
                self.assertTrue(result["submitted"])
                self.assertIn("distinct non-null=", calls[1][0][-1]["content"])
                self.assertNotIn(bench.rows[0]["SQL"], calls[1][0][-1]["content"])
                if len(calls) == 3:
                    self.assertIn("discriminating_check", calls[2][0][-1]["content"])
            self.assertEqual(bench.grade({"id": 0}, {"sql": SQL})["score"], 1)

    def test_keep_or_truncated_arguments_do_not_change_good_answer(self):
        with tiny_bird() as (bench, root):
            task = bench.task_input({"id": 0}, root)
            bad = action("challenge_result")
            bad["tool_calls"][0]["function"]["arguments"] = '{"finding":"wrong'
            for reply, expected in [
                (bad, "fallback"),
                (action("challenge_result", finding="sound"), "sound"),
            ]:
                result, calls = answer(task, [action("submit", sql=SQL), reply])
                self.assertEqual(result["review"], expected)
                self.assertEqual(result["sql"], SQL)
                self.assertEqual(len(calls), 2)

    def test_verified_paired_incumbent_available_to_next_live_round(self):
        # An ordinary editor uses the already measured paired parent. It must
        # not request a second development sample or lose the original metadata.
        class Bench:
            from core.bench_bird import Bird

            name = "bird"
            limits = Bird.limits
            baseline = "h1_baseline"
            splits = read(ROOT / "splits/bird_splits.json")

            def tasks(self, split):
                return [{"id": i} for i in self.splits[split]]

        loop = Loop(Bench())
        with patch("core.runner.run_eval", side_effect=AssertionError("Unexpected inference")):
            for i in (1, 2):
                saved = read(RUNS / f"bird-g17-dev2-r{i}/summary.json")
                self.assertEqual(loop.run("g17", "dev2", i)[0], saved)
            with patch.object(
                prefix.SharedFirstStage, "prefix_manifest", return_value={"shared_prefix": {}}
            ):
                with self.assertRaisesRegex(ValueError, "changed inputs"):
                    loop.run("g17", "dev2", 1)

    def test_offline_review_demo_preserves_loaded_modules(self):
        from core.demo import review_demo

        sentinel = object()
        with (
            patch.dict(sys.modules, {"base": sentinel}),
            patch("builtins.print"),
            patch("core.llm.chat", side_effect=AssertionError("Unexpected API request")),
        ):
            self.assertEqual(review_demo()["review"], "alternate")
            self.assertIs(sys.modules["base"], sentinel)
