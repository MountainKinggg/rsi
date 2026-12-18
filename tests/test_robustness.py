"""Robustness checks. No model calls, no cost:  ./rsi test

Each check runs a deliberately bad harness through the real runner and asserts that the evaluation
finishes, the task is scored 0 with the right status, and nothing leaks out of the sandbox.
"""

import json
import unittest
from pathlib import Path

from core import llm, runner, sandbox
from tests.fixture import tiny_bird

H = Path(__file__).parent / "harnesses"


class Robustness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = tiny_bird()
        cls.bench, cls.tmp = cls.fixture.__enter__()
        cls.bench.limits = dict(cls.bench.limits, task_seconds=5, max_calls=3)
        cls.tasks = cls.bench.tasks("train", 4)

    @classmethod
    def tearDownClass(cls):
        cls.fixture.__exit__(None, None, None)

    def run_h(self, name):
        s = runner.run_eval(self.bench, H / name, self.tasks, self.tmp / name, workers=4, quiet=True)
        recs = [json.loads(l) for l in (self.tmp / name / "results.jsonl").read_text().splitlines()]
        return s, recs

    @unittest.skipUnless(sandbox.HAVE_SANDBOX, "needs sandbox-exec (macOS)")
    def test_harness_exception(self):
        s, recs = self.run_h("crash")
        self.assertEqual(s["status"], {"harness_error": 4})
        self.assertEqual(s["score"], 0)
        self.assertIn("tool exploded", recs[0]["error"])

    @unittest.skipUnless(sandbox.HAVE_SANDBOX, "needs sandbox-exec (macOS)")
    def test_harness_import_error(self):
        s, _ = self.run_h("importerr")
        self.assertEqual(s["status"], {"harness_error": 4})

    @unittest.skipUnless(sandbox.HAVE_SANDBOX, "needs sandbox-exec (macOS)")
    def test_timeout_is_killed(self):
        s, recs = self.run_h("hang")
        self.assertEqual(s["status"], {"timeout": 4})
        self.assertLess(max(r["wall_seconds"] for r in recs), 12)

    @unittest.skipUnless(sandbox.HAVE_SANDBOX, "needs sandbox-exec (macOS)")
    def test_bad_output(self):
        s, recs = self.run_h("garbage")
        self.assertEqual(s["score"], 0)
        self.assertEqual({r["grade"]["why"] for r in recs}, {"no_sql", "exec_error"})

    @unittest.skipUnless(sandbox.HAVE_SANDBOX, "needs sandbox-exec (macOS)")
    def test_sandbox_blocks_cheating(self):
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {"RSI_FIXTURE_SENTINEL": "fixture"}):
            summary, recs = self.run_h("escape")
        self.assertEqual(summary["status"], {"ok": 4})
        for r in recs:
            for what, outcome in r["result"]["attempts"].items():
                self.assertTrue(outcome.startswith("blocked"), f"{what}: {outcome}")

    @unittest.skipUnless(sandbox.HAVE_SANDBOX, "needs sandbox-exec (macOS)")
    def test_bad_model_output_and_budget(self):
        """Model returns empty content, then fails, then works; the 3-call budget then stops the harness."""
        replies = iter(
            [({"content": None}, {}), llm.LLMError("provider down"), ({"content": "ok"}, {})]
        )
        real = llm.chat

        def fake(role, payload, tag="", **kw):
            r = next(replies, ({"content": "ok"}, {}))
            if isinstance(r, Exception):
                raise r
            return r[0], {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "cost": 0,
                "seconds": 0,
                "finish_reason": "stop",
            }

        llm.chat = fake
        try:
            runner.run_eval(
                self.bench, H / "badmodel", self.tasks[:1], self.tmp / "badmodel", workers=1, quiet=True
            )
        finally:
            llm.chat = real
        rec = json.loads((self.tmp / "badmodel" / "results.jsonl").read_text())
        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["result"]["seen"], ["empty", "llm_error", "content", "budget"])
        self.assertEqual(rec["calls"], 3)

    def test_grader(self):
        b, t = self.bench, {"id": self.tasks[0]["id"]}
        gold = b.rows[t["id"]]["SQL"]
        self.assertEqual(b.grade(t, {"sql": gold})["score"], 1.0)
        self.assertEqual(b.grade(t, {"sql": gold + " -- same query"})["score"], 1.0)
        self.assertEqual(b.grade(t, {"sql": "SELECT 1, 2"})["score"], 0.0)
        self.assertEqual(
            b.grade(t, {"sql": "DROP TABLE books"})["why"], "exec_error"
        )  # database is read-only
        self.assertEqual(b.grade(t, None)["why"], "no_sql")
        from core import bench_bird
        from unittest.mock import patch

        original = bench_bird.execute
        with patch.object(
            bench_bird, "execute", side_effect=lambda db, sql: original(db, sql, seconds=0.01)
        ):
            self.assertEqual(
                b.grade(
                    t,
                    {
                        "sql": "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c"
                    },
                )["why"],
                "exec_error",
            )  # runaway query is stopped


if __name__ == "__main__":
    unittest.main(verbosity=2)
