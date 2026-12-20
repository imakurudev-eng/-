"""Regression tests for JRA Python <-> JS parity on 202609050612 and boundary tree splits."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

from rank_jra import race_rank_distribution
from train_jra import GBDT_FEATURE_SCALE, build_race_features, predict_race_win, quantize_tree_features


class JraParityRegressionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads((HERE / "fixtures" / "race_202609050612.json").read_text(encoding="utf-8"))
        cls.deployed = json.loads((ROOT / "jra/data/model_params.json").read_text(encoding="utf-8"))

    def _run_parity(self, model: dict, race_id: str):
        fixtures = []
        fx = self.fixture
        for live_flag in (False, True):
            eff_live = live_flag and all(e[8] is not None and 340 <= e[8] <= 640 for e in fx["entries"])
            blk = model["live" if eff_live else "pre"]
            X = build_race_features(fx["race_ctx"], fx["entries"], fx["snaps"], live_weight=eff_live)
            w = np.asarray(blk["w"], dtype=np.float64)
            wl, wp = predict_race_win(X, w, blk["trees"], feature_scale=blk.get("feature_scale"))
            s2 = float(blk["b2"]) + X @ np.asarray(blk["w2"], dtype=np.float64)
            s2 = s2 - float(np.mean(s2))
            s3 = float(blk["b3"]) + X @ np.asarray(blk["w3"], dtype=np.float64)
            s3 = s3 - float(np.mean(s3))
            rdist = race_rank_distribution(
                wl, s2, s3, wp, X[:, 0],
                np.array([sn["h"][10] for sn in fx["snaps"]], dtype=np.float64),
                blk["rank_heads"],
            )
            fixtures.append({
                "race_id": race_id,
                "live": live_flag,
                "expected_mode": "live" if eff_live else "pre",
                "race_ctx": fx["race_ctx"],
                "entries": fx["entries"],
                "snaps": fx["snaps"],
                "expected": {
                    "win": [round(float(x), 12) for x in rdist["win"]],
                    "top2": [round(float(x), 12) for x in rdist["top2"]],
                    "top3": [round(float(x), 12) for x in rdist["top3"]],
                    "trifecta": rdist["trifecta"],
                },
            })
        with tempfile.TemporaryDirectory() as tmp:
            pf = Path(tmp) / "parity.json"
            mf = Path(tmp) / "model.json"
            pf.write_text(json.dumps(fixtures, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            mf.write_text(json.dumps(model, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            out = subprocess.check_output(
                ["node", str(HERE / "verify_parity.mjs"), str(pf), str(mf)],
                cwd=ROOT,
                text=True,
            )
            self.assertIn("JRA parity passed", out)

    def test_202609050612_exact_boundary_split_legacy_and_quantized(self):
        # Reproduce the exact horse-15 rel_last_margin == 0.225 split from Actions run 50649505639
        # plus a transcendental days_log (feat 25) split at horse 13's exact quantized value.
        X_pre = build_race_features(self.fixture["race_ctx"], self.fixture["entries"], self.fixture["snaps"], False)
        self.assertEqual(float(X_pre[15, 67]), 0.22499999999999998)
        days_log_q = float(quantize_tree_features(X_pre[13:14, 25:26], GBDT_FEATURE_SCALE)[0, 0])

        # 1) Legacy unquantized model with boundary split at 0.225 (tests _sum_f64 exact IEEE-754 parity)
        legacy = json.loads(json.dumps(self.deployed))
        boundary_tree = [[90, 67], [-0.222692, 0.225], [1, -1], [-2, -3], [-0.010848, 0.004, 0.007096]]
        legacy["pre"]["trees"] = [*legacy["pre"]["trees"], boundary_tree]
        self._run_parity(legacy, "202609050612_legacy")

        # 2) Quantized model (feature_scale = 2^20) with exact boundary splits on both rel_last_margin and days_log
        quantized = json.loads(json.dumps(self.deployed))
        days_tree = [[25], [days_log_q], [-1], [-2], [-0.015, 0.015]]
        for mode in ("pre", "live"):
            quantized[mode]["feature_scale"] = GBDT_FEATURE_SCALE
            quantized[mode]["trees"] = [*quantized[mode]["trees"], boundary_tree, days_tree]
        self._run_parity(quantized, "202609050612_quantized")

    def test_202609050612_deployed_model_parity(self):
        self._run_parity(self.deployed, "202609050612_deployed")


if __name__ == "__main__":
    unittest.main()
