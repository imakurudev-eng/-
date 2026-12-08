"""Regression coverage for numerical splits during partial live blending."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from train_models import GBDT_FEATURE_SCALE, PRIOR, parity_fixtures, verification_examples


ROOT = Path(__file__).resolve().parent.parent


class TreeParityTests(unittest.TestCase):
    def test_binary_grid_at_live_split(self):
        heads = [[1.0] + [0.0] * 33, [1.0] + [0.0] * 39]
        model = {
            "version": 6,
            "prior": PRIOR.tolist(),
            "pre_cols": [27],
            "live_cols": [27],
            "pre_race_weights": [[[0.0]] * 3] * 6,
            "live_weights": [[[0.0]] * 3] * 6,
            "pre_win_weights": [[0.0]] * 6,
            "live_win_weights": [[0.0]] * 6,
            "pre_win_temp": 1.0,
            "live_win_temp": 1.0,
            "rank_heads": {"pre": heads, "live": heads},
        }
        # With three exhibitions, boat 1's live program win rate minus the
        # field mean can straddle 0.875 in Python 3.12 and JavaScript.
        # The two tree leaves must not supply different corrections.
        model["live_gbdt"] = {
            "alpha": 1.0,
            "trees": [[[1], [0.875], [-1], [-2], [0.1, -0.1]]],
            "feature_scale": GBDT_FEATURE_SCALE,
        }
        fixtures = parity_fixtures(model, verification_examples(model["version"]))
        self.assertEqual(sum(s[3] is not None for s in fixtures[3]["slots"]), 3)
        with tempfile.TemporaryDirectory() as work:
            model_path = Path(work) / "model.json"
            fixtures_path = Path(work) / "parity.json"
            model_path.write_text(json.dumps(model))
            fixtures_path.write_text(json.dumps(fixtures))
            subprocess.run(
                ["node", str(ROOT / "scripts/verify_parity.mjs"), str(fixtures_path), str(model_path)],
                check=True, cwd=ROOT,
            )


if __name__ == "__main__":
    unittest.main()
