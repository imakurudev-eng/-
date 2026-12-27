"""The score learned from past markets: what it may see, when it is refitted, and the page's copy of the mixture."""
import json
import random
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/jra")]
import fetch_jra
import market_prior as market

SATURDAYS = [str(date(2026, 9, 5) + timedelta(7 * i)) for i in range(15)]
FAIR = [.4, .25, .15, .08, .05, .04, .02, .01]


def payouts(first, second, third):
    """What the three pools return for FAIR win chances, with places by the Harville rule."""
    p1, p2, p3 = (FAIR[u - 1] for u in (first, second, third))
    exacta = p1 * p2 / (1 - p1)
    row = lambda code, amount: [{"c": code, "p": amount, "pop": 1}]
    return {"単勝": row(str(first), 80 / p1), "馬単": row(f"{first}→{second}", 75 / exacta),
            "3連単": row(f"{first}-{second}-{third}", 72.5 / (exacta * p3 / (1 - p1 - p2)))}


def add_day(path, day):
    """Three races of eight runners. Runner 1 is always the favourite, and the order of finish is random."""
    rng = random.Random(day)
    with closing(fetch_jra.init_db(path)) as db, db:
        for rno in (1, 2, 3):
            rid = f"{day.replace('-', '')}06{rno:02d}"
            order = rng.sample(range(1, 9), 8)
            horses = rng.sample(range(40), 8)
            race = {"race_id": rid, "race_date": day, "jyo": "06", "kai": 5, "day": 1, "rno": rno, "start_time": "15:40",
                    "title": "", "grade": "1勝", "surface": "芝" if rno == 1 else "ダート", "direction": "右",
                    "distance": 1600, "weather": "晴", "track_cond": "良", "age_cond": "", "weight_cond": "",
                    "prize1": 800, "n_starters": 8, "first_3f": 35.0, "last_3f": 36.0, "pace_diff": -1.0,
                    "payload": json.dumps({"payouts": payouts(*order[:3])})}
            entries = [{
                "race_id": rid, "umaban": u, "waku": u, "finish": place, "finish_status": "", "horse_id": f"h{h}",
                "horse_name": f"馬{h}", "sex": "牡", "age": 4, "weight_carried": 56.0, "allowance": 0,
                "jockey_id": f"j{h % 7}", "jockey_name": "", "trainer_id": f"t{h % 5}", "trainer_name": "",
                "horse_weight": 480, "weight_diff": 0, "blinker": 0, "time_sec": 95 + .2 * place,
                "margin_sec": .2 * (place - 1), "last_3f": 35 + .1 * place, "c1_pos": u, "c4_pos": place,
                "odds": None, "pop": u} for place, (u, h) in enumerate(zip(order, horses), 1)]
            fetch_jra.upsert_race_and_entries(db, race, entries, [(f"h{h}", f"馬{h}", "") for h in horses], [])


def card(day, horses=range(8)):
    return {"rid": f"{day.replace('-', '')}0611", "rno": 11, "surf": "芝", "dist": 1600, "grade": "1勝", "dir": "右",
            "cond": "良", "prize": 800, "wtc": "", "horses": [
                {"u": u, "w": u, "hid": f"h{h}", "jid": f"j{h % 7}", "tid": f"t{h % 5}", "sex": "牡", "age": 4,
                 "wt": 56.0, "alw": 0, "blk": 0, "st": "美浦", "sire": "", "dsire": ""} for u, h in enumerate(horses, 1)]}


class TeacherTest(unittest.TestCase):
    def test_the_first_three_are_solved_from_their_payouts(self):
        known = market.known_shares(range(1, 9), payouts(2, 1, 4))
        self.assertEqual({u: round(p, 9) for u, p in known.items()}, {1: .25, 0: .4, 3: .08})

    def test_shares_follow_popularity_and_the_payouts(self):
        share = market.win_shares(range(1, 9), range(1, 9), [1, 0, 3], payouts(2, 1, 4))
        self.assertAlmostEqual(share.sum(), 1)
        self.assertTrue((np.diff(share) <= 0).all(), share)
        self.assertLess(abs(np.log(share[0] / .4)), .1)

    def test_a_dead_heat_teaches_nothing(self):
        entries = [{"finish": f} for f in (1, 2, 2, 4, 5)]
        self.assertIsNone(market.teacher({"payload": "{}"}, entries))


