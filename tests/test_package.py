"""Exercise privacy checks on synthetic paths and model action traces."""

import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts import package


class ExportTests(TestCase):
    def test_error_message_may_start_partway_through_a_local_path(self):
        home = Path("/local") / "temp-person"
        root = home / "work" / "trial"
        with patch.object(package, "ROOT", root), patch.object(Path, "home", return_value=home):
            code = str(root / "harnesses" / "perf" / "probe.py")
            for start in (0, 1, 4, 9, 11, len(str(home))):
                row = json.dumps({"error": code[start:] + '", line 42'})
                public = json.loads(package.sanitize(row))
                self.assertEqual(public["error"], '<project>/harnesses/perf/probe.py", line 42')
            self.assertEqual(package.sanitize(str(root.parent)), "<workspace>")
            self.assertEqual(package.sanitize("SELECT label FROM parent"), "SELECT label FROM parent")

    def test_trace_removes_prose_preserves_sql_and_costs(self):
        draft = json.dumps(
            dict(sql="SELECT 2", probe="SELECT 1", finding="wrong_math", evidence="hidden")
        )
        row = dict(
            new_messages=[dict(role="user", content="hidden")],
            response=dict(
                content="hidden",
                tool_calls=[dict(function=dict(name="challenge_result", arguments=draft))],
            ),
            usage=dict(cost=0.12, prompt_tokens=42, extra="hidden"),
        )
        exported = package.trace(json.dumps(row))
        self.assertNotIn("hidden", json.dumps(exported))
        self.assertEqual(exported["usage"], dict(cost=0.12, prompt_tokens=42))
        f = exported["response"]["tool_calls"][0]["function"]
        self.assertEqual(
            json.loads(f["arguments"]), dict(sql="SELECT 2", probe="SELECT 1", finding="wrong_math")
        )
        self.assertEqual(package.trace(json.dumps(exported)), exported)

    def test_malformed_review_preserves_only_a_digest(self):
        v = '{"observation":"private text'
        result = package.public_arguments("resolve_challenge", v)
        self.assertNotIn("private text", result)
        self.assertEqual(json.loads(result), dict(invalid_json_sha256=package.sha(v.encode())))
        self.assertEqual(package.public_arguments("resolve_challenge", result), result)
