import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from race_records import settle_day, weight_feed, tally


class CoverageTest(unittest.TestCase):
    day = "2026-12-20"

    def setUp(self):
        self.ledger = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.ledger / "observations" / "jra" / self.day
        self.folder.mkdir(parents=True)
        self.enterContext(patch("race_records.jra_outcomes", return_value={}))

    def write(self, run, mode):
        row = {"run": run, "attempt": 1, "seen": self.day + "T00:01:00Z", "commit": "fixture",
               "hashes": {"data/model_params.json": "fixture"}, "history": "2026-12-19",
               "targets": ["06-1", "06-2"], "reasons": {"06-2": "late" if run > 1 else "invalid_card"},
               "forecasts": {"06-1": {
                   "mode": mode, "venue": "06", "number": 1, "official": False, "ids": [[1, "a"]],
                   "fetched": self.day + "T00:00:00Z", "predicted": self.day + "T00:02:00Z",
                   "cutoff": self.day + "T00:10:00Z", "start": self.day + "T00:25:00Z",
                   "feed_unavailable": mode == "pre",
               }}}
        (self.folder / f"{run}-1.json").write_text(json.dumps(row))

    def settle(self):
        return settle_day(self.ledger, "jra", self.folder, {})

    def test_proof_and_live_survive_fallback(self):
        self.write(1, "live")
        self.write(2, "pre")
        with patch("race_records.proof_time", side_effect=[self.day + "T00:03Z", self.day + "T00:05Z"]):
            stats = self.settle()
        self.assertEqual(stats["reference"]["modes"]["live"]["recorded"], 1)
        self.assertEqual(stats["reasons"], {"invalid_card": 1})
        self.assertEqual(stats["weight_feed_unavailable"], 0)
        self.assertEqual(stats["deadline_unconfirmed"], 1)
        with patch("race_records.proof_time", side_effect=AssertionError("should reuse proof")):
            self.assertEqual(stats, self.settle())
            self.write(1, "pre")
            with self.assertRaisesRegex(ValueError, "observation changed"):
                self.settle()

    def test_unconfirmed_and_late_runs(self):
        self.write(1, "pre")
        with patch("race_records.proof_time", side_effect=[TimeoutError(), self.day + "T00:11Z"]):
            self.assertEqual(self.settle()["reasons"]["proof_missing"], 1)
            self.assertEqual(self.settle()["reasons"]["record_late"], 1)
        daily = json.loads((self.ledger / "jra" / (self.day + ".json")).read_bytes())
        self.assertEqual((len(daily["missing"]), len(daily["races"])), (2, 0))

    def test_outage_and_normal_day_change(self):
        with patch("race_records.url_bytes", side_effect=[TimeoutError(), b"[]",
                   b'{"date":"2026-12-19","races":{"old":1}}']):
            self.assertIsNone(weight_feed(self.day, {}))
            self.assertIsNone(weight_feed(self.day, {}))
            self.assertEqual(weight_feed(self.day, {})["races"], {})
        self.write(1, "pre")
        with patch("race_records.proof_time", return_value=self.day + "T00:03Z"):
            self.assertEqual(self.settle()["weight_feed_unavailable"], 1)

    def test_only_graded_mass(self):
        graded = {"status": "graded", "return": 0, "win": True, "rank": None}
        rows = [{"result": graded, "forecast": {"mass": .4}},
                {"result": graded, "forecast": {"mass": .1}},
                {"result": {"status": "pending"}, "forecast": {"mass": .9}}]
        self.assertEqual(tally(rows)["predicted_mass"], .5)