class ScoreTest(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "history.sqlite"
        for day in SATURDAYS[:-1]:
            add_day(self.db, day)
        self.enterContext(patch.object(market, "print", create=True))

    def test_a_card_sees_only_the_results_of_earlier_days(self):
        day = SATURDAYS[9]
        races = market.jra.load_races_from_db(self.db)
        rows = [market.card_rows(day, "06", card(day))]
        (_, _, whole), = market.replay(races, rows, past=False)
        (_, _, before), = market.replay([r for r in races if r[0]["race_date"] < day], rows, past=False)
        np.testing.assert_array_equal(whole, before)
        self.assertGreater(np.isfinite(whole).sum(), 1000)

    def test_a_card_does_not_use_its_own_market_weights_or_result(self):
        plain = card(SATURDAYS[-1])
        rich = card(SATURDAYS[-1]) | {"result": {"podium": []}, "odds_at": "2026-12-12T00:00:00Z"}
        for i, h in enumerate(rich["horses"]):
            h.update(odds=2.0 + i, pop=i + 1, hw=480, hwd=2, mk=.5)
        self.assertEqual(market.card_rows("2026-12-12", "06", rich), market.card_rows("2026-12-12", "06", plain))

    def test_the_model_is_refitted_for_new_results_and_published_scores_stay(self):
        day = SATURDAYS[-1]
        with patch.object(market, "train", wraps=market.train) as fitted:
            race = card(day)
            self.assertEqual(market.attach(self.db, {day: {"06": [race]}}, {}), (1, 0))
            self.assertEqual(race["mk_to"], SATURDAYS[-2])
            scores = [h["mk"] for h in race["horses"]]
            self.assertAlmostEqual(sum(scores), 0, places=3)
            market.attach(self.db, {day: {"06": [card(day)]}}, {})
            self.assertEqual(fitted.call_count, 1, "nothing was added to the history")

            add_day(self.db, day)
            published = {(day, race["rid"]): race}
            again, changed = card(day), card(day, [30, *range(1, 8)])
            self.assertEqual(market.attach(self.db, {day: {"06": [again]}}, published), (0, 1))
            self.assertEqual(again, race, "the day is learned now, so its score must be the one from before")
            self.assertEqual(market.attach(self.db, {day: {"06": [changed]}}, published), (0, 0))
            self.assertNotIn("mk", changed["horses"][1], "a score of another field was kept")
            self.assertEqual(fitted.call_count, 2)


class MixtureTest(unittest.TestCase):
    def test_the_page_mixes_like_the_checked_formula(self):
        rng = np.random.default_rng(1)
        cases = [{"scores": rng.normal(size=n).tolist(), "shares": rng.dirichlet(np.ones(n)).tolist(), "minutes": m}
                 for n, m in ((5, 0), (8, 4.2), (16, 61), (18, 600.5), (18, 5000))]
        cases.append({"scores": [.3, -.1, -.2], "shares": None, "minutes": None})
        code = """import fs from "node:fs"; import { blendWin } from "./jra/market-blend.mjs";
          const cases = JSON.parse(fs.readFileSync(0, "utf8"));
          console.log(JSON.stringify(cases.map(c => blendWin(c.scores, c.shares, c.minutes))));"""
        out = subprocess.check_output(["node", "--input-type=module", "-e", code], input=json.dumps(cases).encode(), cwd=ROOT)
        for case, page in zip(cases, json.loads(out), strict=True):
            self.assertLess(np.abs(market.blend(**case) - page).max(), 1e-9)


if __name__ == "__main__":
    unittest.main()
