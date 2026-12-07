import json
import unittest

from fetch_enrichment import _extract_day_previews
from fetch_results_and_programs import connect
from race_snapshots import observations, observed_before, record_snapshots


class SnapshotTests(unittest.TestCase):
    def test_repeated_payload_preserves_deadline_provenance(self):
        day = "2026-12-07"
        key = ("boat_P", day, "01", 1)
        cutoff = f"{day}T02:00:00Z"
        rows = [
            (*key, f"{day}T01:00:00Z", None, "v0", {"value": 1}),
            (*key, f"{day}T01:30:00Z", cutoff, "v1", {"value": 1}),
            (*key, cutoff, cutoff, "v2", {"value": 2}),
            (*key, f"{day}T02:05:00Z", f"{day}T02:10:00Z", "v3", {"value": 3}),
        ]
        db = connect(":memory:")
        self.addCleanup(db.close)
        self.assertEqual(record_snapshots(db, rows), 4)
        self.assertEqual(record_snapshots(db, rows), 0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM pre_race_snapshots").fetchone(), (3,))

        history = observations(db, key[0], day, day)[key[1:]]
        self.assertEqual(observed_before(history, cutoff), {"value": 1})
        self.assertIsNone(observed_before(history, f"{day}T01:30:00Z"))
        self.assertIsNone(observed_before(history, None))

    def test_live_preview_rejects_wrong_date_and_registration(self):
        race = {
            "date": "2026-12-06",
            "racers": {str(frame): {"number": 4000 + frame} for frame in range(1, 7)},
            "preview": {"racers": {"1": {"number": 9999, "exhibition_time": 6.12}}},
        }
        payload = {"programs": {"stadiums": {"1": {"races": {"1": race}}}}}
        self.assertEqual(_extract_day_previews("2026-12-07", payload, require_date=True), [])
        record = json.loads(_extract_day_previews("2026-12-06", payload, require_date=True)[0][-1])
        self.assertIsNone(record["b"][0][13])

        race["preview"]["racers"]["1"]["number"] = 4001
        record = json.loads(_extract_day_previews("2026-12-06", payload, require_date=True)[0][-1])
        self.assertEqual(record["b"][0][13], 6.12)
        del race["date"]
        self.assertEqual(_extract_day_previews("2026-12-06", payload, require_date=True), [])


if __name__ == "__main__":
    unittest.main()
