import gzip
import json
from pathlib import Path
import tempfile
import unittest

from capture import digest, encode, parsed
from checkpoint import consolidate
from evaluate_v7 import decision, risk_report
from v7_protocol import ENGINES, EXPERIMENT, PROTOCOL, matched_preview, protocol, validate_v7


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
                "fetched": d + "T01:00:00Z", "entries": [[i, reg] for i, reg in enumerate(ids, 1)]}
        preview = {"cl": "12:00", "b": [[i, reg, *([None] * 11), 6.75]
                                        for i, reg in enumerate(ids, 1)]}
        self.assertTrue(matched_preview(card, preview))
        card["preview"] = preview
        card["preview_proof"] = {"source": "https://boatraceopenapi.github.io/api/v1/today.json",
                                 "fetched": d + "T02:53:00Z"}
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
