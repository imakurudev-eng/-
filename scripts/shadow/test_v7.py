import gzip
import json
from pathlib import Path
import tempfile
import unittest

from capture import digest, encode, parsed
from checkpoint import consolidate
from evaluate_v7 import RISK_GROUPS, decision, risk_groups, risk_report
from v7_protocol import (
    ENGINES,
    EXPERIMENT,
    OFFICIAL_BEFOREINFO,
    PROTOCOL,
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
