import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path

from export_board import DATA, ORDERS, export, summarize


class TestProgram(unittest.TestCase):
    def test_aggregate_all_finishes_before_truncating(self):
        probabilities = [x / 7260 for x in range(1, 121)]
        wins, top = summarize(probabilities)
        self.assertEqual(len(top), 15)
        self.assertAlmostEqual(sum(wins), 1)
        for i, win in enumerate(wins):
            self.assertAlmostEqual(win, sum(probabilities[20*i:20*(i+1)]))
        self.assertEqual(top[0], ["6-5-4", probabilities[-1]])
        self.assertEqual(top[-1], ["-".join(map(str, ORDERS[-15])), probabilities[-15]])

    def test_reject_bad_distributions(self):
        for p in ([.01] * 100, [0.] * 120, [math.nan] * 120, [-1., 2.] + [0.] * 118):
            with self.assertRaises(ValueError):
                summarize(p)

    def test_export_includes_model_and_feature_metadata(self):
        today = json.loads((DATA / "today_races.json").read_bytes())
        model = json.loads((DATA / "model_params.json").read_bytes())
        features = json.loads((DATA / "racer_features.json").read_bytes())
        base = json.loads((DATA / "boatrace_data.json").read_bytes())
        local_cc = json.loads((DATA / "local_course_counts.json").read_bytes())
        local_af = json.loads((DATA / "local_affinity.json").read_bytes())
        hist_max = max(model["as_of"], features["as_of"], base["meta"]["to"], local_cc["as_of"], local_af["_as_of"])
        if not today.get("date") or hist_max >= today["date"]:
            self.skipTest("today_races is not strictly newer than model/features history")
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp)
            shutil.copy2(DATA / "today_races.json", dst / "today_races.json")
            export(dst)
            out = json.loads((dst / "program_scores.json").read_bytes())
            self.assertEqual(out["date"], today["date"])
            self.assertEqual(out["fetched_at"], today["fetched_at"])
            self.assertEqual(out["model_version"], model["version"])
            self.assertEqual(out["model_as_of"], model["as_of"])
            self.assertEqual(out["features_as_of"], features["as_of"])
            self.assertEqual(len(out["model_sha256"]), 64)
            self.assertGreater(len(out["races"]), 0)
