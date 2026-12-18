"""Check the archive, intervention and edit safeguards with fixed, offline inputs."""

import importlib.util
import json
import unittest

from core import trace_audit
from core.paths import ROOT
from diagnostics.last_turn import check_plan
from scripts.package import trace, improver, ledger


def editor():
    spec = importlib.util.spec_from_file_location(
        "sample_editor", ROOT / "improver/recipes/perf/edits.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def message(action, sql):
    f = {"name": action, "arguments": json.dumps({"query" if action == "run_sql" else "sql": sql})}
    return {
        "response": {
            "role": "assistant",
            "content": "discard",
            "tool_calls": [{"id": "x", "function": f}],
        },
        "usage": {"prompt_tokens": 14, "completion_tokens": 9, "cost": 0.001},
        "new_messages": [{"role": "user", "content": "discard"}],
    }


def saved(sql):
    return {
        "calls": 2,
        "prompt_tokens": 28,
        "completion_tokens": 18,
        "cost": 0.002,
        "grade": {"sql": sql},
    }


class TestTraceAudit(unittest.TestCase):
    def test_sql_matching_uses_retained_attempt_only(self):
        log = [
            message("submit", "SELECT 1"),
            message("run_sql", "SELECT 1;"),
            message("run_sql", "SELECT 2"),
        ]
        path = trace_audit.chosen_action(log, saved(" SELECT 1 "), 2)
        self.assertEqual(path["path"], "probe_only")
        self.assertEqual(path["extra_calls"], 1)
        self.assertAlmostEqual(path["extra_usd"], 0.001)
        log[2] = message("submit", "SELECT 1")
        self.assertEqual(trace_audit.chosen_action(log, saved("SELECT 1"), 2)["path"], "last_submit")
        self.assertEqual(trace_audit.chosen_action(log, saved("SELECT 1"), 3)["path"], "earlier_submit")

    def test_trace_disagreement_fails(self):
        item = message("submit", "SELECT 1")
        with self.assertRaisesRegex(ValueError, "Missing"):
            trace_audit.chosen_action([item], saved("SELECT 1"), 2)
        row = saved("SELECT 1")
        row["cost"] = 0
        with self.assertRaisesRegex(ValueError, "cost"):
            trace_audit.chosen_action([item, item], row, 2)

    def test_trace_redaction_retains_only_public_actions(self):
        item = message("run_sql", "SELECT 1")
        item["response"]["reasoning_content"] = "discard"
        item["response"]["reasoning_details"] = [{"value": "discard"}]
        item["usage"]["other"] = "discard"
        item["new_messages"][0]["content"] += (
            "\n\nColumn meanings (what each column contains):\ndiscard\n\nQuestion: name"
        )
        item["response"]["tool_calls"][0]["provider_specific"] = "discard"
        safe = trace(json.dumps(item))
        self.assertNotIn("discard", json.dumps(safe))
        self.assertEqual(len(safe["column_docs_sha256"]), 64)
        self.assertEqual(safe, trace(json.dumps(safe)))
        self.assertEqual(
            safe["response"]["tool_calls"][0]["function"], item["response"]["tool_calls"][0]["function"]
        )
        action = improver(
            json.dumps({"assistant": "discard", "calls": [["test", "discard"], ["finish", "{}"]]})
        )
        self.assertEqual(action, {"calls": [["test", ""], ["finish", "{}"]]})
        raw = dict(
            ts=0,
            role="executor",
            tag="test",
            model=None,
            provider=None,
            prompt_tokens=0,
            completion_tokens=0,
            cost=0,
            seconds=1,
            status="retry: discard",
        )
        self.assertEqual(ledger(json.dumps(raw))["status"], "retry")

    def test_predeclared_training_sample(self):
        plan = check_plan()
        self.assertEqual(len(plan["ids"]), 28)
        self.assertEqual(plan["repeats"], 3)
        self.assertNotEqual(plan["variant_sha256"]["free"], plan["variant_sha256"]["submit"])


class TestEditSafeguards(unittest.TestCase):
    def test_converted_arguments_reach_the_callback(self):
        api = editor()
        before = "def apply(fn, xs):\n    return fn(*[str(x) for x in xs])"
        raw = "def apply(fn, xs):\n    return fn(*xs)"
        correct = "def apply(fn, xs):\n    args = [str(x) for x in xs]\n    return fn(*args)"
        self.assertTrue(api.lost_conversion(before, raw))
        self.assertFalse(api.lost_conversion(before, correct))
        with self.assertRaisesRegex(ValueError, "callbacks"):
            api.check(before, raw)
        self.assertIn("args", api.check(before, correct))

    def test_handler_cannot_depend_on_assignment_inside_the_try(self):
        api = editor()
        old = "def f(x):\n    return x"
        faulty = "def f(x):\n    try:\n        y=int(x)\n        return x+y\n    except TypeError:\n        return y"
        valid = "def f(x):\n    y=int(x)\n    try:\n        return x+y\n    except TypeError:\n        return y"
        self.assertTrue(api.unsafe_retry(old, faulty))
        self.assertFalse(api.unsafe_retry(old, valid))

    def test_edit_ranges_and_subset_schema(self):
        api = editor()
        tool = {"function": {"parameters": {"properties": {"path": {}, "first": {}, "last": {}}}}}
        allowed = api.restrict(tool, {"code.py": {1, 2, 7, 8, 9}})
        self.assertEqual(api.ranges([9, 8, 2, 1, 7]), "1-2, 7-9")
        keys = allowed["function"]["parameters"]["properties"]
        self.assertEqual(keys["path"]["enum"], ["code.py"])
        self.assertEqual(keys["last"]["maximum"], 9)
        self.assertFalse(tool["function"]["parameters"]["properties"]["path"])

    def test_function_header_and_docstring_are_preserved(self):
        before = 'def f(x):\n    """Public function."""\n    return x+0'
        self.assertEqual(editor().align(before, 1, 3, "def f(x):\n    return x"), (3, 3, "return x"))
        with self.assertRaisesRegex(ValueError, "signature"):
            editor().align(before, 1, 3, "def f(y):\n    return y")
