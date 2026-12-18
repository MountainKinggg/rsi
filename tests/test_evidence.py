import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import evidence, runner, sandbox
from core.accounting import bucket
from core.bench_bird import diff_kind
from core.policy import check, SCHEMAS


def trial(scores, cost=1):
    return {n: {"id": n, "status": "ok", "score": s, "cost": cost} for n, s in enumerate(scores)}


class PairedEvidence(unittest.TestCase):
    def test_task_is_sampling_unit(self):
        a, b = trial([1, 0, 1, 0]), trial([1, 1, 1, 0])
        self.assertEqual(evidence.paired([a], [b]), evidence.paired([a] * 3, [b] * 3))
        self.assertAlmostEqual(evidence.paired([a], [b])["delta"], 0.25)

    def test_alternating_success_is_not_stable(self):
        m = evidence.paired([trial([0, 1]), trial([1, 0])], [trial([1, 0])] * 2)
        self.assertEqual((m["first_fixed"], m["first_broken"]), (1, 1))
        self.assertEqual((m["stable_fixed"], m["stable_broken"]), (0, 0))

    def test_regressions_veto_gain_including_efficiency(self):
        parent = trial([1] * 5 + [0] * 6)
        child = trial([0] * 5 + [1] * 6, cost=0.25)
        d = evidence.decision("bird", [parent] * 2, [child] * 2)
        self.assertEqual(d["decision"], "rejected")
        self.assertIn("stable regression", d["reason"])

    def test_partial_credit_counts_and_confirmations_required(self):
        parent = trial([0] * 8)
        child = trial([0.20] * 8)
        self.assertEqual(evidence.decision("perf", [parent], [child], True)["decision"], "confirm")
        with self.assertRaises(ValueError):
            evidence.decision("perf", [parent] * 2, [child] * 2)
        self.assertEqual(evidence.decision("perf", [parent] * 3, [child] * 3)["decision"], "accepted")

    def test_screen_never_promotes(self):
        result = evidence.decision("bird", [trial([1] * 8)], [trial([1] * 8, 0.5)], True)
        self.assertEqual(result["decision"], "confirm")
        rejected = evidence.decision("bird", [trial([1] * 8)], [trial([0] * 8, 0.5)], True)
        self.assertEqual(rejected["decision"], "rejected")

    def test_mismatched_keys(self):
        with self.assertRaises(ValueError):
            evidence.paired([trial([1, 0])], [trial([1])])

    def test_round_attribution(self):
        self.assertEqual(bucket(dict(tag="perf-final-test-r1:4", role="executor")), "Holdout, frozen")
        self.assertEqual(
            bucket(dict(tag="bird-h1_baseline-test_unseen-r3:4", role="executor")), "Holdout, baseline"
        )
        self.assertEqual(bucket(dict(tag="bird-g03-dev-r1:7", role="executor")), "Development, Qwen")
        self.assertEqual(bucket(dict(tag="lesson-perf-1", role="improver")), "Development, GLM")

    def test_empty_reference(self):
        self.assertEqual(diff_kind([(1,)], []), "wrong_row_count")

    def test_policy_validation(self):
        with self.assertRaises(ValueError):
            check({"system": "use train IDs"}, SCHEMAS["bird"])

    def test_no_silent_unrestricted_run(self):
        with patch.object(sandbox, "HAVE_SANDBOX", False):
            with self.assertRaises(RuntimeError):
                sandbox.wrap(["python"], 1234)

    def test_resume_matches_inputs(self):
        class Example:
            name = "dummy"
            limits = {}

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            harness = path / "h"
            harness.mkdir()
            script = harness / "harness.py"
            script.write_text("x = 1")
            tasks = [{"id": 1}, {"id": 2}]

            def fake(bench, hd, task, rd, gw):
                i = task["id"]
                if i == 2:
                    raise RuntimeError("interrupted")
                return {"id": i, "status": "ok", "score": 1}

            with patch.object(runner, "run_task", side_effect=fake):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    runner.run_eval(Example(), harness, tasks, path / "run", 1, True)
            self.assertTrue((path / "run" / "completed" / "1.json").exists())
            script.write_text("x = 2")
            with self.assertRaisesRegex(ValueError, "inputs changed"):
                runner.run_eval(Example(), harness, tasks, path / "run", 1, True)
            script.write_text("x = 1")
            with patch.object(
                runner, "run_task", return_value={"id": 2, "status": "ok", "score": 0}
            ) as model:
                out = runner.run_eval(Example(), harness, tasks, path / "run", 1, True)
                self.assertEqual(model.call_count, 1)
                self.assertEqual(out["score"], 0.5)
                with self.assertRaises(FileExistsError):
                    runner.run_eval(Example(), harness, tasks, path / "run", 1, True)


if __name__ == "__main__":
    unittest.main()
