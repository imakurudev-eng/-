import unittest
from datetime import datetime, timedelta

from live_weights import current_start, due, observation, scheduled, watch_from


DAY = "2026-12-20"
CARD = {
    "rid": "202606050611", "time": "15:20", "dcn": "pw01dde0106202605061120261220/00",
    "horses": [{"u": 1, "hid": "one"}, {"u": 2, "hid": "two"}, {"u": 3, "hid": "three"}],
}
HEADER = {
    "race_id": CARD["rid"], "race_date": DAY, "start_time": CARD["time"],
    "denma_cname": CARD["dcn"],
}
FIELD = [
    {"umaban": h["u"], "horse_id": h["hid"], "horse_weight": 480, "weight_diff": None,
     "odds": 5, "pop": 2} for h in CARD["horses"]
]
AT = "2026-12-20T05:27:00Z"


class TestWeightFeed(unittest.TestCase):
    def test_first_start_and_explicit_scratch(self):
        header = dict(HEADER, scratched=[{"u": 3, "reason": "取消"}])
        row = observation(DAY, CARD, (header, FIELD[:2], []), AT, "digest")
        self.assertEqual(row["runners"], [[1, "one", 480, None], [2, "two", 480, None]])
        self.assertEqual(row["scratched"], [[3, "取消"]])
        self.assertEqual(row["fetched_at"], AT)

    def test_reject_incomplete_or_mismatched_card(self):
        for field in (FIELD[:2], FIELD[:2] + [FIELD[0]], FIELD[:2] + [dict(FIELD[2], horse_id="wrong")]):
            self.assertIsNone(observation(DAY, CARD, (HEADER, field, []), AT, "digest"))
        header = dict(HEADER, race_date="2026-12-19")
        self.assertIsNone(observation(DAY, CARD, (header, FIELD, []), AT, "digest"))

    def test_poll_boundaries(self):
        start = scheduled(DAY, CARD)
        self.assertFalse(due(start, start - timedelta(minutes=76), None))
        self.assertTrue(due(start, start - timedelta(minutes=75), None))
        self.assertFalse(due(start, start, None))
        row = observation(DAY, CARD, (HEADER, FIELD, []), AT, "digest")
        self.assertFalse(due(start, start - timedelta(minutes=35), row))
        self.assertTrue(due(start, start - timedelta(minutes=25), row))
        row["runners"][0][2] = None
        self.assertTrue(due(start, datetime.fromisoformat(AT) + timedelta(minutes=5), row))

    def test_first_morning_job_covers_racing_start(self):
        first = dict(CARD, time="09:40")
        self.assertLessEqual(watch_from(DAY, [first]), datetime.fromisoformat(DAY + "T07:23+09:00"))
        self.assertTrue(due(scheduled(DAY, first), datetime.fromisoformat(DAY + "T08:25+09:00"), None))

    def test_revised_start_and_last_check(self):
        header = dict(HEADER, start_time="15:25")
        row = observation(DAY, CARD, (header, FIELD, []), AT, "digest")
        self.assertEqual(row["previous_time"], "15:20")
        start = current_start(DAY, CARD, {"races": {CARD["rid"]: row}})
        self.assertEqual(start, datetime.fromisoformat(DAY + "T15:25+09:00"))
        row["fetched_at"] = (start - timedelta(minutes=6)).isoformat()
        self.assertFalse(due(start, start - timedelta(minutes=4), row))
        self.assertTrue(due(start, start - timedelta(minutes=3), row))
        self.assertFalse(due(start, start, row))
