"""The independent smoke test must use the exact fixed sample and live actions."""

import json
import unittest

from core.accounting import bucket
from core.prefix import digest
from diagnostics.live_check import match_answer, selection


def message(tool, args):
    return {
        "response": {"tool_calls": [{"function": {"name": tool, "arguments": json.dumps(args)}}]},
        "usage": {"cost": 0.0001, "prompt_tokens": 4, "completion_tokens": 1},
    }


def row(original, sql):
    return {
        "calls": 2,
        "cost": 0.0002,
        "prompt_tokens": 8,
        "completion_tokens": 2,
        "status": "ok",
        "result": {"original_sha256": digest(original), "sql": sql},
    }


class LiveCheckTests(unittest.TestCase):
    def test_selection_independent_of_order(self):
        ids = list(range(30))
        mapping = {str(i): str(i % 3) for i in ids}
        sample = selection(ids, mapping)
        self.assertEqual(selection(ids[::-1], mapping), sample)
        for db, group in sample.items():
            self.assertEqual(3, len(set(group)))
            self.assertTrue(all(mapping[str(i)] == db for i in group))

    def test_replay_or_changed_sql_fails_verification(self):
        log = [
            message("submit", {"sql": " SELECT 1; "}),
            message("challenge_result", {"sql": "SELECT 2"}),
        ]
        r = row("SELECT 1", "SELECT 2")
        self.assertEqual(match_answer(r, log), "SELECT 1")
        for changed in [
            row("SELECT 1", "SELECT 3"),
            row("SELECT 3", "SELECT 2"),
            {**r, "cached_from": "prefix"},
            {**r, "prompt_tokens": 0},
        ]:
            with self.assertRaises(ValueError):
                match_answer(changed, log)
        with self.assertRaises(ValueError):
            match_answer(r, [log[0], {**log[1], "cached_from": "prefix"}])
        with self.assertRaises(ValueError):
            match_answer(r, log[::-1])

    def test_failed_review_retains_exploratory_action(self):
        log = [message("run_sql", {"query": "SELECT x FROM t"}), message("challenge_result", {})]
        r = row("SELECT x FROM t", "SELECT x FROM t")
        self.assertEqual(match_answer(r, log), "SELECT x FROM t")
        self.assertEqual(
            bucket({"role": "executor", "tag": "bird-final2-livecheck-r1:1"}), "Live check, SQL"
        )
        self.assertEqual(
            bucket({"role": "executor", "tag": "bird-final2-test_unseen-r1:1"}), "Follow-up, SQL"
        )
