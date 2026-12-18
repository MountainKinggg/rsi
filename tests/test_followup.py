"""Offline checks for an optional second snapshot, shared charges and retrospective patch audits."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import improve, snapshot
from core.accounting import bucket
from core.final import freeze, verify_frozen


def scored(value, sql):
    return {"score": value, "result": {"sql": sql}}


class FollowupTests(unittest.TestCase):
    def test_freezing_reviewer_preserves_original_pointer(self):
        class Bench:
            name = "bird"
            baseline = "h1_baseline"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code = root / "harnesses"
            history = root / "history"
            (history / "bird").mkdir(parents=True)
            state = history / "bird/state.json"
            state.write_text(json.dumps({"best": "g16", "round": 16, "final": "final"}))
            for version in ["g16", "final"]:
                folder = code / "bird" / version
                folder.mkdir(parents=True)
                (folder / "harness.py").write_text(f"# {version}\n")
            with patch.object(improve, "HARNESSES", code), patch.object(improve, "HISTORY", history):
                info = freeze(Bench(), "final2", activate=False)
                self.assertEqual(verify_frozen(code / "bird/final2"), info)
                self.assertEqual(json.loads(state.read_text())["final"], "final")
                self.assertEqual((code / "bird/final/harness.py").read_text(), "# final\n")
                (code / "bird/g16/harness.py").write_text("# changed")
                with self.assertRaises(FileExistsError):
                    freeze(Bench(), "final2", activate=False)

    def test_review_fixes_count_attempts_and_bootstrap_counts_questions(self):
        a = {1: scored(0, "one"), 2: scored(1, "two")}
        b = {1: scored(1, "corrected"), 2: scored(1, "two")}
        c = {1: scored(0, "one"), 2: scored(0, "broken")}
        r = snapshot.review_summary([a, a, a], [b, b, c])
        self.assertEqual((r["corrected"], r["lost"], r["changed"]), (2, 1, 3))
        self.assertEqual(r["paired"]["n"], 2)
        self.assertAlmostEqual(r["paired"]["delta"], 1 / 6)

    def test_review_ledger_charges_are_separate(self):
        self.assertEqual(
            bucket({"role": "executor", "tag": "bird-final2-test_unseen-r1:1"}), "Follow-up, SQL"
        )
        self.assertEqual(
            bucket({"role": "executor", "tag": "bird-final-test_unseen-r1:1"}), "Holdout, frozen"
        )
        self.assertEqual(bucket({"role": "executor", "tag": "bird-g16-dev2-r1:1"}), "Development, Qwen")

    def test_extra_audit_requires_complete_content_matched_coverage(self):
        perf = {"name": "final", "snapshot": {"sha256": "original"}}

        def results(name):
            good = name.startswith("perf-final-")
            return {4: {"score": int(good), "grade": {"diff": "edit"}}}

        rows = [
            dict(
                run="perf-final-test-r" + str(n),
                id=4,
                patch_sha256=hashlib.sha256(b"edit").hexdigest(),
                measured_run="perf-final-test-r1",
                module_tests=[],
                observation="match",
                neighbor_status="no additional module",
            )
            for n in (1, 2, 3)
        ]
        detail = dict(rows=rows, frozen_sha256="original", scoring_patches=3, distinct_patches=1)
        with patch.object(snapshot, "records", side_effect=results):
            snapshot.verify_code_checks(detail, perf)
            for bad in (
                {"rows": rows[:-1]},
                {"rows": [*rows[:2], {**rows[2], "patch_sha256": "other"}]},
                {"rows": [*rows[:2], {**rows[2], "observation": "different"}]},
                {"frozen_sha256": "unknown"},
            ):
                with self.assertRaises(ValueError):
                    snapshot.verify_code_checks({**detail, **bad}, perf)
