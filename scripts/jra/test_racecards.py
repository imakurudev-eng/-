import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/jra"), str(ROOT / "scripts")]
import fetch_jra as jra

SAT, SUN = "2026-12-26", "2026-12-27"
RACES = (1, 2, 11)
PROFILE = """<a href="#" onclick="return doAction('/JRADB/accessK.html','pw04kmk001170/3A');">横山 武史</a>"""


def rid(day, venue, rno):
    return f"2026{venue}05{day[-2:]}{rno:02d}"


def link(kind, day, venue, rno):
    return f"pw01{kind}01{venue}202605{day[-2:]}{rno:02d}{day.replace('-', '')}/4F"


def header(clock, weather, going):
    shown = (f'<li class="weather"><span class="txt">{weather}</span></li>'
             f'<li class="turf"><span class="txt">{going}</span></li>') if weather else ""
    hour, minute = clock.split(":")
    return (f'<div class="race_header"><div class="cell time">発走時刻：{hour}時{minute}分</div>{shown}'
            '<div class="cell category">3歳</div><div class="cell course">2,000メートル（芝・右）</div></div>')


class Official:
    """The JRA pages of two days at two venues, with three races each."""

    def __init__(self):
        self.cards = {(day, venue, rno): {"clock": f"{9 + i}:50", "drawn": True, "up": True, "weather": "晴",
                                          "going": "良", "career": "1.0.0.2", "jockey": "", "odds": None, "result": None}
                      for day in (SAT, SUN) for venue in ("06", "09") for i, rno in enumerate(RACES)}
        self.asked = []

    def select(self, day=None, venue=None, rno=None):
        return [card for key, card in self.cards.items()
                if all(want in (None, have) for want, have in zip((day, venue, rno), key))]

    def request(self, path, cname=None, **_):
        self.asked.append(cname)
        if cname in ("pw01dli00/F3", "pw01sli00/AF"):
            kind = "drl" if "dli" in cname else "srl"
            return " ".join(f"pw01{kind}01{venue}202605{day[-2:]}{day.replace('-', '')}/4F"
                            for day in (SAT, SUN) for venue in ("06", "09"))
        for (day, venue, rno), card in self.cards.items():
            meeting = f"01{venue}202605{day[-2:]}{day.replace('-', '')}/4F"
            if cname == "pw01drl" + meeting:
                return " ".join(link("dde", day, venue, n) for n in RACES)
            if cname == "pw01srl" + meeting:
                return " ".join(link("sde", day, venue, n) for n in RACES if self.cards[day, venue, n]["result"])
            if cname == link("dde", day, venue, rno):
                return self.card(card) if card["up"] else None
            if cname == link("sde", day, venue, rno):
                return self.result(card)
        return None

    def horse(self, u, extra=""):
        return (f'<td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud00{2023100000 + u}/4F">馬{u}</a>'
                f'{extra}</td>')

    def card(self, card):
        rows = "".join(
            f'<tr><td class="waku"><img src="/waku/{u}.png"></td><td class="num">{u if card["drawn"] else ""}</td>'
            + self.horse(u, (f'<div class="cell result">({card["career"]})</div>' if card["career"] else "")
                         + (f'<div class="odds_line"><strong>{card["odds"]}</strong></div>' if card["odds"] else ""))
            + f'<td class="jockey"><p class="age">牡3/鹿毛</p>{card["jockey"]}</td></tr>' for u in range(1, 6))
        return header(card["clock"], card["weather"], card["going"]) + f"<table><tbody>{rows}</tbody></table>"

    def result(self, card):
        weather, going = card["result"]
        rows = "".join(
            f'<tr><td class="place">{u}</td><td class="waku"><img src="/waku/{u}.png"></td><td class="num">{u}</td>'
            + self.horse(u) + f'<td class="time">2:0{u}.0</td></tr>' for u in range(1, 6))
        payout = ('<div class="refund_area"><dl><dt>3連単</dt><dd><div class="line"><div class="num">1-2-3</div>'
                  '<div class="yen">1,230円</div><div class="pop">4番人気</div></div></dd></dl></div></section>')
        return header(card["clock"], weather, going) + f"<table><tbody>{rows}</tbody></table>{payout}"


