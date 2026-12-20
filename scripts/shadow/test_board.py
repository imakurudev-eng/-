import json
import math
import shutil
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from export_board import DATA, ORDERS, export, summarize
from capture import predict
from train_models import CLASS_MAP, DEFAULT_RECENT, DEFAULT_TACTICAL, race_prediction


class TestProgram(unittest.TestCase):
    def test_board_only_history_fallback(self):
        racers = json.loads((DATA / "boatrace_data.json").read_bytes())["racers"]
        entries = [
            [i, r[0], r[1], r[4], 10+i, 32., 20+i, 38., "", 4., 21., 0., 0.]
            for i, r in enumerate(racers[:6], 1)
        ]

        def card(boats, board=True):
            return dict(day="2026-12-20", venue="01", number=1, clock="10:00",
                        grade="general", entries=boats, ids=[e[1] for e in boats],
                        **({"board_only": True} if board else {}))

        rookie = deepcopy(entries)
        rookie[-1][1:4] = [9999, "新人", "B2"]
        two = deepcopy(rookie)
        two[-2][1:4] = [9998, "新人二", "B2"]
        cases = [card(entries, False), card(entries), card(rookie, False), card(rookie), card(two)]
        for k, bad in [(0, 5), (1, entries[0][1]), (1, 0), (1, "9999"), (1, None),
                       (2, "　"), (3, "C3"), (4, None), (5, None), (7, -1),
                       (8, 2), (9, 99.), (10, "0"), (11, None), (12, 101.)]:
            invalid = deepcopy(rookie)
            invalid[-1][k] = bad
            cases.append(card(invalid))
        cases.append(card(rookie[:-1] + [rookie[-1][:4]]))
        trial, standard, excluded, single, double, *invalid = predict("boatrace", cases)
        self.assertIn("alt", trial)
        self.assertEqual(standard, {"mode": trial["mode"], "pre": trial["pre"]})
        self.assertIsNone(excluded)
        for result, frames in [(single, [6]), (double, [5, 6])]:
            self.assertEqual(result["missing_history"], frames)
            self.assertNotIn("alt", result)
            summarize(result["pre"])
        self.assertTrue(all(case is None for case in invalid))

    def test_neutral_history_python_parity(self):
        # Synthetic debut field. Compute the Python input independently of boatPre.
        model = json.loads((DATA / "model_params.json").read_bytes())
        venues = json.loads((DATA / "boatrace_data.json").read_bytes())["stadiums"]
        stadium = next(s for s in venues if s["jcd"] == "01")
        entries, slots, contexts = [], [], []
        for i in range(1, 7):
            entries.append([i, 9900+i, f"新人{i}", "B2", 10+i, 30+i, 20+i, 40-i, "", 1., 0., 0., 0.])
            slots.append([i, i, 30+i, None, 40-i, 1., 0., 0., 0., "",
                          [None]*9 + [CLASS_MAP["B2"]], None])
            contexts.append([
                [[[0, 0, 0, 0, .17]]*3, 5.45, 0],
                stadium["history"][i-1], stadium["season_history"]["winter"][i-1],
                [0, 0, 0], 0, False, "general", *stadium["weather_proxy"],
                DEFAULT_RECENT, DEFAULT_TACTICAL, [0]*4,
                [0, None, None, None, None, 0, 0, 0, 1, -1, 0],
            ])
        card = dict(day="2026-12-20", venue="01", number=1, clock="10:00", grade="general",
                    entries=entries, ids=[e[1] for e in entries], board_only=True)
        actual, = predict("boatrace", [card])
        self.assertEqual(actual["missing_history"], list(range(1, 7)))
        expected = race_prediction(model, slots, contexts)
        self.assertLess(max(abs(a-b) for a, b in zip(actual["pre"], expected, strict=True)), 1e-9)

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
