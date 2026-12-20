import unittest
from unittest.mock import patch

import numpy as np
from train_models import evaluate_boat_promotion


class PromotionTest(unittest.TestCase):
    def test_pre_and_live_go_through_distinct_sample_gates(self):
        models = [
            {"as_of": "2026-12-19", "features": [], "data_used_until": "2026-12-14"}
        ] * 2
        when = np.array(["2026-12-18", "2026-12-19"])
        features = np.zeros((2, 6, 3, 1))
        base = dict(
            win_loss=np.zeros(2),
            tri_loss=np.zeros(2),
            marginal={k: {"log_loss": 0.5, "ece": 0} for k in ("win", "top2", "top3")},
            rank={"log_loss": 3, "top15_mass": 0.6, "top15_hit": 0.6},
        )

        def score(model, x, place, courses, mode):
            self.assertEqual(len(x), 2 if mode == "pre" else 1)
            return {**base, "win_loss": np.zeros(len(x)), "tri_loss": np.zeros(len(x))}

        with patch("train_models.score_boat_model", side_effect=score):
            ok, _, details = evaluate_boat_promotion(
                *models,
                features,
                np.zeros((2, 6)),
                when,
                np.zeros((2, 6)),
                "2026-12-20",
                min_races=2,
                live_rows=[features[0], None],
            )
            self.assertTrue(ok)
            self.assertEqual(details["live_status"], "monitoring")
            self.assertEqual(details["n_live"], 1)

    def test_rejects_small_point_estimate_degradation_even_when_ci_straddles_zero(self):
        models = [
            {"as_of": "2026-12-19", "features": [], "data_used_until": "2026-12-14"}
        ] * 2
        when = np.array(["2026-12-18", "2026-12-19"])
        x = np.zeros((2, 6, 3, 1))
        marginal = {k: {"log_loss": .5, "ece": 0} for k in ("win", "top2", "top3")}
        results = [
            {"win_loss": np.zeros(2), "tri_loss": np.array([3., 3.]) + offset,
             "marginal": marginal, "rank": {"log_loss": ll, "top15_mass": .6, "top15_hit": .6}}
            for ll, offset in ((3., 0.), (3.002, np.array([-.008, .012])))
        ]
        with patch("train_models.score_boat_model", side_effect=results):
            ok, reason, details = evaluate_boat_promotion(
                *models, x, np.zeros((2, 6)), when, np.zeros((2, 6)), "2026-12-20", min_races=2,
            )
        self.assertFalse(ok)
        self.assertIn("pre.3t_ll", reason)
        self.assertLess(details["modes"]["pre"]["tri_diff_ci95"][0], 0)
        self.assertGreater(details["modes"]["pre"]["tri_diff_ci95"][1], 0)
