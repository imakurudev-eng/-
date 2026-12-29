from datetime import date, timedelta
from http.client import IncompleteRead
from itertools import permutations
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import race_records
from race_records import (boat_cancelled, boat_outcomes, grade, grade_blend, has_unsettled, instant, make_forecast, number_one,
                          public_bytes, qualifies, settle, settle_day, tally)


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

    def test_a_board_with_the_daily_correction_is_marked_as_such(self):
        day, before = "2026-12-29", "2026-12-28"
        entries = [[i, 4000 + i, "選手", "B1", 10 + i, 30.0, 20 + i, 30.0, "", 5.0, 30.0, 5.0, 30.0] for i in range(1, 7)]
        codes = ["-".join(map(str, order)) for order in permutations(range(1, 7), 3)]
        row = {"venue": "01", "number": 1, "ids": [e[1] for e in entries], "win": [.5, .1, .1, .1, .1, .1],
               "top": [[code, .02] for code in codes[:15]]}
        board = {"date": day, "fetched_at": before + "T20:00:00Z", "generated_at": before + "T20:01:00Z",
                 "model_sha256": "m", "model_as_of": before, "features_as_of": before, "races": [row]}
        files = {
            "today_races": {"date": day, "fetched_at": board["fetched_at"], "venues": {"01": [[1, "20:00", "", entries, ""]]}},
            "boatrace_data": {"meta": {"to": before}, "racers": [[e[1]] for e in entries]},
            "local_affinity": {"_as_of": before}, "local_course_counts": {"as_of": before}, "racer_features": {"as_of": before},
        }
        checked = []

        def pages(app, names, reasons):
            checked.append(names)
            return {"data/model_params.json": "m"}

        for refine, long in (("c" * 64, "d" * 16), ("c" * 64, None), (None, None)):
            files["program_scores"] = {**board, "refine_sha256": refine, "long_model": long}
            with patch.object(race_records, "read_app", lambda app, name: files[name]), \
                 patch.object(race_records, "verified_files", pages), \
                 patch.object(race_records, "iso_now", lambda: day + "T01:00:00+00:00"):
                *_, forecasts, targets = race_records.capture_boat(day)
            self.assertEqual(targets, ["01-1"])
            self.assertEqual((forecasts["01-1"].get("refine"), forecasts["01-1"].get("long")), (refine, long))
            self.assertEqual(forecasts["01-1"]["top15"], row["top"])
        for name in ("data/refine_params.json", "data/form_state.json", "data/long_forecast.json", "refine.mjs"):
            self.assertIn(name, checked[0])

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

    def test_races_after_the_last_listed_one_of_a_finished_day_are_cancelled(self):
        targets = {f"{v}-{n}" for v in ("10", "15", "24") for n in range(1, 13)}
        listed = {f"15-{n}": {} for n in range(1, 9)} | {f"24-{n}": {} for n in range(1, 13) if n != 5}
        self.assertEqual(boat_cancelled(targets, listed),
                         {f"15-{n}" for n in range(9, 13)} | {f"10-{n}" for n in range(1, 13)})
        self.assertEqual(boat_cancelled(targets, {}), set())  # No file is no evidence.
        self.assertEqual(grade(self.forecast, None, True), {"status": "cancelled"})
        self.assertEqual(grade(self.forecast, self.outcome, True)["status"], "graded")

    def test_cancelled_races_settle_the_day_and_a_later_result_still_counts(self):
        def outcome_of(number):
            return {**self.outcome, "rid": self.forecast["rid"]} if number == 1 else None

        with tempfile.TemporaryDirectory() as tmp:
            ledger, day = Path(tmp), "2026-12-19"
            path = ledger / "observations" / "boatrace" / day
            path.mkdir(parents=True)
            forecasts = {f"01-{n}": {**self.forecast, "venue": "01", "number": n, "mode": "pre", "official": True}
                         for n in (1, 2)}
            (path / "1-1.json").write_text(json.dumps({
                "run": 1, "attempt": 1, "commit": "c", "history": day, "seen": day + "T10:00:00+09:00",
                "hashes": {"data/model_params.json": "m"}, "targets": list(forecasts), "forecasts": forecasts}))

            def run(archive, **options):
                with patch("race_records.receipt", return_value=day + "T10:01:00+09:00"), \
                        patch("race_records.qualifies", return_value=True), \
                        patch("race_records.boat_outcomes", return_value=archive):
                    return settle_day(ledger, "boatrace", path, {}, **options)["official"]

            first = {"01-1": outcome_of(1)}
            self.assertEqual(run({})["pending"], 2)
            stopped = run(first)
            self.assertEqual((stopped["graded"], stopped["pending"], stopped["cancelled"]), (1, 0, 1))
            self.assertFalse(has_unsettled({"official": stopped}))
            # Neither an unavailable archive nor a quick pass turns it back into a pending race.
            self.assertEqual(run({}), stopped)
            self.assertEqual(run(first, quick=True), stopped)
            late = run({**first, "01-2": outcome_of(1)})
            self.assertEqual((late["graded"], late["cancelled"]), (2, 0))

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

    def test_grade_blend_and_settle_day_matched_comparison_preserve_v3_tallies(self):
        ids = [[1, "h1"], [2, "h2"], [3, "h3"]]
        forecast = {
            "venue": "06", "number": 11, "rid": "202606050811", "ids": ids,
            "start": "2026-12-27T15:40:00+09:00", "deadline": None,
            "cutoff": "2026-12-27T15:25:00+09:00", "fetched": "2026-12-27T12:00:00+09:00",
            "predicted": "2026-12-27T12:05:00+09:00", "mode": "live", "weights": 3, "official": False,
            "top1": [2, 0.45], "top15": [["2-1-3", 0.15]], "mass": 0.15,
            "blend": {"top1": [1, 0.55], "top15": [["1-2-3", 0.25]], "mass": 0.25, "odds_at": "2026-12-27T12:00:00+09:00"},
        }
        outcome = {
            "rid": "202606050811", "ids": ids, "start": "2026-12-27T15:40:00+09:00", "special": False,
            "podium": [[1, 1], [2, 2], [3, 3]], "pays": {"1-2-3": 4200}, "source": "pw01sde",
        }
        v3_res = grade(forecast, outcome)
        blend_res = grade_blend(forecast, v3_res, outcome)
        self.assertEqual((v3_res["win"], v3_res["rank"], v3_res["return"]), (False, None, 0))
        self.assertEqual((blend_res["win"], blend_res["rank"], blend_res["return"]), (True, 1, 4200))
        self.assertIsNone(grade_blend({**forecast, "blend": None}, v3_res, outcome))
        self.assertEqual(grade_blend(forecast, {"status": "pending"}, None), {"status": "pending"})

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp)
            obs_dir = ledger / "observations" / "jra" / "2026-12-27"
            obs_dir.mkdir(parents=True)
            obs = {
                "app": "jra", "day": "2026-12-27", "run": 100, "attempt": 1,
                "commit": "abc", "history": "2026-12-26",
                "hashes": {"data/model_params.json": "m1"},
                "seen": "2026-12-27T12:01:00+09:00",
                "targets": ["06-11"],
                "forecasts": {"06-11": forecast},
                "reasons": {},
            }
            (obs_dir / "100-1.json").write_text(json.dumps(obs), encoding="utf-8")
            with patch("race_records.receipt", return_value="2026-12-27T12:06:00+09:00"), \
                 patch("race_records.jra_outcomes", return_value={"06-11": outcome}):
                idx = settle_day(ledger, "jra", obs_dir, {})
            # Official v3 tally in `reference` is completely unchanged.
            self.assertEqual((idx["reference"]["win"], idx["reference"]["top15"], idx["reference"]["confirmed_return"]), (0, 0, 0))
            # Parallel matched `blend_compare` captures both v3 and blend on the same race.
            self.assertEqual(idx["blend_compare"]["with_odds"], 1)
            self.assertEqual((idx["blend_compare"]["v3"]["win"], idx["blend_compare"]["v3"]["top15"]), (0, 0))
            self.assertEqual((idx["blend_compare"]["blend"]["win"], idx["blend_compare"]["blend"]["top15"],
                              idx["blend_compare"]["blend"]["confirmed_return"]), (1, 1, 4200))
            daily = json.loads((ledger / "jra" / "2026-12-27.json").read_bytes())
            self.assertEqual(daily["races"][0]["blend_result"]["rank"], 1)

            # Without `blend`, no `blend_compare` key is emitted.
            plain_obs = {**obs, "forecasts": {"06-11": {k: v for k, v in forecast.items() if k != "blend"}}}
            (obs_dir / "100-1.json").write_text(json.dumps(plain_obs), encoding="utf-8")
            with patch("race_records.receipt", return_value="2026-12-27T12:06:00+09:00"), \
                 patch("race_records.jra_outcomes", return_value={"06-11": outcome}):
                plain_idx = settle_day(ledger, "jra", obs_dir, {})
            self.assertNotIn("blend_compare", plain_idx)

