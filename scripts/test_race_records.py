from datetime import date
import unittest
from unittest.mock import patch

from race_records import boat_outcomes, grade, number_one, qualifies, tally


class ForecastRecordsTest(unittest.TestCase):
    def setUp(self):
        self.forecast = {"rid": None, "ids": [[1, 4001], [2, 4002], [3, 4003]],
                         "top1": [1, .7], "top15": [["1-2-3", .3]]}
        self.outcome = {"ids": self.forecast["ids"], "special": False,
                        "podium": [[1, 1], [2, 2], [3, 3]], "pays": {"1-2-3": 2100}, "source": "K"}

    def test_cutoff_uses_server_completion(self):
        meta = {"seen": "2026-12-20T05:40:00Z"}
        forecast = {"fetched": "2026-12-20T14:38:00+09:00", "predicted": "2026-12-20T05:41:00Z",
                    "cutoff": "2026-12-20T14:45:00+09:00"}
        self.assertTrue(qualifies(meta, forecast, "2026-12-20T05:44:30Z"))
        self.assertFalse(qualifies(meta, forecast, "2026-12-20T05:45:01Z"))
        self.assertFalse(qualifies(meta, forecast, None))

    def test_returns_and_missing_are_distinct(self):
        hit = grade(self.forecast, self.outcome)
        miss = grade({**self.forecast, "top15": [["2-3-1", .4]]}, self.outcome)
        result = tally([{"result": p} for p in (hit, miss)])
        self.assertEqual((result["top15"], result["stake"], result["confirmed_return"]), (1, 3000, 2100))
        unknown = grade(self.forecast, {**self.outcome, "pays": {}})
        self.assertEqual((unknown["rank"], unknown["return"]), (1, None))
        self.assertEqual(tally([{"result": unknown}])["missing_pay"], 1)

    def test_field_change_or_special_result(self):
        self.assertEqual(grade(self.forecast, {**self.outcome, "ids": []})["status"], "field_changed")
        self.assertEqual(grade(self.forecast, {**self.outcome, "special": True})["status"], "special_result")
        self.assertEqual(grade(self.forecast, None)["status"], "pending")

    def test_official_boat_tokens(self):
        boats = [[f, 4000 + f, f, f, None, None] for f in range(1, 7)]
        k = {("01", 1): {"boats": boats, "payouts": {"3連単": ["1-2-3", "2100", "人気", "7"]}}}
        with patch("race_records.load_boat_archive", return_value=("K", "2026-12-19", k)) as loader:
            result = boat_outcomes("2026-12-19")["01-1"]
        loader.assert_called_once_with(("K", date(2026, 12, 19)), defer_unavailable=True)
        self.assertEqual(result["pays"], {"1-2-3": 2100})
        self.assertFalse(result["special"])

    def test_invalid_ticket_order_fails_closed(self):
        with self.assertRaises(ValueError):
            number_one([.2, .3, .5], [["1-2-3", 1.1]] * 15, self.forecast["ids"])
