import gzip
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest

from capture import digest, encode, parsed, stamp
from checkpoint import consolidate, stamp_verified_rows
from evaluate_v7 import RISK_GROUPS, decision, evaluate_v7, risk_groups, risk_report
from v7_protocol import (
    ENGINES,
    EXPERIMENT,
    OFFICIAL_BEFOREINFO,
    PROTOCOL,
    check_v7_feature_state,
    cross_check_official_preview,
    matched_preview,
    motor_exchange_provenance,
    parse_official_beforeinfo,
    protocol,
    validate_v7,
)


class V7Test(unittest.TestCase):
    def test_protocol_pins_committed_candidate_and_engines(self):
        config = protocol()
        root = PROTOCOL.parents[2]
        self.assertEqual(digest(PROTOCOL.with_name("v7-model.json").read_bytes()), config["candidate_sha256"])
        for name in ENGINES:
            self.assertEqual(digest((root / name).read_bytes()), config["engines"][name])

    def test_live_lineup_and_timestamps(self):
        config = protocol()
        d = config["start"]
        ids = list(range(4001, 4007))
        card = {"day": d, "venue": "01", "number": 1, "ids": ids, "clock": "12:00",
                "deadline": d + "T03:00:00Z", "cutoff": d + "T02:58:00Z",
                "fetched": d + "T01:00:00Z", "entries": [[i, reg] for i, reg in enumerate(ids, 1)],
                "motor_exchange_frames": [1, 4], "motor_venue_reset": False}
        preview = {"cl": "12:00", "b": [[i, reg, *([None] * 9), i, None, 6.75]
                                        for i, reg in enumerate(ids, 1)]}
        self.assertTrue(matched_preview(card, preview))
        card["preview"] = preview
        card["preview_proof"] = {
            "source": "https://boatraceopenapi.github.io/api/v1/today.json",
            "fetched": d + "T02:53:00Z",
            "official_check": {
                "source": f"{OFFICIAL_BEFOREINFO}?rno=1&jcd=01&hd={d.replace('-', '')}",
                "fetched": d + "T02:53:10Z",
                "status": "matched",
                "exh_matched": True,
                "course_matched": True,
                "official_courses": [1, 2, 3, 4, 5, 6],
            },
        }
        pair = {"mode": "live", "pre": [1/120] * 120, "alt": [1/120] * 120}
        row = {"app": "boatrace", "experiment": EXPERIMENT, "candidate_sha": config["candidate_sha256"],
               "protocol_sha": digest(PROTOCOL.read_bytes()), "pair_sha": digest(encode(pair)), "pair": pair,
               "files": {"race-model.mjs": config["engines"][ENGINES[0]]},
               "committed": d + "T02:00:00Z", "pages": d + "T02:52:00Z",
               "predicted": d + "T02:54:00Z", "race": card}
        row["record_sha"] = digest(encode(row))
        self.assertEqual(validate_v7(row, config, receipt=parsed(d + "T02:56:00Z")), (d, "01", 1))
        with self.assertRaisesRegex(ValueError, "Late workflow receipt"):
            validate_v7(row, config, receipt=parsed(d + "T02:59:00Z"))
        preview["b"][0][1] = 4999
        self.assertFalse(matched_preview(card, preview))

    def test_official_beforeinfo_parser_and_cross_check(self):
        sample_html = "".join(
            f'<tbody class="is-fs12"><tr><td>{i}</td><td></td><td>選手{i}</td><td>52.0kg</td><td>{6.60 + i/100:.2f}</td></tr></tbody>'
            for i in range(1, 7)
        ) + "".join(
            f'<span class="table1_boatImage1Number">{f}</span><span class="table1_boatImage1Time">.1{c}</span>'
            for c, f in enumerate([1, 5, 2, 3, 4, 6], 1)
        )
        parsed_off = parse_official_beforeinfo(sample_html)
        self.assertEqual(parsed_off["exh"], [6.61, 6.62, 6.63, 6.64, 6.65, 6.66])
        # Frame 5 took course 2 -> courses by frame 1..6 = [1, 3, 4, 5, 2, 6]
        self.assertEqual(parsed_off["courses"], [1, 3, 4, 5, 2, 6])
        preview_ok = {"b": [[i, 4000 + i, *([None] * 9), c, None, 6.60 + i / 100]
                            for i, c in enumerate([1, 3, 4, 5, 2, 6], 1)]}
        res_ok = cross_check_official_preview("2026-12-22", "02", 8, preview_ok, fetcher=lambda _u: sample_html)
        self.assertEqual(res_ok["status"], "matched")
        self.assertTrue(res_ok["exh_matched"])
        self.assertTrue(res_ok["course_matched"])
        preview_bad = {"b": [[i, 4000 + i, *([None] * 9), i, None, 6.60 + i / 100] for i in range(1, 7)]}
        res_bad = cross_check_official_preview("2026-12-22", "02", 8, preview_bad, fetcher=lambda _u: sample_html)
        self.assertEqual(res_bad["status"], "mismatch")
        self.assertFalse(res_bad["course_matched"])

    def test_motor_exchange_provenance_and_deep_in_separation(self):
        self.assertIn("deep_in", RISK_GROUPS)
        features = {
            "motor_zero_majority": {"01": False},
            "motor_venue_days": {"01": 20438},
            "motor_exchange_days": {},
            "motor_last_days": {"01-21": 20438},
            "motors": {"01-21": [0.1, 0.5, 0.2, 0.1, 0.2]},
        }
        entries = [[i, 4000 + i, f"R{i}", "A1", 20 + i, 0.0 if i <= 4 else 35.0] for i in range(1, 7)]
        frames, venue_reset = motor_exchange_provenance(features, "01", "2026-12-22", entries, entries)
        self.assertTrue(venue_reset)
        self.assertEqual(frames, [1, 2, 3, 4, 5, 6])

        # Case 1: 1-frame stays 1C, 5-frame moves to 2C -> BOTH course change AND deep_in
        race_deep = {
            "motor_exchange_frames": [1],
            "missing_history": False,
            "preview": {"pv": [2, 1, 2, 10, 10, 10],
                        "b": [[i, 4000 + i, *([None] * 9), c, None, 6.7] for i, c in enumerate([1, 3, 4, 5, 2, 6], 1)]},
        }
        g_deep = risk_groups(race_deep, [1 / 120] * 120)
        self.assertTrue(g_deep["course"])
        self.assertTrue(g_deep["deep_in"])
        self.assertTrue(g_deep["motor"])

        # Case 2: 1-frame pushed to 2C (c1_moved_out), 2-frame takes 1C -> course change True, deep_in False
        race_swap = {
            "motor_exchange_frames": [],
            "missing_history": False,
            "preview": {"pv": [2, 1, 2, 10, 10, 10],
                        "b": [[i, 4000 + i, *([None] * 9), c, None, 6.7] for i, c in enumerate([2, 1, 3, 4, 5, 6], 1)]},
        }
        g_swap = risk_groups(race_swap, [1 / 120] * 120)
        self.assertTrue(g_swap["course"])
        self.assertFalse(g_swap["deep_in"])
        self.assertFalse(g_swap["motor"])

    def test_consolidate_preserves_legacy_and_both_experiment_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "capture.jsonl"
            dest = Path(tmp) / "paired.jsonl.gz"
            race = dict(day="2026-12-22", venue="01", number=1, cutoff="2026-12-22T03:00:00Z")
            common = dict(app="boatrace", predicted="2026-12-22T02:50:00Z", race=race)
            rows = [common] + [dict(common, experiment=EXPERIMENT, pair={"mode": m}) for m in ("pre", "live")]
            path.write_bytes(b"".join(encode(row) + b"\n" for row in rows))
            self.assertEqual(consolidate([path], dest), 3)
            with gzip.open(dest, "rt") as f:
                self.assertEqual(len([json.loads(line) for line in f]), 3)

    def test_probability_only_is_not_hit_rate_evidence(self):
        pre = {m: dict(lo=-.001, hi=.001, delta=0, alt=.01)
               for m in ("triLL", "Top1", "TOP15", "winLL", "ECE2", "ECE3")}
        live = {m: dict(r) for m, r in pre.items()}
        pre["triLL"]["hi"] = -.001
        self.assertEqual(decision(pre, live, n_pre=3500, n_live=500, completed=True), "hold_probability_only")
        self.assertEqual(decision(pre, live, n_pre=3500, n_live=499, completed=True), "hold_coverage")
        pre["TOP15"]["lo"] = .001
        self.assertEqual(decision(pre, live, n_pre=3500, n_live=500, completed=True), "review_required")

    def test_badges_require_sufficient_evidence(self):
        wind = {str(i): [30, 3] for i in range(10)}
        self.assertTrue(risk_report({"wind": wind})["wind"]["confirmed"])
        self.assertFalse(risk_report({"wave": {"one": [300, 30]}})["wave"]["confirmed"])

    def test_feature_state_fails_loudly_when_v7_fields_missing_or_stale(self):
        valid = {
            "as_of": "2026-12-21",
            "rated_day": "2026-12-22",
            "ratings": {"4001": [0.1, 0.2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.1]},
            "motors": {"01-21": [0.1, 0.2, 0.1, 0.1, 0.2]},
            "motor_last_days": {"01-21": 20442},
            "motor_venue_days": {"01": 20442},
            "motor_zero_majority": {"01": False},
        }
        check_v7_feature_state(valid, day="2026-12-22")
        for key in ("ratings", "motors", "rated_day", "motor_last_days", "motor_venue_days", "motor_zero_majority"):
            broken = dict(valid)
            broken.pop(key)
            with self.assertRaisesRegex(RuntimeError, key):
                check_v7_feature_state(broken, day="2026-12-22")
        with self.assertRaisesRegex(RuntimeError, "as_of"):
            check_v7_feature_state(dict(valid, as_of="2026-12-22"), day="2026-12-22")
        with self.assertRaisesRegex(RuntimeError, "rated_day"):
            check_v7_feature_state(dict(valid, rated_day="2026-12-23"), day="2026-12-22")

    def _make_v7_row(self, config, d, number, *, mode="pre", official_status="matched", receipt=None):
        ids = list(range(4001, 4007))
        clock = f"{10 + number // 10:02d}:{number % 60:02d}" if number <= 12 else "12:00"
        if number <= 12:
            clock = f"{9 + number:02d}:00"
        dl = f"{d}T{int(clock[:2]) - 9:02d}:00:00Z"
        cutoff_min = 2 if mode == "live" else 10
        cutoff_dt = parsed(dl) - timedelta(minutes=cutoff_min)
        cutoff = cutoff_dt.isoformat().replace("+00:00", "Z")
        fetched = (cutoff_dt - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        committed = (cutoff_dt - timedelta(minutes=40)).isoformat().replace("+00:00", "Z")
        pages = (cutoff_dt - timedelta(minutes=20)).isoformat().replace("+00:00", "Z")
        predicted = (cutoff_dt - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
        card = {
            "day": d, "venue": "01", "number": number, "ids": ids, "clock": clock,
            "deadline": dl, "cutoff": cutoff, "fetched": fetched,
            "entries": [[i, reg] for i, reg in enumerate(ids, 1)],
            "motor_exchange_frames": [], "motor_venue_reset": False,
        }
        if mode == "live":
            preview = {"cl": clock, "b": [[i, reg, *([None] * 9), i, None, 6.75] for i, reg in enumerate(ids, 1)]}
            card["preview"] = preview
            proof = {
                "source": "https://boatraceopenapi.github.io/api/v1/today.json",
                "fetched": (cutoff_dt - timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
            }
            if official_status is not None:
                proof["official_check"] = {
                    "source": f"{OFFICIAL_BEFOREINFO}?rno={number}&jcd=01&hd={d.replace('-', '')}",
                    "fetched": (cutoff_dt - timedelta(minutes=8)).isoformat().replace("+00:00", "Z"),
                    "status": official_status,
                    "exh_matched": official_status == "matched",
                    "course_matched": official_status == "matched",
                    "official_courses": [1, 2, 3, 4, 5, 6],
                }
            card["preview_proof"] = proof
        pair = {"mode": mode, "pre": [1 / 120] * 120, "alt": [1 / 120] * 120}
        row = {
            "app": "boatrace", "experiment": EXPERIMENT, "candidate_sha": config["candidate_sha256"],
            "protocol_sha": digest(PROTOCOL.read_bytes()), "pair_sha": digest(encode(pair)), "pair": pair,
            "files": {
                "race-model.mjs": config["engines"][ENGINES[0]],
                "ratings.mjs": config["engines"][ENGINES[1]],
                "predict.mjs": config["engines"][ENGINES[2]],
            },
            "committed": committed, "pages": pages, "predicted": predicted, "race": card,
        }
        row["record_sha"] = digest(encode(row))
        if receipt is not None:
            row["receipt"] = receipt
        return row

    def test_stamp_verified_rows_and_require_receipt(self):
        config = protocol()
        d = config["start"]
        row_ok = self._make_v7_row(config, d, 2, mode="pre")
        row_late = self._make_v7_row(config, d, 1, mode="pre")
        raw = encode(row_ok) + b"\n" + encode(row_late) + b"\n"
        # Receipt at 01:47Z is before race 2 cutoff (01:50Z) and after race 1 cutoff (00:50Z).
        stamped = stamp_verified_rows(raw, parsed(d + "T01:47:00Z"), config=config)
        rows = [json.loads(line) for line in stamped.splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["race"]["number"], 2)
        self.assertEqual(rows[0]["receipt"], d + "T01:47:00Z")
        self.assertEqual(validate_v7(rows[0], config, require_receipt=True), (d, "01", 2))
        with self.assertRaisesRegex(ValueError, "Missing server receipt"):
            validate_v7(row_ok, config, require_receipt=True)

    def test_whole_second_receipt_covers_its_whole_second(self):
        # GitHub drops the fraction, so a capture stored right after its prediction looks earlier.
        config = protocol()
        row = self._make_v7_row(config, config["start"], 2)
        cutoff = parsed(row["race"]["cutoff"])
        second = cutoff - timedelta(minutes=5)
        row["predicted"] = stamp(second + timedelta(microseconds=700000))
        row["record_sha"] = digest(encode({k: v for k, v in row.items() if k != "record_sha"}))
        raw = encode(row) + b"\n"
        kept = json.loads(stamp_verified_rows(raw, second, config=config))
        self.assertEqual(kept["receipt"], stamp(second))
        self.assertEqual(validate_v7(kept, config, require_receipt=True), (config["start"], "01", 2))
        with self.assertRaisesRegex(ValueError, "Late workflow receipt"):
            stamp_verified_rows(raw, second - timedelta(seconds=1), config=config)
        # The cutoff second may end after the cutoff, so it is not accepted as a timely receipt.
        self.assertTrue(stamp_verified_rows(raw, cutoff - timedelta(seconds=1), config=config))
        self.assertEqual(stamp_verified_rows(raw, cutoff, config=config), b"")
        with self.assertRaisesRegex(ValueError, "Late workflow receipt"):
            validate_v7(row, config, receipt=cutoff)

    def test_evaluate_v7_excludes_unverified_and_checks_gaps(self):
        config = protocol()
        start_d = date.fromisoformat(config["start"])
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE archive (kind TEXT, race_date TEXT, jcd TEXT, rno INTEGER, payload TEXT)")
        db.execute("CREATE TABLE ingested (kind TEXT, race_date TEXT, count INTEGER)")
        ids = list(range(4001, 4007))
        rows = []
        for offset in range(30):
            d = (start_d + timedelta(days=offset)).isoformat()
            db.execute("INSERT INTO ingested VALUES ('K', ?, 2)", (d,))
            for rno in (1, 2):
                k_payload = {"boats": [[i, ids[i - 1], i, i, 6.75, 0.15] for i in range(1, 7)]}
                b_payload = {"deadline": f"{9 + rno:02d}:00", "boats": [[i, ids[i - 1]] for i in range(1, 7)]}
                db.execute("INSERT INTO archive VALUES ('K', ?, '01', ?, ?)", (d, rno, json.dumps(k_payload)))
                db.execute("INSERT INTO archive VALUES ('B', ?, '01', ?, ?)", (d, rno, json.dumps(b_payload)))
                # On day offset 5, omit race 2 PRE to create a 50% (<80%) mid-period coverage gap.
                if not (offset == 5 and rno == 2):
                    pre_row = self._make_v7_row(config, d, rno, mode="pre")
                    pre_row["receipt"] = (parsed(pre_row["race"]["cutoff"]) - timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
                    rows.append(pre_row)
            # Day 0 LIVE tests: rno 1 matched, rno 2 unavailable; Day 1 LIVE: rno 1 unrecorded, rno 2 missing receipt.
            if offset == 0:
                l1 = self._make_v7_row(config, d, 1, mode="live", official_status="matched")
                l1["receipt"] = (parsed(l1["race"]["cutoff"]) - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
                l2 = self._make_v7_row(config, d, 2, mode="live", official_status="unavailable")
                l2["receipt"] = (parsed(l2["race"]["cutoff"]) - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
                rows.extend([l1, l2])
            elif offset == 1:
                l1 = self._make_v7_row(config, d, 1, mode="live", official_status=None)
                l1["receipt"] = (parsed(l1["race"]["cutoff"]) - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
                l2 = self._make_v7_row(config, d, 2, mode="live", official_status="matched", receipt=None)
                rows.extend([l1, l2])

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "paired.jsonl.gz"
            with gzip.open(ledger, "wb") as f:
                for row in rows:
                    f.write(encode(row) + b"\n")
            res = evaluate_v7(db, ledger, config, "2027-01-21")
            self.assertEqual(res["counts"]["live"]["qualified"], 1)
            self.assertEqual(res["counts"]["live"]["unconfirmed_excluded"], 2)
            self.assertEqual(res["rejected_records"].get("Missing server receipt timestamp"), 1)
            self.assertEqual(res["shortfall"]["mid_period_gap_days"], [(start_d + timedelta(days=5)).isoformat()])
            self.assertEqual(res["status"], "hold_mid_period_gap")
            self.assertTrue(res["metrics"]["pre"] and res["metrics"]["live"] and res["risk"]["pre"])

            # Before the window closes, or before its last results arrive, only coverage is reported.
            interim = evaluate_v7(db, ledger, config, config["end"])
            db.execute("DELETE FROM ingested WHERE race_date=?", (config["end"],))
            for early in (interim, evaluate_v7(db, ledger, config, "2027-01-21")):
                self.assertEqual(early["status"], "collecting")
                self.assertEqual(early["counts"], res["counts"])
                self.assertEqual(early["metrics"], {"pre": {}, "live": {}})
                self.assertEqual(early["risk"], {"pre": {}, "live": {}})

        # Also check decision() direct gates: <30 days, missing results, missing race day.
        pre = {m: dict(lo=-.001, hi=.001, delta=0, alt=.01)
               for m in ("triLL", "Top1", "TOP15", "winLL", "ECE2", "ECE3")}
        live = {m: dict(r) for m, r in pre.items()}
        pre["triLL"]["hi"] = -.001
        pre["TOP15"]["lo"] = .001
        self.assertEqual(decision(pre, live, n_pre=3500, n_live=500, completed=True, window_days=29), "hold_window_too_short")
        self.assertEqual(decision(pre, live, n_pre=3500, n_live=500, completed=True, missing_result_days=1), "hold_missing_results")
        self.assertEqual(decision(pre, live, n_pre=3500, n_live=500, completed=True, missing_days=1), "hold_missing_race_day")
        self.assertEqual(decision(pre, live, n_pre=3500, n_live=500, completed=True, gap_days=1), "hold_mid_period_gap")

