"""Offline invariants for budget handling, replay, policy selection, and trace quality."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import final, gateway, llm, runner, sandbox, snapshot
from core.agent import ImproverAgent
from core.demo import sqlite_demo
from core.improve import Loop
from core.paths import ROOT
from core.policy import training_evidence
from tests.fixture import tiny_bird

USAGE = dict(prompt_tokens=1, completion_tokens=1, cost=0.01, seconds=0.01, finish_reason="stop")


class RunnerGuards(unittest.TestCase):
    def test_summary_matches_archived_rounding_across_python_versions(self):
        # The recorded means lie exactly at a four-decimal rounding boundary.
        for values, expected in (
            ([0.932, 0.474, 0, 0.906, 0.201, 0.069, 0, 0], 0.3227),
            ([0, 0, 0, 0.912, 1, 0.11, 0, 0], 0.2528),
        ):
            rows = [{"id": i, "score": v, "status": "ok"} for i, v in enumerate(values)]
            with self.subTest(values=values):
                self.assertEqual(runner.summarize(rows)["score"], expected)
                self.assertEqual(runner.summarize(rows[::-1])["score"], expected)

    def test_missing_key_has_a_clear_error(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {}, clear=True),
            patch.multiple(llm, ENV=Path(tmp) / "missing", _cfg=None),
        ):
            with self.assertRaisesRegex(llm.ConfigurationError, "RSI_API_KEY"):
                llm.config()

    def test_charge_reservation_prevents_call(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.multiple(
                llm, LEDGER=Path(tmp) / "ledger", _cursor=0, _total=0, _cfg={"budget_usd": 0}
            ),
            patch.object(llm, "_request") as request,
        ):
            with self.assertRaises(llm.BudgetExceeded):
                llm.chat("executor", {"messages": []})
            request.assert_not_called()

    def test_external_zero_limit_prevents_call(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.multiple(
                llm, LEDGER=Path(tmp) / "ledger", _cursor=0, _total=0, _cfg={"budget_usd": 1}
            ),
            patch.dict(os.environ, {"RSI_SPEND_LIMIT": "0"}),
            patch.object(llm, "_request") as request,
        ):
            with self.assertRaises(llm.BudgetExceeded):
                llm.chat("executor", {"messages": []})
            request.assert_not_called()
            self.assertFalse((Path(tmp) / "ledger").exists())

    def test_reservation_released_after_error(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.multiple(
                llm, LEDGER=Path(tmp) / "ledger", _cursor=0, _total=0, _cfg={"budget_usd": 10}
            ),
            patch.object(llm, "_request", side_effect=llm.LLMError("unavailable")) as request,
            # This isolated mock must reach the simulated provider, even in a zero-spend replay.
            patch.dict(os.environ, {}, clear=True),
        ):
            with self.assertRaisesRegex(llm.LLMError, "unavailable"):
                llm.chat("executor", {"messages": []})
            request.assert_called_once()
            self.assertEqual(json.loads((Path(tmp) / ".reservations").read_text()), {})

    @unittest.skipUnless(sandbox.HAVE_SANDBOX, "needs sandbox-exec (macOS)")
    def test_run_does_not_turn_project_budget_into_zero_scores(self):
        with (
            tiny_bird() as (b, folder),
            patch.object(llm, "chat", side_effect=llm.BudgetExceeded("stop")),
        ):
            dest = folder / "blocked"
            with self.assertRaisesRegex(llm.BudgetExceeded, "stop"):
                runner.run_eval(
                    b, ROOT / "tests/harnesses/badmodel", b.tasks("train", 2), dest, 1, True
                )
            self.assertFalse((dest / "summary.json").exists())
            self.assertFalse((dest / "results.jsonl").exists())
            self.assertFalse(list((dest / "completed").glob("*.json")))

    def test_trajectory_handles_rewrites_and_excludes_private_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "traj"
            gw = gateway.Gateway()
            self.addCleanup(gw.server.server_close)
            self.addCleanup(gw.server.shutdown)
            token = gw.register("sanity", {"max_calls": 3, "max_output": 20, "max_tokens": 24}, path)
            response = {"role": "assistant", "content": "ok", "reasoning": "omitted"}
            with patch.object(llm, "chat", return_value=(response, USAGE)) as send:
                first = [{"role": "user", "content": "alpha"}]
                second = first + [response, {"role": "user", "content": "beta"}]
                third = [{"role": "user", "content": f"new {i}"} for i in range(4)]
                for msgs in (first, second, third):
                    code, body = gw.handle(
                        token, {"messages": msgs, "model": "other", "max_tokens": 500}
                    )
                    self.assertEqual(code, 200)
                self.assertEqual(send.call_args.args[0], "executor")
                self.assertNotIn("model", send.call_args.args[1])
                self.assertEqual(send.call_args.args[1]["max_tokens"], 20)
            traces = snapshot.load_jsonl(path)
            self.assertEqual([len(t["new_messages"]) for t in traces], [1, 1, 4])
            self.assertTrue(traces[-1]["reset"])
            self.assertNotIn("omitted", path.read_text())
            self.assertEqual(gw.finish(token)["calls"], 3)

    def test_frozen_code_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "harness.py"
            script.write_text("x=1")
            lock = {"source": "solver", "sha256": final.tree_hash(root)}
            runner.atomic_json(root / "FROZEN.json", lock)
            self.assertEqual(final.verify_frozen(root), lock)
            script.write_text("x=2")
            with self.assertRaisesRegex(ValueError, "changed"):
                final.verify_frozen(root)

    def test_fresh_replay_ignores_existing_measurements(self):
        with tiny_bird() as (b, folder):
            root = folder / "fresh"
            loop = Loop(b, output=root)
            with patch.object(runner, "run_eval", side_effect=RuntimeError("new inference")) as call:
                with self.assertRaisesRegex(RuntimeError, "new inference"):
                    loop.run("h1_baseline", "train")
                self.assertEqual(call.call_args.args[3], root / "bird-h1_baseline-train-r1")

    def test_source_note_never_becomes_feedback(self):
        with tiny_bird() as (b, folder):
            loop = Loop(b)
            loop.hist = folder
            (folder / "lessons.md").write_text("holdout metric")
            (folder / "experiments.jsonl").write_text(
                json.dumps(dict(candidate="g03", lesson="try fewer probes")) + "\n"
            )
            self.assertEqual(loop.lessons_text(), "g03: try fewer probes")

    def test_training_view_refuses_development_and_holdout(self):
        with tiny_bird() as (b, folder):
            for split in ("dev2", "test_seen", "test_unseen"):
                with self.assertRaisesRegex(ValueError, "training"):
                    training_evidence(b, "g02", split)

    def test_no_hidden_id_lookups(self):
        agent = ImproverAgent.__new__(ImproverAgent)
        agent.train_ids = {1, 2, 3}
        with self.assertRaises(ValueError):
            agent.t_view_task(4)
        with self.assertRaises(ValueError):
            agent.t_view_trajectory(5)

    def test_demo_runs_frozen_code_offline(self):
        with patch.object(llm, "chat", side_effect=AssertionError("unexpected model call")):
            sqlite_demo()

    def test_split_invariants(self):
        result = snapshot.verify_partitions()
        self.assertEqual(result["dev2_reused_train"], 50)
        self.assertEqual(sum(result["perf"].values()), 23)

    def test_grader_uses_result_sets_in_column_order(self):
        with tiny_bird() as (b, _):
            t = {"id": 0}
            self.assertEqual(b.grade(t, {"sql": "SELECT 'Waves' UNION ALL SELECT 'Waves'"})["score"], 1)
            self.assertEqual(b.grade(t, {"sql": "SELECT 'Waves', 3"})["score"], 0)

    def test_rejects_duplicate_pool(self):
        with self.assertRaises(ValueError):
            snapshot.pool([{1: {}}], [{1: {}}])
