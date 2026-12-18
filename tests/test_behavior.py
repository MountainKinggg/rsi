"""Independent checks must be content matched and must leave the original score alone."""

import sqlite3
import unittest
from unittest.mock import patch

from core import snapshot
from diagnostics.behavior_checks import differences
from diagnostics.sql_fidelity import dependency, summarize


class SensitivityTests(unittest.TestCase):
    def test_constant_and_duplicate_rows(self):
        con = sqlite3.connect(":memory:", cached_statements=0)
        try:
            con.execute("CREATE TABLE pts(n INTEGER)")
            con.executemany("INSERT INTO pts VALUES (?)", [(7,), (7,)])
            answer = [(7,)]
            self.assertEqual(
                dependency(con, "SELECT 7", answer), {"table_read": False, "same_multiplicity": True}
            )
            self.assertEqual(
                dependency(con, "SELECT n FROM pts", answer),
                {"table_read": True, "same_multiplicity": False},
            )
            self.assertTrue(dependency(con, "SELECT COUNT(*) FROM pts", [(2,)])["table_read"])
            self.assertTrue(dependency(con, "SELECT DISTINCT n FROM pts", answer)["same_multiplicity"])
            with self.assertRaises(ValueError):
                dependency(con, "SELECT 8", answer)
        finally:
            con.close()

    def test_sensitivity_rejects_incomplete_or_invalid_checks(self):
        index = dict(run="bird-final-test_seen-r1", id=1, sql_sha256="test")
        item = dict(**index, table_read=True, same_multiplicity=False)
        with (
            patch("diagnostics.sql_fidelity.inputs", return_value=[(index, "")]),
            patch("diagnostics.sql_fidelity.versions", return_value={"final": "test"}),
        ):

            def count(rows):
                return summarize({"versions": {"final": "test"}, "rows": rows})

            self.assertEqual(count([item])["test_seen"]["final"]["both"], 0)
            for invalid in (
                [],
                [item, item],
                [{**item, "sql_sha256": "other"}],
                [{**item, "table_read": 1}],
            ):
                with self.assertRaises(ValueError):
                    count(invalid)

    def test_unstable_original_is_unavailable_and_changed_type_is_detected(self):
        ref = [dict(label="x", kind="int", sha256="a", sample="0")]
        altered = [{**ref[0], "kind": "bool"}]
        self.assertEqual(differences(ref, ref, altered)["differences"], 1)
        with self.assertRaises(ValueError):
            differences(ref, altered, ref)

    def test_sensitivity_keeps_every_attempt_in_denominator(self):
        def entries(name):
            return {1: {"score": 1 if name.startswith("perf-final-") else 0}, 2: {"score": 0}}

        evidence = {"rows": [{"run": "perf-final-test-r1", "id": 1, "differences": 2}]}
        with patch.object(snapshot, "records", side_effect=entries):
            results = snapshot.sensitivity_after_checks(evidence, {"name": "final"})
            self.assertAlmostEqual(results["baseline"]["mean"], 0)
            self.assertAlmostEqual(results["frozen"]["mean"], 1 / 3)

    def test_symbolic_checks_require_every_unstable_patch_and_reference(self):
        from diagnostics.symbolic_checks import SEEDS

        labels = [str(seed) for seed in SEEDS]
        entry = dict(run="perf-final-test-r1", id=15, patch_sha256="same")
        checks = [
            dict(input=name, same_value=True, pristine_check=True, edited_check=True) for name in labels
        ]
        base = dict(frozen_sha256="original", rows=[dict(**entry, observation="unstable original")])

        def verify(rows, **kwargs):
            payload = dict(seeds=list(SEEDS), frozen_sha256="original", rows=rows)
            return snapshot.verify_symbolic_checks({**payload, **kwargs}, base)

        row = dict(**entry, checks=checks)
        self.assertEqual(verify([row]), [])
        mismatch = dict(checks[0], same_value=False, edited_check=False, before="abc", after="def")
        self.assertEqual(verify([dict(row, checks=[mismatch, *checks[1:]])])[0]["inputs"], [labels[0]])
        for bad in (
            [],
            [row, row],
            [dict(row, patch_sha256="bad")],
            [dict(row, checks=checks[1:])],
            [dict(row, checks=[dict(checks[0], pristine_check=False), *checks[1:]])],
            [dict(row, checks=[dict(mismatch, after="abc"), *checks[1:]])],
        ):
            with self.assertRaises(ValueError):
                verify(bad)
        with self.assertRaises(ValueError):
            verify([row], frozen_sha256="other")

    def test_flagging_a_patch_twice_counts_it_once(self):
        def entries(name):
            return {1: {"score": int(name.startswith("perf-final-"))}}

        first = dict(run="perf-final-test-r1", id=1, differences=4)
        with patch.object(snapshot, "records", side_effect=entries):
            result = snapshot.sensitivity_after_checks(
                {"rows": [first]}, {"name": "final"}, [first, dict(first, run="perf-final-test-r2")]
            )
        self.assertEqual(result["flagged"], 2)
        self.assertEqual(result["frozen"]["positive"], 1)
        self.assertAlmostEqual(result["paired"]["delta"], 1 / 3)

    def test_design_cost_uses_only_the_original_attempts(self):
        observation = dict(
            tag="design-bird-g18", attempts=2, completion_tokens=[120, 130], cost_usd=0.007
        )
        charge = dict(tag=observation["tag"], role="improver", cost=0.003, completion_tokens=120)
        next_charge = dict(charge, cost=0.004, completion_tokens=130)
        self.assertAlmostEqual(
            snapshot.design_charges(observation, [charge, next_charge, charge])["cost"], 0.007
        )
        for bad in (
            [charge],
            [charge, charge],
            [charge, dict(next_charge, role="executor")],
            [charge, dict(next_charge, cost=0.04)],
        ):
            with self.assertRaises(ValueError):
                snapshot.design_charges(observation, bad)
