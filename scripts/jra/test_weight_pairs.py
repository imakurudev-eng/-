import copy
from datetime import date
import itertools
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from evaluate_weight_pairs import evaluate

ROOT = Path(__file__).resolve().parents[2]
DAY = "2026-12-20"
CARD = {
    "rid": "202606050611", "dcn": "card", "time": "15:20", "grade": "1勝",
    "biases": [0] * 5, "surf": "芝", "dist": 1600, "cond": "良",
    "fetched_at": "2026-12-20T01:00:00Z", "body_sha256": "card-hash",
    "horses": [{"u": n, "hid": f"runner-{n}", "w": i, "wt": 51 + i, "age": 4, "sex": "牡"}
               for i, n in enumerate([1, 2, 3, 5, 10], 1)],
}
WEIGHTS = {
    "dcn": "card", "time": "15:20", "fetched_at": "2026-12-20T05:50:00Z", "body_sha256": "weights-hash",
    "runners": [[h["u"], h["hid"], 450 + i * 10, i - 1] for i, h in enumerate(CARD["horses"])],
    "scratched": [],
}


def forecast(card=CARD, row=None):
    feed = {"date": DAY, "races": {card["rid"]: row}} if row else None
    payload = {"day": DAY, "now": "2026-12-20T06:00:00Z", "cards": [card], "feed": feed}
    return json.loads(subprocess.check_output(
        ["node", "scripts/forecast_jra.mjs"], input=json.dumps(payload).encode(), cwd=ROOT,
    ))[0]


def settled(day, rid, group="official", live_hit=True):
    numbers = [h["u"] for h in CARD["horses"]]
    codes = ["-".join(map(str, ticket)) for ticket in itertools.permutations(numbers, 3)]
    hit = {"top1": [1, .4], "top15": [[code, .02] for code in codes[:15]], "mass": .3}
    miss = {"top1": [5, .3], "top15": [[code, .01] for code in codes[-15:]], "mass": .15}
    live, pre = (hit, miss) if live_hit else (miss, hit)
    return {
        "group": group, "proof_time": f"{day}T05:58:00Z",
        "forecast": {
            "rid": rid, "mode": "live", "ids": [[n, f"horse{n}"] for n in numbers], "weights": len(numbers),
            "start": f"{day}T15:20:00+09:00", "cutoff": f"{day}T15:05:00+09:00",
            "deadline": f"{day}T15:18:00+09:00" if group == "official" else None,
            "fetched": f"{day}T05:52:00Z", "predicted": f"{day}T05:55:00Z",
            "official": group == "official", "body_sha": "weight", "pre": pre, **live,
        },
        "result": {"status": "graded", "win": live_hit, "rank": 1 if live_hit else None, "actual": "1-2-3"},
    }


class ForecastPairTest(unittest.TestCase):
    def test_masked_pre_matches_public_card_across_weight_versions(self):
        base = forecast()
        self.assertEqual((base["mode"], base["weights"], base["weight_source"]), ("pre", 0, "card"))
        self.assertNotIn("pre", base)
        live = forecast(row=WEIGHTS)
        self.assertEqual((live["mode"], live["weights"], live["weight_source"]), ("live", 5, "feed"))
        self.assertEqual(live["pre"], {"win": base["win"], "top": base["top"]})
        self.assertEqual(live["body"], "weights-hash")
        weighted_card = copy.deepcopy(CARD)
        for h, (_, _, hw, hwd) in zip(weighted_card["horses"], WEIGHTS["runners"]):
            h.update(hw=hw, hwd=hwd)
        via_card = forecast(weighted_card)
        self.assertEqual(via_card["weight_source"], "card")
        for key in ["win", "top", "pre"]:
            self.assertEqual(via_card[key], live[key])
        weighted_card["fetched_at"] = "2026-12-19T10:00:00Z"
        self.assertIsNone(forecast(weighted_card))

    def test_missing_or_stale_weights_do_not_create_pairs(self):
        partial = copy.deepcopy(WEIGHTS)
        partial["runners"][0][2:] = [None, None]
        self.assertNotIn("pre", forecast(row=partial))
        stale = {**WEIGHTS, "fetched_at": "2026-12-20T00:10:00Z"}
        self.assertNotIn("pre", forecast(row=stale))
        scratched = {**WEIGHTS, "scratched": [[1, "取消"]], "runners": WEIGHTS["runners"][1:]}
        self.assertIsNone(forecast(row=scratched))
        self.assertIsNone(forecast({**CARD, "result": {"podium": []}}, WEIGHTS))


class PairEvaluationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = Path(tmp.name)
        (self.ledger / "jra").mkdir()

    def write(self, day, rows):
        (self.ledger / "jra" / f"{day}.json").write_text(json.dumps({"day": day, "races": rows}))

    def test_timing_groups_and_exclusions(self):
        old = settled(DAY, "old")
        del old["forecast"]["pre"]
        pending = settled(DAY, "pending")
        pending["result"] = {"status": "pending"}
        self.write(DAY, [old, pending, settled(DAY, "one"), settled(DAY, "ref", "reference", live_hit=False)])
        result = evaluate(self.ledger)
        self.assertEqual(result["official"]["paired_races"], 1)
        self.assertEqual(result["official"]["counts"]["no_pre_pair"], 1)
        self.assertEqual(result["official"]["counts"]["not_graded"], 1)
        self.assertEqual(result["official"]["top15"]["gained"], 1)
        self.assertEqual(result["reference"]["top15"]["lost"], 1)
        self.assertEqual(result["reference"]["top1"]["net"], -1)
        self.assertIsNone(result["official"]["top1"]["paired_day_95pct_pp"])

    def test_day_bootstrap_race_weighting_and_time_window(self):
        earlier = "2026-12-19"
        self.write(earlier, [settled(earlier, "first", live_hit=False)])
        self.write(DAY, [settled(DAY, "one"), settled(DAY, "two")])
        report = evaluate(self.ledger)["official"]
        self.assertEqual(report["paired_days"], 2)
        self.assertAlmostEqual(report["top15"]["live_minus_pre_pp"], 100 / 3)
        self.assertEqual(report["top15"]["paired_day_95pct_pp"], [-100, 100])
        self.assertEqual(evaluate(self.ledger, start=date.fromisoformat(DAY))["official"]["paired_races"], 2)

    def test_reject_late_proof_or_duplicate(self):
        late = settled(DAY, "late")
        late["proof_time"] = f"{DAY}T06:06:00Z"
        self.write(DAY, [late])
        with self.assertRaisesRegex(ValueError, "late proof"):
            evaluate(self.ledger)
        self.write(DAY, [settled(DAY, "one"), settled(DAY, "one")])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            evaluate(self.ledger)
