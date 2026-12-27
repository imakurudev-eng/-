from datetime import date, timedelta
from http.client import IncompleteRead
from itertools import permutations
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from race_records import (boat_outcomes, grade, has_unsettled, instant, make_forecast, number_one, public_bytes,
                          qualifies, settle, tally)


class ForecastRecordsTest(unittest.TestCase):
    def setUp(self):
        self.forecast = {"rid": None, "ids": [[1, 4001], [2, 4002], [3, 4003]],
                         "top1": [1, .7], "top15": [["1-2-3", .3]]}
        self.outcome = {"ids": self.forecast["ids"], "special": False,
                        "podium": [[1, 1], [2, 2], [3, 3]], "pays": {"1-2-3": 2100}, "source": "K"}

    def test_reply_cut_short_is_retried_as_a_network_failure(self):
        url = "https://example.invalid/data.json"
        with patch("race_records.urlopen") as opened, patch("race_records.time.sleep"):
            reply = opened.return_value.__enter__.return_value
            reply.url = url
            reply.read.side_effect = [IncompleteRead(b"cut"), b"whole"]
            self.assertEqual(public_bytes(url), b"whole")
            reply.read.side_effect = IncompleteRead(b"cut")
            with self.assertRaises(OSError):
                public_bytes(url)

    def test_cutoff_uses_server_completion(self):
        meta = {"seen": "2026-12-20T05:40:00Z"}
        forecast = {"fetched": "2026-12-20T14:38:00+09:00", "predicted": "2026-12-20T05:41:00Z",
                    "cutoff": "2026-12-20T14:45:00+09:00"}
        self.assertTrue(qualifies(meta, forecast, "2026-12-20T05:44:30Z"))
        self.assertFalse(qualifies(meta, forecast, "2026-12-20T05:45:01Z"))
        self.assertFalse(qualifies(meta, forecast, None))

    def test_jra_records_end_before_the_close_of_sales(self):
        """The page counts every JRA record, because sales stop 2 minutes before the start at the earliest."""
        ids = [[1, "a"], [2, "b"], [3, "c"], [4, "d"], [5, "e"]]
        top = [["-".join(map(str, t)), .01] for t in list(permutations(range(1, 6), 3))[:15]]
        data = {"time": "15:40", "stamp": "2026-12-27T00:00:00Z", "mode": "pre", "weights": 0, "win": [.2] * 5,
                "top": top, "weight_source": "card", "feed_unavailable": False}

        def record(clock):
            at = f"2026-12-27T{clock}+09:00"
            with patch("race_records.iso_now", return_value=at):
                return make_forecast("2026-12-27", "06", 11, ids, "202606050811", data, [], at, False)

        forecast = record("15:25:00")
        self.assertEqual(instant(forecast["start"]) - instant(forecast["cutoff"]), timedelta(minutes=15))
        self.assertIsNone(record("15:25:01"))

    def test_the_market_forecast_is_stored_beside_v3_and_cannot_replace_it(self):
        ids = [[u, f"h{u}"] for u in range(1, 6)]
        top = [["-".join(map(str, t)), .01] for t in list(permutations(range(1, 6), 3))[:15]]
        v3 = {"time": "15:40", "stamp": "2026-12-27T00:00:00Z", "mode": "pre", "weights": 0, "win": [.2] * 5,
              "top": top, "weight_source": "card", "feed_unavailable": False}
        blend = {"win": [.1, .6, .1, .1, .1], "top": top, "odds_at": "2026-12-27T00:00:00Z"}

        def record(data):
            at = "2026-12-27T12:00:00+09:00"
            with patch("race_records.iso_now", return_value=at):
                return make_forecast("2026-12-27", "06", 11, ids, "202606050811", data, [], at, False)

        plain, both = record(v3), record({**v3, "blend": blend})
        self.assertEqual(both.pop("blend"), {"top1": [2, .6], "top15": top, "mass": sum(p for _, p in top),
                                             "odds_at": blend["odds_at"]})
        self.assertEqual(both, plain)
        self.assertEqual(record({**v3, "blend": {**blend, "win": [.6] * 5}}), plain)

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

    def test_quick_settle_auto_rechecks_past_unsettled_days_only(self):
        self.assertTrue(has_unsettled(None))
        self.assertTrue(has_unsettled({"official": {"pending": 1, "missing_pay": 0}, "reference": {"pending": 0, "missing_pay": 0}}))
        self.assertTrue(has_unsettled({"official": {"pending": 0, "missing_pay": 1}, "reference": {"pending": 0, "missing_pay": 0}}))
        self.assertFalse(has_unsettled({"official": {"pending": 0, "missing_pay": 0}, "reference": {"pending": 0, "missing_pay": 0}}))
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp)
            for d in ("2026-12-19", "2026-12-20", "2026-12-21"):
                (ledger / "observations" / "boatrace" / d).mkdir(parents=True)
            (ledger / "boatrace").mkdir(parents=True)
            (ledger / "boatrace" / "index.json").write_text(json.dumps({
                "updated_at": "2026-12-21T00:00:00Z",
                "days": [
                    {"day": "2026-12-21", "official": {"pending": 144, "missing_pay": 0}},
                    {"day": "2026-12-20", "official": {"pending": 152, "missing_pay": 0}},
                    {"day": "2026-12-19", "official": {"pending": 0, "missing_pay": 0}},
                ],
            }))
            calls = []

            def fake_settle_day(_ledger, _app, path, _cache, *, quick=False):
                calls.append((path.name, quick))
                return {"day": path.name, "official": {"pending": 0 if path.name == "2026-12-20" else 144, "missing_pay": 0}}

            with patch("race_records.settle_day", side_effect=fake_settle_day):
                settle(ledger, "2026-12-21", quick=True)
            # Dec 19 (already settled) skipped; Dec 20 (past unsettled) rechecked with quick=False; Dec 21 stays quick=True.
            self.assertEqual(calls, [("2026-12-20", False), ("2026-12-21", True)])

