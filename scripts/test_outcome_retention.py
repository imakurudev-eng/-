"""Regression tests for refreshing and archiving official result evidence."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from race_records import cache_jra_outcomes, grade, jra_outcomes, merge_outcomes, settle_day


class OutcomeRetentionTest(unittest.TestCase):
    def setUp(self):
        self.day = "2026-12-19"
        self.key = "06-1"
        self.ledger = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.ledger / "observations" / "jra" / self.day
        self.folder.mkdir(parents=True)
        ids = [[n, f"horse{n}"] for n in (2, 6, 7, 9, 14)]
        self.result = {
            "starters": ids, "time": "10:05", "exception": False,
            "result_cname": "pw01sde0106202605050120261219/04",
            "podium": [{"fin": 1, "u": 14}, {"fin": 2, "u": 9}, {"fin": 3, "u": 6}],
            "payouts": {"3連単": [{"c": "14-9-6", "p": 13300}]},
        }
        card = {"rid": "202606050501", "rno": 1, "result": self.result}
        self.racecard = {"days": {self.day: {"06": [card]}}}
        self.forecast = {
            "rid": card["rid"], "ids": ids, "venue": "06", "number": 1, "mode": "pre",
            "start": self.day + "T10:05:00+09:00", "official": False,
            "cutoff": self.day + "T09:50:00+09:00", "deadline": None,
            "fetched": self.day + "T00:01:00Z", "predicted": self.day + "T00:03:00Z",
            "top1": [14, .4], "top15": [["14-9-6", .05]], "mass": .05,
        }
        meta = {"run": 1, "attempt": 1, "commit": "fixture", "history": "2026-12-13",
                "seen": self.day + "T00:02:00Z", "hashes": {"data/model_params.json": "fixture"},
                "targets": [self.key], "forecasts": {self.key: self.forecast}}
        (self.folder / "1-1.json").write_text(json.dumps(meta))
        self.enterContext(patch("race_records.proof_time", return_value=self.day + "T00:04:00Z"))
        self.enterContext(patch("race_records.read_app", return_value=self.racecard))

    def settle(self):
        return settle_day(self.ledger, "jra", self.folder, {})["reference"]

    def test_partial_refresh_does_not_clear_confirmed_return(self):
        self.assertEqual(self.settle()["confirmed_return"], 13300)
        for rows in ([], [{"c": "14-9-6", "p": 0}], [{"c": "6-9-14", "p": 800}],
                     [{"c": "14-9-6", "p": 10}, {"c": "14-9-6", "p": 20}]):
            self.result["payouts"] = {"3連単": rows}
            stats = self.settle()
            self.assertEqual((stats["confirmed_return"], stats["missing_pay"]), (13300, 0))
        self.assertEqual(jra_outcomes(self.day)[self.key]["pays"], {})

    def test_rollover_before_first_settlement_and_correction(self):
        cache_jra_outcomes(self.ledger)
        archived = self.ledger / "results" / "jra" / f"{self.day}.json"
        initial = archived.read_bytes()
        self.result["payouts"] = {}
        cache_jra_outcomes(self.ledger)
        self.assertEqual(archived.read_bytes(), initial)
        self.assertEqual(self.settle()["confirmed_return"], 13300)
        self.result["payouts"] = {"3連単": [{"c": "14-9-6", "p": 13700}]}
        cache_jra_outcomes(self.ledger)
        revised = archived.read_bytes()
        cache_jra_outcomes(self.ledger)
        self.assertEqual(archived.read_bytes(), revised)
        self.racecard["days"].clear()
        self.assertEqual(self.settle()["confirmed_return"], 13700)
        daily = json.loads((self.ledger / "jra" / f"{self.day}.json").read_bytes())
        history = daily["outcomes"][self.key]["changes"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["reason"], "payout_corrected")
        self.assertEqual(history[0]["previous"]["pays"], {"14-9-6": 13300})

    def test_new_identity_never_inherits_an_old_payout(self):
        old = jra_outcomes(self.day)
        outcome = old[self.key]
        for change in ({"ids": []}, {"start": self.day + "T10:10:00+09:00"},
                       {"rid": "202606050502"}, {"special": True},
                       {"podium": [[1, 9], [2, 14], [3, 6]]}):
            new = {self.key: {**outcome, "pays": {}, **change}}
            current = merge_outcomes(old, new)[self.key]
            self.assertEqual(current["pays"], {})
            self.assertEqual(current["changes"][0]["reason"], "result_changed")
            self.assertIsNone(grade(self.forecast, current).get("return"))

    def test_wrong_source_day_and_old_records_with_missing_starters(self):
        with patch("builtins.print") as warning:
            self.assertEqual(jra_outcomes("2026-12-20", self.racecard["days"][self.day]), {})
        self.assertIn("identity mismatch", warning.call_args.args[0])
        self.result.pop("starters")
        self.assertEqual(jra_outcomes(self.day), {})

    def test_older_cached_payout_cannot_reverse_a_later_correction(self):
        new = jra_outcomes(self.day)
        older = {self.key: {**new[self.key], "seen_at": "2020-01-01T00:00:00Z",
                            "pays": {"14-9-6": 12000}}}
        self.assertEqual(merge_outcomes(new, older), new)

    def test_boat_refund_and_changed_placings_supersede_prior_result(self):
        before = {"01-2": {"ids": [[1, 4321], [2, 4322], [3, 4323]],
                           "podium": [[1, 1], [2, 3], [3, 2]], "special": False,
                           "source": "K", "pays": {"1-3-2": 2300}}}
        partial = {"01-2": {**before["01-2"], "pays": {}}}
        self.assertEqual(merge_outcomes(before, partial), before)
        refund = {"01-2": {**partial["01-2"], "special": True}}
        self.assertEqual(merge_outcomes(before, refund)["01-2"]["pays"], {})

    def test_result_feed_is_only_for_settlement_and_checks_runner_ids(self):
        from race_records import verified_live_results
        races = self.racecard["days"][self.day]
        card = races["06"][0]
        card["horses"] = [{"u": n, "hid": hid} for n, hid in self.result["starters"]]
        row = {"result": self.result, "venue": "06", "number": 1,
               "fetched_at": self.day + "T03:00:00Z", "body_sha256": "a"*64}
        feed = {"date": self.day, "races": {card["rid"]: row}}
        with patch("race_records.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.fromisoformat("2026-12-20T04:00Z")
            self.assertEqual(verified_live_results(self.day, races, feed)[self.key]["pays"], {"14-9-6": 13300})
            card["horses"][0]["hid"] = "other"
            self.assertEqual(verified_live_results(self.day, races, feed), {})