class NameTests(unittest.TestCase):
    """People from outside JRA have no profile page, so no link carries their name."""

    def read(self, *cells):
        rows = "".join(
            f'<tr><td class="num">{u}</td>{Official().horse(u)}<td class="jockey"><p class="age">牡3/鹿毛</p>'
            f'<p class="weight">57.0kg</p>{cell}</td></tr>' for u, cell in enumerate(cells, 1))
        page = header("15:40", "", "") + f"<table><tbody>{rows}</tbody></table>"
        entries = jra.parse_jra_denma(link("dde", SAT, "06", 11), page)[1]
        return [(e["jockey_id"], e["jockey_name"], e["allowance"]) for e in entries]

    def test_a_jockey_without_a_jra_profile_keeps_the_name(self):
        self.assertEqual(self.read(
            f'<p class="jockey">{PROFILE}</p>', '<p class="jockey">吉原　寛人</p>', '<p class="jockey">Ｃ．スミヨン</p>',
            '<div class="jockey"><span>▲</span>矢野 貴之</div>', "渡辺 竜也（笠松）",
        ), [("01170", "横山 武史", 0), ("", "吉原 寛人", 0), ("", "C.スミヨン", 0), ("", "矢野 貴之", 3), ("", "渡辺 竜也", 0)])

    def test_other_text_is_not_taken_for_a_jockey(self):
        with patch.object(jra, "print", create=True) as out:
            self.assertEqual(self.read("", '<p class="jockey">未定</p>', "レーティング 98 105"), [("", "", 0)] * 3)
        self.assertEqual(out.call_count, 2)  # An empty cell needs no notice.

    def test_a_trainer_without_a_jra_profile_keeps_the_name(self):
        profile = "<a href=\"#\" onclick=\"return doAction('/JRADB/accessC.html','pw05cmk001074/D0');\">奥平 雅士</a>"
        cells = {f'<p class="trainer">{profile}<span class="division">(美浦)</span></p>': ("01074", "奥平 雅士", "美浦"),
                 '<p class="trainer">笹野　博司<span class="division">(本会外)</span></p>': ("", "笹野 博司", "本会外"),
                 '<p><span>Ａ．オブライエン</span> <span class="division">(本会外)</span></p>': ("", "A.オブライエン", "本会外"),
                 '<p>J&amp;T ゴスデン <span class="division">(本会外)</span></p>': ("", "J&T ゴスデン", "本会外"),
                 '<p>J&amp;T.ゴスデン <span class="division">(本会外)</span></p>': ("", "J&T.ゴスデン", "本会外"),
                 '<p>C.デ・スーザ <span class="division">(本会外)</span></p>': ("", "C.デ・スーザ", "本会外"),
                 '<p class="owner">吉田 勝己</p><p><span class="division">(本会外)</span></p>': ("", "", "本会外")}
        rows = "".join(f'<tr><td class="num">{u}</td>{Official().horse(u, cell)}<td class="jockey"></td></tr>'
                       for u, cell in enumerate(cells, 1))
        page = header("15:40", "", "") + f"<table><tbody>{rows}</tbody></table>"
        entries = jra.parse_jra_denma(link("dde", SAT, "06", 11), page)[1]
        self.assertEqual([(e["trainer_id"], e["trainer_name"], e["stable"]) for e in entries], list(cells.values()))


class RacecardPublicationTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.args = SimpleNamespace(db=folder / "history.sqlite", output=folder / "today.json",
                                    workers=1, pause=0, keep_existing=True)
        jra.init_db(self.args.db).close()
        self.last_week = {"updated_at": "2026-12-23 11:33 JST", "dates": ["2026-12-20"], "days": {
            "2026-12-20": {"06": [{"rid": "202606050611", "rno": 11, "time": "15:40"}]}}}
        self.args.output.write_text(json.dumps(self.last_week))
        self.site = Official()
        self.summary = self.enterContext(patch.object(jra, "job_summary"))
        self.enterContext(patch.object(jra, "print", create=True))
        self.enterContext(patch.object(jra, "jra_request", side_effect=self.site.request))
        self.enterContext(patch.object(jra, "fetch_baba_info", return_value={}))
        # The features take the career text of the card as it is.
        snapshots = lambda *a, **k: (lambda entry, hdr: {"career": entry["career"], "jockey": entry["jockey_name"]},
                                     lambda hdr: [0.0] * 5)
        self.market = MagicMock(return_value=(0, 0))
        self.enterContext(patch.dict(sys.modules, {"train_jra": SimpleNamespace(build_latest_snapshots=snapshots),
                                                   "market_prior": SimpleNamespace(attach=self.market)}))

    def run_at(self, moment):
        now = datetime.fromisoformat(moment + "+09:00")
        with patch.object(jra, "datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz=None: now.astimezone(tz or timezone.utc)
            self.site.asked.clear()
            jra.refresh_racecard(self.args)
        return json.loads(self.args.output.read_bytes())

    def race(self, published, day, venue, rno):
        return next(r for r in published["days"][day][venue] if r["rno"] == rno)

    def count(self, published):
        return {day: {venue: [r["rno"] for r in races] for venue, races in venues.items()}
                for day, venues in published["days"].items()}

    def observed(self):
        with closing(sqlite3.connect(self.args.db)) as db:
            return db.execute("SELECT COUNT(*) FROM pre_race_snapshot_observations WHERE source='jra_denma'").fetchone()[0]

    def test_saturday_is_published_while_sunday_waits_for_its_draw(self):
        for card in self.site.select(day=SUN):
            card["drawn"] = False
        self.site.cards[SUN, "06", 11]["drawn"] = True  # The post positions of a G1 are drawn earlier.
        data = self.run_at("2026-12-25T10:31:00")
        self.assertEqual(self.count(data), {SAT: {"06": [1, 2, 11], "09": [1, 2, 11]}, SUN: {"06": [11]}})
        self.assertEqual(data["dates"], [SAT, SUN])
        self.assertEqual(data["default_date"], SAT)
        self.assertEqual(data["waiting"], {SUN: 5})
        waiting = link("dde", SUN, "09", 1)
        self.assertEqual(self.site.asked.count(waiting), 1, "a card without a draw is not requested twice")

        for card in self.site.select():
            card["drawn"] = True
        data = self.run_at("2026-12-26T10:24:00")
        self.assertEqual(self.count(data), {day: {"06": [1, 2, 11], "09": [1, 2, 11]} for day in (SAT, SUN)})
        self.assertNotIn("waiting", data)

    def test_one_early_card_does_not_replace_the_last_meetings(self):
        for card in self.site.select():
            card["drawn"] = False
        self.run_at("2026-12-25T01:39:00")
        self.assertEqual(json.loads(self.args.output.read_bytes()), self.last_week)
        self.site.cards[SUN, "06", 11]["drawn"] = True
        self.run_at("2026-12-25T08:40:00")
        self.assertEqual(json.loads(self.args.output.read_bytes()), self.last_week)
        self.assertIn("Retrieved 1/12", self.summary.call_args.args[1])

    def test_an_unreadable_card_keeps_its_last_publication(self):
        before = self.run_at("2026-12-26T08:07:00")
        self.site.cards[SAT, "06", 2]["up"] = False
        for card in self.site.select():
            card["weather"] = "雨"
        data = self.run_at("2026-12-26T09:17:00")
        self.assertEqual(self.count(data), self.count(before))
        self.assertEqual(self.race(data, SAT, "06", 2), self.race(before, SAT, "06", 2))
        self.assertEqual(self.race(data, SAT, "06", 1)["wth"], "雨")
        self.assertNotIn("waiting", data)
        self.assertEqual(self.site.asked.count(link("dde", SAT, "06", 2)), 2, "a failed request is tried again")

    def test_mostly_old_cards_are_not_an_update(self):
        before = self.run_at("2026-12-26T08:07:00")
        for card in self.site.select(day=SUN) + self.site.select(day=SAT, venue="09"):
            card["up"] = False
        self.assertEqual(self.run_at("2026-12-26T09:17:00"), before)

    def test_a_finished_race_keeps_its_weather_going_and_careers(self):
        before = self.run_at("2026-12-26T08:07:00")
        self.assertEqual(self.observed(), 12)
        # After a race JRA clears the weather, the going and the career records from the card.
        for rno in (1, 2):
            self.site.cards[SAT, "06", rno].update(weather="", going="", career="")
        self.site.cards[SAT, "06", 1]["result"] = ("小雨", "不良")
        data = self.run_at("2026-12-26T11:05:00")
        finished, pending = (self.race(data, SAT, "06", rno) for rno in (1, 2))
        self.assertEqual((finished["wth"], finished["cond"]), ("小雨", "不良"), "the result page has the official pair")
        self.assertTrue(finished["result"])
        self.assertEqual((pending["wth"], pending["cond"]), ("晴", "良"), "without a result, the published pair stays")
        for race in (finished, pending):
            self.assertEqual({h["car"] for h in race["horses"]}, {"1.0.0.2"})
            self.assertEqual([h["snap"] for h in race["horses"]],
                             [h["snap"] for h in self.race(before, SAT, "06", 1)["horses"]])
        # Races 1 and 2 of both venues have started. Only the other eight cards are new pre-race observations.
        self.assertEqual(self.observed(), 12 + 8)
        # The pair lasts through later runs, also when the result page cannot be read.
        self.site.cards[SAT, "06", 1]["result"] = None
        again = self.race(self.run_at("2026-12-28T07:17:00"), SAT, "06", 1)
        self.assertEqual((again["wth"], again["cond"], again["result"]),
                         ("小雨", "不良", finished["result"]))
        self.assertEqual(self.observed(), 12 + 8)

    def test_the_features_do_not_see_a_jockey_without_a_jra_profile(self):
        self.site.cards[SAT, "06", 1]["jockey"] = '<p class="jockey">吉原　寛人</p>'
        self.site.cards[SAT, "06", 2]["jockey"] = f'<p class="jockey">{PROFILE}</p>'
        data = self.run_at("2026-12-25T10:31:00")
        seen = {rno: {(h["jid"], h["j"], h["snap"]["jockey"]) for h in self.race(data, SAT, "06", rno)["horses"]}
                for rno in (1, 2)}
        self.assertEqual(seen, {1: {("", "吉原 寛人", "")}, 2: {("01170", "横山 武史", "横山 武史")}})

    def test_the_market_scores_are_added_and_never_hold_back_the_cards(self):
        def attach(db, days, published):
            self.assertEqual(db, self.args.db)
            for race in days[SUN]["06"]:
                race["mk_to"] = SAT
            seen.append(sorted(day for day, _ in published))
            if len(seen) == 2:
                raise ValueError("no model")
            return 3, 0

        seen = []
        self.market.side_effect = attach
        data = self.run_at("2026-12-26T10:24:00")
        self.assertEqual([r.get("mk_to") for r in data["days"][SUN]["06"] + data["days"][SAT]["06"]], [SAT] * 3 + [None] * 3)
        again = self.run_at("2026-12-26T11:24:00")
        self.assertEqual(self.count(again), self.count(data))
        self.assertEqual(seen, [["2026-12-20"], [SAT] * 6 + [SUN] * 6])

    def test_the_time_of_the_odds_is_published_until_the_result(self):
        for card in self.site.select(day=SAT):
            card["odds"] = "2.4"
        self.site.cards[SAT, "06", 1]["result"] = ("晴", "良")
        data = self.run_at("2026-12-26T11:05:00")
        finished, waiting, unsold = (self.race(data, *key) for key in ((SAT, "06", 1), (SAT, "06", 2), (SUN, "06", 1)))
        self.assertEqual(waiting["odds_at"], waiting["fetched_at"])
        self.assertEqual(waiting["horses"][0]["odds"], 2.4)
        # A finished race would otherwise look new in every run, and be published again.
        self.assertNotIn("odds_at", finished)
        self.assertNotIn("odds_at", unsold)

    def test_a_card_without_weather_before_the_race_is_not_filled_in(self):
        self.run_at("2026-12-26T08:07:00")
        self.site.cards[SUN, "06", 1].update(weather="", going="")
        race = self.race(self.run_at("2026-12-26T09:17:00"), SUN, "06", 1)
        self.assertEqual((race["wth"], race["cond"]), ("", "良"))

    def test_per_date_causal_snapshots(self):
        data = self.run_at("2026-12-26T08:07:00")
        self.assertEqual(self.race(data, SAT, "06", 1)["history_before"], SAT)
        self.assertEqual(self.race(data, SUN, "06", 1)["history_before"], SUN)

    def test_past_runs_are_split_into_sidecar_and_preserved_across_updates(self):
        # Seed legacy inline runs in previous today_races.json to verify migration & stripping.
        first = self.run_at("2026-12-26T08:07:00")
        target = self.race(first, SAT, "06", 1)
        rid = target["rid"]
        self.assertTrue(all("runs" not in h for h in target["horses"]))
        sidecar = jra.runs_sidecar_path(self.args.output)
        self.assertTrue(sidecar.is_file())
        target["horses"][0]["runs"] = [
            {"d": "11-15", "v": "東京", "nm": "未勝利", "gr": "一般", "f": 2, "n": 16, "dist": 1600, "sf": "芝", "l3": 34.2, "mg": 0.1, "pop": 3}
        ]
        jra.write_json(self.args.output, first)
        sidecar.unlink()
        # Next run after race start strips inline runs and keeps migrated sidecar without unused mg/pop keys.
        second = self.run_at("2026-12-26T11:05:00")
        self.assertTrue(all("runs" not in h for h in self.race(second, SAT, "06", 1)["horses"]))
        runs_data = json.loads(sidecar.read_bytes())
        saved = runs_data["races"][rid][str(target["horses"][0]["u"])]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["v"], "東京")
        self.assertNotIn("mg", saved[0])
        self.assertNotIn("pop", saved[0])


if __name__ == "__main__":
    unittest.main()
