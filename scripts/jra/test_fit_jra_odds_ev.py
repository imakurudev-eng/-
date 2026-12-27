"""Unit tests for scripts/jra/fit_jra_odds_ev.py."""
from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fit_jra_odds_ev as fit_ev


class TestFitJraOddsEv(unittest.TestCase):
    def test_unpack_odds_detail_and_align_variable_fields(self):
        detail = {
            "horses": [1, 3, 5, 8],
            "scale": 10,
            # 4*3*2 = 24 permutations; put 0 (no-vote) at index 0 (1-3-5)
            "t": [0] + [100 + i * 10 for i in range(1, 24)],
        }
        codes, odds = fit_ev.unpack_odds_detail(detail)
        self.assertEqual(len(codes), 24)
        self.assertEqual(codes[0], "1-3-5")
        self.assertTrue(np.isnan(odds[0]))
        self.assertAlmostEqual(odds[1], 11.0)

        prob_map = {c: 1.0 / len(codes) for c in codes}
        aligned = fit_ev.align_race_arrays(prob_map, codes, odds, "1-3-8")
        self.assertIsNotNone(aligned)
        p, o, won = aligned
        self.assertEqual(len(p), 23)
        self.assertAlmostEqual(float(p.sum()), 1.0, places=12)
        self.assertEqual(won, 0)  # 1-3-5 was masked so 1-3-8 is index 0
        self.assertAlmostEqual(o[won], 11.0)

        # Winning ticket missing valid odds -> race excluded cleanly.
        self.assertIsNone(fit_ev.align_race_arrays(prob_map, codes, odds, "1-3-5"))

    def test_pooled_race_and_cross_validation_recover_calibrated_exponents(self):
        rng = np.random.default_rng(20261227)
        true_chance = np.array([0.65, 0.45])
        true_share = np.array([0.15, 0.85])
        races = []
        for day_idx, day in enumerate(("2026-12-20", "2026-12-26", "2026-12-27")):
            for r_idx in range(35):
                # Mix variable field sizes: 5 horses (60 combos), 6 (120), 8 (336)
                m = (60, 120, 336)[(day_idx + r_idx) % 3]
                p = rng.dirichlet(np.full(m, 0.6))
                market = rng.dirichlet(np.full(m, 0.6))
                odds = fit_ev.PAYOUT_RATE / np.clip(market, 1e-5, 1.0)
                q_true = fit_ev.pooled_race(true_chance, p, odds)
                f_true = fit_ev.pooled_race(true_share, p, odds)
                won = int(rng.choice(m, p=q_true))
                payout = fit_ev.PAYOUT_RATE / max(1e-6, float(f_true[won]))
                races.append({"day": day, "rid": f"{day}-{r_idx}", "p": p, "odds": odds, "won": won, "payout": payout})

        buf = io.StringIO()
        with redirect_stdout(buf):
            res = fit_ev.cross_validate(races, top_k=10)
        self.assertEqual(res["n_races"], 105)
        self.assertEqual(len(res["days"]), 3)
        # Calibrated pooled log-loss should beat both raw forecast and raw market odds on synthetic pooled DGP.
        self.assertLess(res["ll_pooled"], res["ll_forecast"])
        self.assertLess(res["ll_pooled"], res["ll_market"])
        self.assertAlmostEqual(res["chance_exponents"][0], 0.65, delta=0.25)
        self.assertAlmostEqual(res["chance_exponents"][1], 0.45, delta=0.25)
        self.assertAlmostEqual(res["share_exponents"][1], 0.85, delta=0.15)


if __name__ == "__main__":
    unittest.main()
