"""Tests for scripts/jra/place_bets.py: the same bets as the page, and one line for each settled day."""
from __future__ import annotations

import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import place_bets

ROOT = Path(__file__).resolve().parents[2]
DAY = "2026-12-27"


def make_day(seed=1, races=36):
    """An index and its racecards: the odds are rough on purpose, so that every race has some bets."""
    rng = random.Random(seed)
    feed, venues = {"date": DAY, "races": {}}, {"06": [], "09": []}
    for i in range(races):
        horses = sorted(rng.sample(range(1, 19), rng.choice((5, 7, 8, 12, 16, 18))))
        strength = [rng.random() ** 2 + 0.01 for _ in horses]
        win = [max(10, round(8 * sum(strength) / s)) for s in strength]
        low = [max(10, round(x * rng.uniform(0.15, 0.45))) for x in win]
        venue, rid = ("06", "09")[i % 2], f"2026{i:08d}"
        paid = 3 if len(horses) > 7 or i % 9 == 0 else 2
        feed["races"][rid] = {"venue": venue, "number": i % 12 + 1, "horses": horses, "start_time": "10:05", "deadline": "10:04",
                              "win_place": {"odds_updated": "10:00", "paid": paid, "win": win,
                                            "place": [x for a in low for x in (a, round(a * rng.uniform(1, 1.8)))]}}
        starters = horses[i % 2:]  # The first horse of every other race never starts.
        first = rng.sample(starters, 3)[:paid]
        result = {"starters": [[u, f"h{u}"] for u in starters],
                  "payouts": {"複勝": [{"c": str(u), "p": rng.randrange(100, 900, 10), "pop": 1} for u in first]}}
        venues[venue].append({"rid": rid, "horses": [{"u": u} for u in horses], "result": result})
    return feed, venues


class PlaceBetsTests(unittest.TestCase):
    def test_the_page_lists_and_settles_the_same_bets(self):
        feed, venues = make_day()
        rows = list(feed["races"].values())
        unread = {**rows[0], "win_place": {**rows[0]["win_place"], "win": [0] * len(rows[0]["horses"])}}
        code = """import fs from "node:fs"; import { placeBets, placeValues } from "./jra/place-bets.mjs";
          const { feed, venues, unread } = JSON.parse(fs.readFileSync(0, "utf8"));
          console.log(JSON.stringify({ values: Object.values(feed.races).map(placeValues), unread: placeValues(unread),
            board: placeBets(feed, venues) }));"""
        page = json.loads(subprocess.run(["node", "--input-type=module", "-e", code], cwd=ROOT, check=True, capture_output=True,
                                         input=json.dumps({"feed": feed, "venues": venues, "unread": unread}).encode()).stdout)
        listed = 0
        for row, theirs in zip(rows, page["values"], strict=True):
            for mine, other in zip(place_bets.place_values(row), theirs, strict=True):
                self.assertEqual([mine[k] for k in ("u", "win", "low", "high", "listed")], [other[k] for k in ("u", "win", "low", "high", "listed")])
                for key in ("chance", "value"):
                    self.assertLess(abs(mine[key] - other[key]), 1e-9)
                listed += mine["listed"]
        self.assertGreater(listed, 36)
        self.assertIsNone(place_bets.place_values(unread))
        self.assertIsNone(page["unread"])
        settled = place_bets.settle(feed, venues)
        self.assertEqual({k: settled[k] for k in ("bets", "hits", "paid")}, page["board"]["settled"])
        self.assertEqual((settled["day"], settled["races"]), (DAY, 36))
        self.assertGreater(listed, settled["bets"], "a horse that did not start is refunded")

    def test_only_races_with_odds_and_payouts_are_settled(self):
        feed, venues = make_day(2, 4)
        full = place_bets.settle(feed, venues)
        self.assertEqual(full["races"], 4)
        venues["06"][0]["result"] = None
        venues["09"][0]["result"]["payouts"] = {}
        self.assertEqual(place_bets.settle(feed, venues)["races"], 2)
        del feed["races"][venues["06"][1]["rid"]]["win_place"]
        self.assertEqual(place_bets.settle(feed, venues)["races"], 1)
        self.assertIsNone(place_bets.settle(feed, {}))

    def test_a_later_run_fills_a_day_and_never_shrinks_it(self):
        feed, venues = make_day(3, 6)
        program = {"days": {DAY: venues}}
        old = {"day": "2026-12-20", "races": 24, "bets": 9, "hits": 4, "paid": 900}
        last, venues["09"][-1]["result"] = venues["09"][-1]["result"], None
        record = place_bets.update({"days": [old]}, {DAY: feed}, program)
        self.assertEqual([(d["day"], d["races"]) for d in record["days"]], [("2026-12-20", 24), (DAY, 5)])
        venues["09"][-1]["result"] = last
        record = place_bets.update(record, {DAY: feed, "2026-12-20": feed}, program)
        self.assertEqual([(d["day"], d["races"]) for d in record["days"]], [("2026-12-20", 24), (DAY, 6)])
        # The racecards drop old days, and a run may miss some results.
        self.assertEqual(place_bets.update(record, {DAY: feed}, {"days": {}}), record)
        venues["06"][0]["result"] = None
        self.assertEqual(place_bets.update(record, {DAY: feed}, program), record)

    def test_past_days_come_from_the_history_of_the_odds_branch(self):
        first, venues = make_day(4, 3)
        second = {"date": "2026-12-28", "races": {}}

        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, patch.object(place_bets, "ROOT", Path(tmp, "repo")):
            repo = place_bets.ROOT
            subprocess.run(["git", "init", "-q", "-b", "jra-odds", str(repo)], check=True)
            for key, value in (("user.name", "test"), ("user.email", "test@example.com"), ("commit.gpgsign", "false")):
                git("config", key, value)
            git("commit", "-q", "--allow-empty", "-m", "seed")
            keys = list(first["races"])
            for feed, count in ((first, 1), (first, 3), (second, 0)):  # Each capture commits the index as it stands.
                races = {k: feed["races"][k] for k in keys[:count]}
                (repo / "odds.json").write_text(json.dumps({**feed, "races": races}), encoding="utf-8")
                git("add", "odds.json")
                git("commit", "-q", "-m", f"JRA T-3m 3連単 odds {feed['date']} ({count}R) [skip ci]")
            self.assertEqual(place_bets.saved_days("jra-odds"), {DAY: first, "2026-12-28": second})

            output, program = Path(tmp, "place_record.json"), Path(tmp, "today_races.json")
            output.write_text('{"days":[]}\n', encoding="utf-8")
            program.write_text(json.dumps({"days": {DAY: venues}}), encoding="utf-8")
            run = ["place_bets.py", "--branch", "jra-odds", "--output", str(output), "--program", str(program)]
            with patch.object(sys, "argv", run), patch("builtins.print") as log:
                place_bets.main()
                written = output.read_bytes()
                self.assertEqual(json.loads(written), {"days": [place_bets.settle(first, venues)]})
                output.touch()
                with patch.object(place_bets, "write_json") as write:
                    place_bets.main()
                write.assert_not_called()  # Nothing new, so nothing to publish.
            self.assertRegex(log.call_args.args[0], r"^割安な複勝: 1 days, \d+ bets, \d+ hits, return [\d.]+%$")


if __name__ == "__main__":
    unittest.main()
