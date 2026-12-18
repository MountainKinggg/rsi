"""Check shared-stage lineage, failure handling and fresh inference on a tiny SQLite fixture."""

import importlib.util
import json
import sys
import unittest
from unittest.mock import patch

from core import evidence, prefix, runner, sandbox
from core.paths import HARNESSES
from tests.fixture import tiny_bird


def action(name, **args):
    return {
        "role": "assistant",
        "content": "private prose",
        "tool_calls": [
            {"id": "aid", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        ],
    }


SQL = "SELECT title FROM books ORDER BY copies DESC LIMIT 1"
BAD = "SELECT title FROM books WHERE copies=1"
USAGE = {
    "cost": 0.0046065,
    "prompt_tokens": 104,
    "completion_tokens": 19,
    "seconds": 0.2,
    "finish_reason": "tool_calls",
}


def load_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


class TestPrefix(unittest.TestCase):
    def test_split_and_repeat_boundaries(self):
        self.assertEqual(prefix.original_name("bird-g14-gate"), "bird-g02-train2-r1")
        self.assertEqual(prefix.original_name("bird-g15-dev2-r2"), "bird-g02-dev2-r2")
        self.assertEqual(
            prefix.original_name("bird-final2-test_seen-r3", True), "bird-final-test_seen-r3"
        )
        for name, allow in (
            ("bird-g14-test_seen-r1", True),
            ("bird-final2-test_unseen-r1", False),
            ("bird-g14-dev2-r3", True),
            ("bird-g15-dev-r1", False),
            ("bird-final-test_seen-r2", True),
        ):
            with self.assertRaises(ValueError):
                prefix.original_name(name, allow)

    def test_balanced_assignment_is_prospective_and_swaps_each_draw(self):
        for name in (
            "bird-g16-dev2-r1",
            "bird-g17-gate",
            "bird-g17-train2-r1",
            "bird-final2-test_seen-r1",
        ):
            self.assertEqual(prefix.alternate_sources(name), {})
        first = prefix.alternate_sources("bird-g17-dev2-r1")
        other = prefix.alternate_sources("bird-g17-dev2-r2")
        self.assertEqual(len(first), 125)
        self.assertEqual(first, prefix.alternate_sources("bird-g18-dev2-r1"))
        self.assertEqual(sum(x.endswith("-r1") for x in first.values()), 63)
        self.assertTrue(
            all({first[i], other[i]} == {"bird-g02-dev2-r1", "bird-g02-dev2-r2"} for i in first)
        )

    def test_new_answer_requires_an_actual_action(self):
        t = {"response": action("reconcile", correction=SQL + ";")}
        self.assertTrue(prefix.proposal_present(SQL, [t]))
        self.assertFalse(prefix.proposal_present(BAD, [t]))

    def test_only_tool_actions_and_usage_are_shared(self):
        item = {
            "response": action("submit", sql=SQL),
            "new_messages": [{"content": "private prompt"}],
            "usage": USAGE,
        }
        item["response"]["reasoning"] = "private thoughts"
        safe = prefix.public_turn(item, 1, "source")
        self.assertNotIn("private", json.dumps(safe))
        self.assertEqual(prefix.same_actions(item), prefix.same_actions(safe))
        self.assertEqual(safe["usage"], USAGE)

    def test_detect_changed_answer_cost_and_trace_after_export(self):
        original = "bird-g02-train2-r1"
        name = "bird-g14-gate"
        turn = {"response": action("submit", sql=BAD), "usage": USAGE}
        shared = prefix.public_turn(turn, 1, original)
        row = dict(
            id=0,
            calls=1,
            status="ok",
            cost=0.004606,
            errors=0,
            prompt_tokens=104,
            completion_tokens=19,
            result={"sql": BAD},
            wall_seconds=1.5,
        )
        trial = {
            **row,
            "cached_calls": 1,
            "cached_from": original,
            "cached_usd": 0.004607,
            "actual_elapsed": 0.1,
            "replay_elapsed": 0.1,
            "result": {"sql": BAD, "original_sha256": prefix.digest(BAD), "review": "short"},
        }
        with (
            tiny_bird() as (_, root),
            patch.object(prefix, "RUNS", root),
            patch.object(evidence, "RUNS", root),
        ):
            (root / original / "traj").mkdir(parents=True)
            (root / name / "traj").mkdir(parents=True)
            (root / original / "results.jsonl").write_text(json.dumps(row) + "\n")
            (root / original / "traj/0.jsonl").write_text(json.dumps(turn) + "\n")
            path = root / name / "traj/0.jsonl"
            path.write_text(json.dumps(shared) + "\n")
            prefix.verify_rows(name, {0: trial})
            for bad in [
                dict(cached_usd=0.004612),
                dict(cached_from="bird-g02-dev2-r1"),
                dict(prompt_tokens=106),
                dict(result={"original_sha256": "wrong"}),
                dict(calls=3),
            ]:
                with self.assertRaises(ValueError):
                    prefix.verify_rows(name, {0: {**trial, **bad}})
            shared["response"] = action("submit", sql=SQL)
            path.write_text(json.dumps(shared) + "\n")
            with self.assertRaisesRegex(ValueError, "actions"):
                prefix.verify_rows(name, {0: trial})

    def test_review_redaction_keeps_only_executable_evidence(self):
        from scripts.package import public_arguments

        full = json.dumps(dict(correction=SQL, verdict="violates_request", discrepancy="private"))
        trimmed = public_arguments("reconcile", full)
        self.assertNotIn("private", trimmed)
        self.assertEqual(json.loads(trimmed)["correction"], SQL)
        invalid = public_arguments("reconcile", full[:-2])
        self.assertNotIn("private", invalid)
        self.assertEqual(len(json.loads(invalid)["invalid_json_sha256"]), 64)
        self.assertEqual(public_arguments("reconcile", invalid), invalid)

    def test_review_fails_closed_and_valid_repair_executes(self):
        folder = HARNESSES / "bird/g14"
        with patch.dict(sys.modules, {"base": load_file("base", folder / "base.py")}):
            mod = load_file("reviewer", folder / "harness.py")
        with tiny_bird() as (bird, root):
            task = bird.task_input({"id": 0}, root)
            for proposed, expected in [
                (SQL, "revised"),
                ("DELETE FROM books", "invalid"),
                ("SELECT title FROM books WHERE 0", "invalid"),
                ("SELECT title FROM books WHERE id=2", "equivalent"),
                ("broken", "fallback"),
            ]:
                replies = iter(
                    [
                        action("submit", sql=BAD),
                        action("audit_query", issue="filter", probes=["SELECT 1"]),
                        {}
                        if proposed == "broken"
                        else action(
                            "resolve_query", decision="correct", evidence="most copies", sql=proposed
                        ),
                    ]
                )

                class Client:
                    def chat(self, *a, **kw):
                        return next(replies)

                result = mod.solve(task, Client())
                self.assertEqual(result["review"], expected)
                self.assertEqual(result["sql"], SQL if expected == "revised" else BAD)
                self.assertEqual(result["original_sha256"], prefix.digest(BAD))

    @unittest.skipUnless(sandbox.HAVE_SANDBOX, "uses sandbox-exec on macOS")
    def test_fresh_calls_both_stages_and_paired_only_calls_review(self):
        folder = HARNESSES / "bird/g14"
        calls = []

        def api(role, payload, **opts):
            self.assertEqual(role, "executor")
            tool = payload["tools"][0]["function"]["name"]
            calls.append(tool)
            resp = {
                "run_sql": action("submit", sql=BAD),
                "audit_query": action(
                    "audit_query", issue="filter", probes=["SELECT count(*) FROM books"]
                ),
                "resolve_query": action(
                    "resolve_query", decision="correct", evidence="most copies", sql=SQL
                ),
            }[tool]
            return resp, USAGE

        with (
            tiny_bird() as (bird, root),
            patch.object(prefix, "RUNS", root),
            patch.object(evidence, "RUNS", root),
            patch("core.llm.chat", side_effect=api),
        ):
            tasks = bird.tasks([0])
            orig = runner.run_eval(
                bird, prefix.PARENT, tasks, root / "bird-g02-train2-r1", 1, quiet=True
            )
            self.assertEqual(orig["score"], 0)
            calls.clear()
            live = runner.run_eval(bird, folder, tasks, root / "fresh", 1, quiet=True)
            self.assertEqual(calls, ["run_sql", "audit_query", "resolve_query"])
            calls.clear()
            test = prefix.SharedFirstStage()
            name = "bird-g14-gate"
            paired = runner.run_eval(test, folder, tasks, root / name, 1, quiet=True)
            self.assertEqual(calls, ["audit_query", "resolve_query"])
            self.assertEqual(live["score"], 1)
            for field in (
                "score",
                "calls_per_task",
                "cost_usd",
                "completion_tokens_per_task",
                "prompt_tokens_per_task",
            ):
                self.assertEqual(live[field], paired[field])
            prefix.verify_rows(name, evidence.records(name))
