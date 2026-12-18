"""Answer selection sees only execution groups. Grades remain a reporting input."""

from unittest import TestCase
from unittest.mock import patch

from diagnostics import agreement as a


class AgreementTests(TestCase):
    def test_two_agree_stop_before_third(self):
        self.assertEqual(a.choose([0, 0], (0, 1, 2)), (0, 2))
        self.assertEqual(a.choose([0, 1, 1], (0, 1, 2)), (1, 3))
        self.assertEqual(a.choose([0, 1, 2], (2, 1, 0)), (2, 3))

    def test_errors_do_not_form_a_majority(self):
        self.assertEqual(a.choose([None, None, 2], (0, 1, 2)), (2, 3))
        self.assertEqual(a.choose([None, None, None], (1, 0, 2)), (1, 3))

    def test_classification_preserves_types_and_ignores_order_and_multiplicity(self):
        replies = [([(3,), (1,)], None), ([(1.0,), (1,), (3,)], None), ([("1",), (3,)], None)]
        with patch.object(a, "execute", side_effect=replies):
            self.assertEqual(a.classes("db", ("one", "two", "three")), [0, 0, 2])
        with patch.object(a, "execute", side_effect=[([], None), ([], None), (None, "timeout")]):
            self.assertEqual(a.classes("db", ("one", "two", "three")), [0, 0, None])

    def test_saved_membership_requires_consistent_sql_and_grades(self):
        k = dict(sql_sha256=["a", "a", "c"])
        r = [
            dict(score=1, grade={"why": "correct"}),
            dict(score=1, grade={"why": "correct"}),
            dict(score=0, grade={"why": "wrong_value"}),
        ]
        self.assertEqual(a.check_observation(k, dict(k, outputs=[0, 0, 2]), r), [0, 0, 2])
        for outputs in ([0, 1, 2], [0, 0, 1], [0, 0, 0], [0, 0, None], [0, 0], [-1, -1, 2]):
            with self.assertRaises(ValueError):
                a.check_observation(k, dict(k, outputs=outputs), r)

    def test_orders_do_not_inflate_sample_size(self):
        item = dict(
            id=9,
            scores=[1, 0, 1],
            distinct=2,
            choice_scores=[1] * 6,
            calls=[2, 3, 3, 3, 3, 2],
            costs=[2, 3, 3, 3, 3, 2],
            single_cost=1,
        )
        result = a.aggregate([item])
        self.assertEqual(result["paired"]["n"], 1)
        self.assertEqual(result["paired"]["candidate"], 1)
        self.assertAlmostEqual(result["paired"]["control"], 2 / 3)
        self.assertAlmostEqual(result["mean_draws"], 8 / 3)
        self.assertAlmostEqual(result["vote_usd"], 8 / 3)
