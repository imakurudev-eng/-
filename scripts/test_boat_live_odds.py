"""Unit tests for BOAT RACE T-4min official 3連単 & 2連複 odds collector."""
from datetime import datetime, timedelta
import gzip
import http.server
import itertools
import json
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import boat_live_odds
import boat_site_exhibition
import data_branch
from boat_live_odds import (
    ORDERS,
    QUINELLA_ORDERS,
    build_race_cards,
    capture_due_races,
    deadline_dt,
    due_for_capture,
    names_match,
    next_wait_seconds,
    parse_odds2f,
    parse_odds3t,
    sync_shifted_deadlines,
)
from official import JST


def _sample_odds_html(
    *,
    names=("岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力良", "田頭虎親", "廣瀬真也"),
    deadline="08:35",
    updated="8:32",
    scratched_frame=None,
    closed=False,
    stabilizer=False,
    distance=1800,
):
    head = (
        '<thead><tr><th>レース</th>'
        + "".join(f"<th>{i}R</th>" for i in range(1, 13))
        + "".join(f'<th>{i}</th><th colspan="2">{names[i - 1]}</th>' for i in range(1, 7))
        + "</tr></thead>"
    )
    # Build the exact 20x6 layout of boatrace.jp odds3t.
    blocks = {
        first: [s for s in range(1, 7) if s != first]
        for first in range(1, 7)
    }
    rows_html = []
    for b_idx in range(5):
        for k_idx in range(4):
            cells = []
            for first in range(1, 7):
                second = blocks[first][b_idx]
                thirds = [t for t in range(1, 7) if t not in (first, second)]
                third = thirds[k_idx]
                if scratched_frame in (first, second, third):
                    val = "欠場"
                elif (first, second, third) == (6, 5, 4):
                    val = "1,234.5"
                elif (first, second, third) == (6, 4, 5):
                    val = "0.0"
                else:
                    val = f"{first * 10 + second + third / 10:.1f}"
                if k_idx == 0:
                    cells.append(f'<td rowspan="4">{second}</td><td>{third}</td><td class="oddsPoint">{val}</td>')
                else:
                    cells.append(f'<td>{third}</td><td class="oddsPoint">{val}</td>')
            rows_html.append("<tr>" + "".join(cells) + "</tr>")
    dl_bar = (
        f'<tr><td>締切予定時刻</td><td class="is-activeColor1">{deadline}</td>'
        + "".join("<td>09:00</td>" for _ in range(11))
        + "</tr>"
    )
    upd_tag = (
        "<p>締切時オッズ</p>"
        if closed
        else f'<p class="tab4_refreshText"> オッズ更新時間 {updated} </p>'
    )
    dist_html = f"<span>{distance}m</span>" if distance != 1800 else f"{distance}m"
    hdr_tag = f'<h3 class="title16_titleDetail__add2020">予選 {dist_html}</h3>'
    stab_tag = '<span class="label2 is-type1">安定板使用</span>' if stabilizer else ""
    return f"<html><body>{hdr_tag}{stab_tag}{upd_tag}<table>{dl_bar}</table><table>{head}<tbody class=\"is-p3-0\">{''.join(rows_html)}</tbody></table></body></html>"


class BoatLiveOddsTest(unittest.TestCase):
    def test_parse_all_120_trifectas_commas_zeros_and_scratches(self):
        html = _sample_odds_html()
        parsed = parse_odds3t(html)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["deadline"], "08:35")
        self.assertEqual(parsed["odds_updated"], "08:32")
        self.assertFalse(parsed["closed"])
        self.assertEqual(parsed["scratched"], [])
        self.assertFalse(parsed["stabilizer"])
        self.assertEqual(parsed["distance"], 1800)
        self.assertEqual(len(parsed["trifecta"]), 120)
        self.assertEqual(parsed["trifecta"][ORDERS.index((1, 2, 3))], 12.3)
        self.assertEqual(parsed["trifecta"][ORDERS.index((6, 5, 4))], 1234.5)
        self.assertIsNone(parsed["trifecta"][ORDERS.index((6, 4, 5))])  # 0.0 -> None

        html_scr = _sample_odds_html(scratched_frame=4)
        parsed_scr = parse_odds3t(html_scr)
        self.assertEqual(parsed_scr["scratched"], [4])
        self.assertEqual(sum(v is not None for v in parsed_scr["trifecta"]), 60)

    def test_parse_and_capture_stabilizer_and_shortened_distance(self):
        parsed_stab = parse_odds3t(_sample_odds_html(stabilizer=True, distance=1800))
        self.assertTrue(parsed_stab["stabilizer"])
        self.assertEqual(parsed_stab["distance"], 1800)

        parsed_short = parse_odds3t(_sample_odds_html(stabilizer=True, distance=1200))
        self.assertTrue(parsed_short["stabilizer"])
        self.assertEqual(parsed_short["distance"], 1200)

        day = "2027-01-02"
        names = ["岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力", "田頭虎親", "廣瀬真也"]
        program = {"date": day, "venues": {"24": [
            [1, "08:35", "予選", [[i, 4000 + i, n] for i, n in enumerate(names, 1)]],
            [2, "08:35", "予選", [[i, 4000 + i, n] for i, n in enumerate(names, 1)]],
        ]}}
        cards = build_race_cards(program, day)
        feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        t_capture = datetime.fromisoformat(f"{day}T08:31:05+09:00")
        def fetch(url):
            if "odds2tf" in url:
                return None
            if "rno=2&" in url:
                return _sample_odds_html(deadline="08:35", updated="8:31", stabilizer=True, distance=1200)
            return _sample_odds_html(deadline="08:35", updated="8:31", stabilizer=False, distance=1800)
        count = capture_due_races(day, cards, feed, now_fn=lambda: t_capture, fetcher=fetch, pause=0)
        self.assertEqual(count, 2)
        self.assertNotIn("stabilizer", feed["races"]["24-1"])
        self.assertNotIn("distance", feed["races"]["24-1"])
        self.assertTrue(feed["races"]["24-2"]["stabilizer"])
        self.assertEqual(feed["races"]["24-2"]["distance"], 1200)

    def test_names_match_allows_bcard_4char_truncation_and_rejects_mismatch(self):
        boats = [
            [1, 3801, "岩崎正哉"],
            [2, 4002, "淺香文武"],
            [3, 4003, "浅見宗孝"],
            [4, 4004, "黄金井力"],  # 4-char B-card truncation of 黄金井力良
            [5, 4005, "田頭虎親"],
            [6, 4006, "廣瀬真也"],
        ]
        parsed = parse_odds3t(_sample_odds_html())
        self.assertTrue(names_match(boats, parsed["names"]))
        wrong = list(parsed["names"])
        wrong[0] = "峰竜太"
        self.assertFalse(names_match(boats, wrong))

    def test_t_minus_4_window_and_postponement_recapture(self):
        day = "2026-12-22"
        dl = deadline_dt(day, "08:35")
        # T-5m: too early (300s > 270s)
        self.assertFalse(due_for_capture(dl, datetime.fromisoformat("2026-12-22T08:30:00+09:00"), None, "08:35"))
        # T-4m00s: due (240s <= 270s)
        self.assertTrue(due_for_capture(dl, datetime.fromisoformat("2026-12-22T08:31:00+09:00"), None, "08:35"))
        # T-0m10s: too late / post-close guard
        self.assertFalse(due_for_capture(dl, datetime.fromisoformat("2026-12-22T08:34:50+09:00"), None, "08:35"))

        program = {
            "date": day,
            "venues": {
                "23": [[1, "08:35", "一般", [[i, 4000 + i, n] for i, n in enumerate(
                    ["岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力", "田頭虎親", "廣瀬真也"], 1
                )]]],
            },
        }
        cards = build_race_cards(program, day)
        feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        t_capture = datetime.fromisoformat("2026-12-22T08:31:05+09:00")
        count = capture_due_races(
            day, cards, feed,
            now_fn=lambda: t_capture,
            fetcher=lambda _u: _sample_odds_html(deadline="08:35", updated="8:31"),
            pause=0,
        )
        self.assertEqual(count, 1)
        row = feed["races"]["23-1"]
        self.assertEqual(row["deadline"], "08:35")
        self.assertEqual(row["odds_updated"], "08:31")
        self.assertEqual(len(row["trifecta"]), 120)
        # Same race at T-3m30s should not re-fetch
        self.assertFalse(due_for_capture(dl, datetime.fromisoformat("2026-12-22T08:31:30+09:00"), row, "08:35"))
        self.assertIsNone(next_wait_seconds(day, cards, feed, datetime.fromisoformat("2026-12-22T08:31:30+09:00")))

        # Postponement case: at 08:31 official page reports shifted deadline 08:45 -> lead 835s (>270s), so watcher re-captures at 08:41!
        cards2 = build_race_cards(program, day)
        feed2 = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        capture_due_races(
            day, cards2, feed2,
            now_fn=lambda: t_capture,
            fetcher=lambda _u: _sample_odds_html(deadline="08:45", updated="8:31"),
            pause=0,
        )
        self.assertEqual(cards2[0]["deadline"], "08:45")
        self.assertTrue(
            due_for_capture(
                deadline_dt(day, "08:45"),
                datetime.fromisoformat("2026-12-22T08:41:00+09:00"),
                feed2["races"]["23-1"],
                "08:45",
            )
        )

    def test_earlier_official_deadline_is_captured_once(self):
        # 2026-12-23 唐津2R: program 09:01, official page 09:00. It was fetched every 20 seconds until T-15s.
        day = "2026-12-22"
        names = ["岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力", "田頭虎親", "廣瀬真也"]
        program = {"date": day, "venues": {"23": [[1, "08:36", "一般", [[i, 4000 + i, n] for i, n in enumerate(names, 1)]]]}}
        cards = build_race_cards(program, day)
        feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        counts = []
        for clock in ("08:32:10", "08:32:30", "08:33:30"):
            now = datetime.fromisoformat(f"{day}T{clock}+09:00")
            counts.append(capture_due_races(
                day, cards, feed, now_fn=lambda: now,
                fetcher=lambda _u: _sample_odds_html(deadline="08:35", updated="8:31"), pause=0,
            ))
            self.assertIsNone(next_wait_seconds(day, cards, feed, now))
        self.assertEqual(counts, [1, 0, 0])
        self.assertEqual(feed["races"]["23-1"]["deadline"], "08:35")
        self.assertEqual(feed["races"]["23-1"]["lead_sec"], 170)

    def test_rejects_closed_odds_page(self):
        day = "2026-12-22"
        program = {
            "date": day,
            "venues": {
                "23": [[1, "08:35", "一般", [[i, 4000 + i, n] for i, n in enumerate(
                    ["岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力", "田頭虎親", "廣瀬真也"], 1
                )]]],
            },
        }
        cards = build_race_cards(program, day)
        feed = {"date": day, "updated_at": None, "target_lead_sec": 180, "races": {}}
        t_capture = datetime.fromisoformat("2026-12-22T08:32:05+09:00")
        failures = {}
        count = capture_due_races(
            day, cards, feed,
            now_fn=lambda: t_capture,
            fetcher=lambda _u: _sample_odds_html(closed=True),
            pause=0,
            failures=failures,
        )
        self.assertEqual(count, 0)
        self.assertEqual(feed["races"], {})
        # A closed page before the deadline is a failed attempt like any other, so the watcher does not re-fetch it in a spin loop.
        self.assertEqual(next_wait_seconds(day, cards, feed, t_capture, failures), 45)
        capture_due_races(day, cards, feed, now_fn=lambda: t_capture + timedelta(seconds=45), pause=0, failures=failures,
                          fetcher=lambda _u: _sample_odds_html(deadline="08:32", closed=True))
        self.assertIsNone(next_wait_seconds(day, cards, feed, t_capture + timedelta(seconds=90), failures))

    def test_a_race_put_back_twice_is_captured_before_its_last_deadline(self):
        """宮島 7R on 2026-12-26: at the second delay the page showed the last odds as final, and the race was given up."""
        day = "2026-12-26"
        names = ["岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力", "田頭虎親", "廣瀬真也"]
        cards = build_race_cards({"date": day, "venues": {"17": [[7, "12:55", "一般", [[i, 4000 + i, n] for i, n in enumerate(names, 1)]]]}}, day)
        feed, failures = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}, {}
        for clock, page, deadline, lead, wait in (
                ("12:51:09", {"deadline": "13:17"}, "13:17", 1551, 1311), ("13:12:48", {"deadline": "13:35", "closed": True}, "13:17", 1551, 1092),
                ("13:31:00", {"deadline": "13:35"}, "13:35", 240, None)):
            now = datetime.fromisoformat(f"{day}T{clock}+09:00")
            capture_due_races(day, cards, feed, now_fn=lambda: now, fetcher=lambda _u: _sample_odds_html(**page), pause=0, failures=failures)
            row = feed["races"]["17-7"]
            self.assertEqual((row["deadline"], row["lead_sec"], next_wait_seconds(day, cards, feed, now, failures)), (deadline, lead, wait))

    def test_failure_backoff_prevents_spin_loop(self):
        day = "2026-12-22"
        program = {
            "date": day,
            "venues": {
                "23": [[1, "08:35", "一般", [[i, 4000 + i, n] for i, n in enumerate(
                    ["岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力", "田頭虎親", "廣瀬真也"], 1
                )]]],
            },
        }
        cards = build_race_cards(program, day)
        feed = {"date": day, "updated_at": None, "target_lead_sec": 180, "races": {}}
        failures = {}
        calls = 0

        def failing_fetch(_u):
            nonlocal calls
            calls += 1
            return None

        def attempt(clock):
            now = datetime.fromisoformat(f"2026-12-22T{clock}+09:00")
            capture_due_races(day, cards, feed, now_fn=lambda: now, fetcher=failing_fetch, pause=0, failures=failures)
            return next_wait_seconds(day, cards, feed, now, failures)

        # Five attempts, 45 seconds apart, cover T-240s to T-60s.
        self.assertAlmostEqual(attempt("08:31:00"), 45.0, delta=0.5)
        self.assertEqual(calls, 1)
        self.assertAlmostEqual(attempt("08:31:44"), 1.0, delta=0.5)
        self.assertEqual(calls, 1)  # Still cooling down.
        for number, clock in enumerate(("08:31:45", "08:32:30", "08:33:15"), 2):
            self.assertAlmostEqual(attempt(clock), 45.0, delta=0.5)
            self.assertEqual(calls, number)
        self.assertIsNone(attempt("08:34:00"))  # The fifth failure drops the race from the queue.
        self.assertEqual(calls, 5)
        self.assertIsNone(attempt("08:34:45"))
        self.assertEqual(calls, 5)

    def test_outage_of_two_minutes_does_not_lose_the_race(self):
        day = "2026-12-22"
        names = ["岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力", "田頭虎親", "廣瀬真也"]
        program = {"date": day, "venues": {"23": [[1, "08:35", "一般", [[i, 4000 + i, n] for i, n in enumerate(names, 1)]]]}}
        cards = build_race_cards(program, day)
        feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        failures = {}
        for clock, page in (("08:31:00", None), ("08:31:45", None), ("08:32:30", None), ("08:33:15", _sample_odds_html())):
            now = datetime.fromisoformat(f"{day}T{clock}+09:00")
            capture_due_races(day, cards, feed, now_fn=lambda: now, fetcher=lambda _u: page, pause=0, failures=failures)
        self.assertEqual(feed["races"]["23-1"]["lead_sec"], 105)

    def test_parse_odds2f_handles_15_pairs_commas_zeros_and_scratches(self):
        names = ("岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力良", "田頭虎親", "廣瀬真也")
        html = _sample_odds2tf_html(names=names, updated="12:24")
        parsed = parse_odds2f(html)
        self.assertIsNotNone(parsed)
        self.assertEqual(len(parsed["quinella"]), 15)
        self.assertEqual(parsed["odds_updated"], "12:24")
        self.assertFalse(parsed["closed"])
        self.assertEqual(parsed["scratched"], [])
        self.assertEqual(parsed["names"][0], "岩崎正哉")
        # Pair (1, 2) -> index 0 -> 1,002.5 -> 1002.5
        self.assertEqual(parsed["quinella"][0], 1002.5)
        # Pair (5, 6) -> index 14 -> 0.0 -> None
        self.assertIsNone(parsed["quinella"][14])
        # Pair (1, 3) -> index 1 -> 13.0
        self.assertEqual(parsed["quinella"][1], 13.0)

        # Scratched boat 4 marks frame 4 and clears all 5 pairs containing 4
        parsed_scr = parse_odds2f(_sample_odds2tf_html(names=names, scratched_frame=4))
        self.assertEqual(parsed_scr["scratched"], [4])
        for idx, (a, b) in enumerate(QUINELLA_ORDERS):
            if 4 in (a, b):
                self.assertIsNone(parsed_scr["quinella"][idx])
            elif (a, b) != (5, 6):
                self.assertIsNotNone(parsed_scr["quinella"][idx])

    def test_capture_includes_quinella_and_syncs_shifted_deadlines(self):
        day = "2026-12-22"
        program = {
            "date": day,
            "venues": {
                "23": [[1, "08:35", "一般", [[i, 4000 + i, n] for i, n in enumerate(
                    ["岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力", "田頭虎親", "廣瀬真也"], 1
                )]]],
            },
        }
        cards = build_race_cards(program, day)
        feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        t_capture = datetime.fromisoformat("2026-12-22T08:31:05+09:00")

        def dual_fetch(url):
            if "odds2tf" in url:
                return _sample_odds2tf_html(updated="8:31")
            return _sample_odds_html(deadline="08:35", updated="8:31")

        count = capture_due_races(day, cards, feed, now_fn=lambda: t_capture, fetcher=dual_fetch, pause=0)
        self.assertEqual(count, 1)
        row = feed["races"]["23-1"]
        self.assertEqual(len(row["trifecta"]), 120)
        self.assertEqual(len(row["quinella"]), 15)
        self.assertEqual(row["quinella"][0], 1002.5)

        # Delayed deadline persisted in feed is restored on fresh card build (window1 -> window2 handoff)
        fresh_cards = build_race_cards(program, day)
        self.assertEqual(fresh_cards[0]["deadline"], "08:35")
        delayed_feed = {"date": day, "races": {"23-1": {"deadline": "08:50", "lead_sec": 900}}}
        sync_shifted_deadlines(day, fresh_cards, delayed_feed)
        self.assertEqual(fresh_cards[0]["deadline"], "08:50")

    def test_advanced_deadline_is_kept_by_the_next_window(self):
        day = "2026-12-22"
        boats = [[i, 4000 + i, f"選手{i}"] for i in range(1, 7)]
        cards = build_race_cards({"date": day, "venues": {"23": [[1, "08:36", "一般", boats], [2, "09:06", "一般", boats]]}}, day)
        feed = {"date": day, "races": {"23-1": {"deadline": "08:35", "lead_sec": 170}, "23-2": {"deadline": "09:06"}}}
        sync_shifted_deadlines(day, cards, feed)
        self.assertEqual([card["deadline"] for card in cards], ["08:35", "09:06"])
        # Captured for that deadline already, so the next window does not fetch it again.
        now = datetime.fromisoformat(f"{day}T08:32:20+09:00")
        self.assertFalse(due_for_capture(deadline_dt(day, "08:35"), now, feed["races"]["23-1"], cards[0]["deadline"]))


def _sample_odds2tf_html(
    *,
    names=("岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力良", "田頭虎親", "廣瀬真也"),
    updated="12:24",
    scratched_frame=None,
    closed=False,
):
    head = "<thead><tr>" + "".join(
        f'<th class="is-boatColor{i}">{i}</th><th class="is-boatColor{i} is-borderLeftNone">{names[i - 1]}</th>'
        for i in range(1, 7)
    ) + "</tr></thead>"
    # Table 0: 2連単 (5 rows x 12 tds)
    t2t_rows = []
    for ri in range(5):
        cells = []
        for col in range(6):
            first = col + 1
            others = [x for x in range(1, 7) if x != first]
            cells.append(f"<td>{others[ri]}</td><td class='oddsPoint'>10.0</td>")
        t2t_rows.append("<tr>" + "".join(cells) + "</tr>")
    # Table 1: 2連複 (lower-triangular 5 rows x 12 tds)
    t2f_rows = []
    for ri in range(5):
        sec = ri + 2
        cells = []
        for col in range(6):
            first = col + 1
            if col <= ri:
                if scratched_frame and scratched_frame in (first, sec):
                    tok = "欠場"
                elif (first, sec) == (1, 2):
                    tok = "1,002.5"
                elif (first, sec) == (5, 6):
                    tok = "0.0"
                else:
                    tok = f"{first * 10 + sec:.1f}"
                cells.append(f"<td>{sec}</td><td class='oddsPoint'>{tok}</td>")
            else:
                cells.append('<td class="is-disabled">&nbsp;</td><td class="is-disabled">&nbsp;</td>')
        t2f_rows.append("<tr>" + "".join(cells) + "</tr>")
    upd = "締切時オッズ" if closed else f"オッズ更新時間 {updated}"
    return (
        f"<html><body><p>{upd}</p>"
        f"<table>{head}<tbody class=\"is-p3-0\">{''.join(t2t_rows)}</tbody></table>"
        f"<table>{head}<tbody class=\"is-p3-0\">{''.join(t2f_rows)}</tbody></table>"
        "</body></html>"
    )


class TruncatedReply(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "1000")
        self.end_headers()
        self.wfile.write(b"cut")

    def log_message(self, *_):
        pass


class FetchFailureTest(unittest.TestCase):
    def test_reply_cut_short_does_not_stop_the_watch(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), TruncatedReply)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with patch("boat_live_odds.time.sleep"), patch("builtins.print"):
                page, _ = boat_live_odds._fetch_page(f"http://127.0.0.1:{server.server_port}/", "odds3t 02-10")
        finally:
            server.shutdown()
            server.server_close()
        self.assertIsNone(page)


class SiteExhibitionTrialTest(unittest.TestCase):
    """The daily look at the venues' own exhibition times."""
    DAY = "2026-12-31"
    @staticmethod
    def page(url, race=None):
        """A venue's page. Every race has its own numbers."""
        race = race or int(re.search(r"race=(\d+)", url)[1])
        return 200, "<table><tr><th>まわり足</th></tr>" + "".join(
            f"<tr><td>{i}</td><td>選手</td><td>36.{i}0</td><td>5.{i}0</td><td>7.{race:02d}</td></tr>" for i in range(1, 7)) + "</table>"

    def run_day(self, venues, answer, saved=None, races=12, every=30):
        """Step through a day whose races start at 10:00. answer(url, lead) -> (status, html)"""
        self.clock, self.asked = datetime.fromisoformat(f"{self.DAY}T09:00:00+09:00"), []
        cards = [{"key": f"{v}-{n}", "venue": v, "number": n, "deadline": f"{10 + (n - 1) // 2}:{30 * ((n - 1) % 2):02d}"}
                 for v in venues for n in range(1, races + 1)]

        def read(url):
            self.asked.append(url)
            return answer(url)

        trial = boat_site_exhibition.Trial(self.DAY, saved, read=read, now=lambda: self.clock, sleep=lambda s: None)
        with patch("builtins.print"):
            while self.clock.hour < 17:
                trial.step(cards)
                self.clock += timedelta(seconds=every)
        return trial.record

    def test_a_race_is_read_once_seven_minutes_before_its_deadline(self):
        record = self.run_day(["19"], self.page)
        self.assertEqual((record["requests"], len(record["races"])), (12, 12))
        for row in record["races"].values():
            self.assertEqual([r["lead_sec"] for r in row["readings"]], [420])
            self.assertEqual(row["readings"][0]["values"][0], [36.1, 5.1, 7 + row["number"] / 100])
            self.assertTrue(row["readings"][0]["named"])
        self.assertEqual(self.asked[0], "https://www.boatrace-shimonoseki.jp/modules/yosou/group-cyokuzen.php?day=20261231&race=1&if=0&kind=2")

    def test_missing_numbers_are_looked_for_once_more(self):
        late = lambda url: self.page(url) if self.clock.minute % 30 >= 24 else (200, "<p>まわり足</p>")
        record = self.run_day(["19"], late, races=2)
        self.assertEqual([[r["lead_sec"], bool(r["values"])] for r in record["races"]["19-1"]["readings"]], [[420, False], [300, True]])
        self.assertEqual(record["requests"], 4)

    def test_the_numbers_of_the_race_before_are_not_taken(self):
        """On 2026-12-31 the page of 大村 6R still showed the numbers of 5R seven minutes before the deadline."""
        stale = lambda url: self.page(url, 1) if "race=02" in url and self.clock.minute % 30 < 24 else self.page(url)
        record = self.run_day(["24", "19"], stale, races=3)
        first, second = record["races"]["24-2"]["readings"]
        self.assertEqual((first["values"], first["same_as"]), (None, "24-1"))
        self.assertEqual((second["values"][0][2], "same_as" in second), (7.02, False))
        self.assertEqual(record["requests"], 7)  # the same numbers at another venue are its own

    def test_a_race_shortened_to_two_laps_does_not_end_the_venue(self):
        """下関 on 2027-01-01: no lap time for 1R to 6R, all three numbers from 7R on. The venue was left after 3R."""
        def shortened(url):
            race = int(re.search(r"race=(\d+)", url)[1])
            status, html = self.page(url)
            return status, html if race >= 7 else re.sub(r"36\.\d0", "--.--", html)
        record = self.run_day(["19"], shortened)
        self.assertEqual((record["requests"], len(record["races"])), (12, 12))
        self.assertEqual(record["races"]["19-1"]["readings"][0]["values"][0], [None, 5.1, 7.01])
        feed = {"races": {"19-1": {}, "19-7": {}}}
        boat_site_exhibition.Trial(self.DAY, record).attach(feed)
        self.assertEqual((feed["races"]["19-1"], feed["races"]["19-7"]["site"][0]), ({}, [36.1, 5.1, 7.07]))

    def test_omura_untimed_lap_does_not_end_the_venue_and_sets_named(self):
        """大村 on 2027-01-02: header says 回り足 and shortened laps say 測定不能."""
        def omura(url):
            race = int(re.search(r"race=(\d+)", url)[1])
            lap = f"37.{race:02d}" if race >= 5 else "測定不能"
            return 200, "<table><tr><th>回り足</th></tr>" + "".join(
                f"<tr><td>{i}</td><td>選手</td><td>.15</td><td>6.80</td><td>{lap}</td><td>6.{i}0</td><td>7.{race:02d}</td></tr>"
                for i in range(1, 7)) + "</table>"
        record = self.run_day(["24"], omura, races=6)
        self.assertEqual((record["requests"], len(record["races"])), (6, 6))
        first = record["races"]["24-1"]["readings"][0]
        self.assertTrue(first["named"])
        self.assertEqual(first["values"][0], [None, 6.1, 7.01])
        feed = {"races": {"24-1": {}, "24-5": {}}}
        boat_site_exhibition.Trial(self.DAY, record).attach(feed)
        self.assertEqual((feed["races"]["24-1"], feed["races"]["24-5"]["site"][0]), ({}, [37.05, 6.1, 7.05]))

    def test_a_race_put_back_is_read_again_for_its_new_deadline(self):
        """Read twice before 10:00 without numbers, the race was not read again when it was put back to 10:20."""
        card, self.clock, asked = {"key": "19-1", "venue": "19", "number": 1, "deadline": "10:00"}, datetime.fromisoformat(f"{self.DAY}T09:50:00+09:00"), []

        def read(url):
            asked.append(self.clock.strftime("%H:%M"))
            return self.page(url) if self.clock.strftime("%H:%M") >= "10:15" else (200, "<p>まわり足</p>")

        trial = boat_site_exhibition.Trial(self.DAY, read=read, now=lambda: self.clock, sleep=lambda s: None)
        with patch("builtins.print"):
            while self.clock.strftime("%H:%M") < "10:30":
                if self.clock.strftime("%H:%M") == "09:56":
                    card["deadline"] = "10:20"  # as the odds watch found at T-4
                trial.step([card])
                self.clock += timedelta(seconds=30)
        self.assertEqual(asked, ["09:53", "09:55", "10:13", "10:15"])
        self.assertTrue(trial.record["races"]["19-1"]["readings"][-1]["values"])

    def test_venues_without_numbers_are_left_alone(self):
        record = self.run_day(["19"], lambda url: (0, ""))
        self.assertEqual((record["requests"], len(record["races"])), (6, 3))
        self.assertEqual(self.run_day(["01", "02"], self.page)["requests"], 0)

    def test_the_day_has_a_limit_that_a_later_window_keeps(self):
        known = sorted(boat_site_exhibition.KNOWN)
        self.assertEqual(self.run_day(known[:8], self.page)["requests"], 96)  # the most venues of a day so far
        record = self.run_day(known, self.page)
        self.assertEqual(record["requests"], boat_site_exhibition.MAX_REQUESTS)
        self.assertEqual(self.run_day(known, self.page, saved=record)["requests"], boat_site_exhibition.MAX_REQUESTS)
        self.assertEqual(self.run_day(["19"], self.page, saved={**record, "date": "2026-12-30"})["requests"], 12)

    def test_it_ends_with_its_last_day_and_never_stops_the_odds(self):
        with patch("boat_site_exhibition.threading.Thread") as thread, patch("builtins.print"):
            self.assertIsNone(boat_site_exhibition.start("2027-04-01", Path("."), []))
            thread.assert_not_called()
            self.assertIsNotNone(boat_site_exhibition.start(boat_site_exhibition.LAST_DAY, Path("missing"), []))
        trial = boat_site_exhibition.Trial(self.DAY, sleep=unittest.mock.Mock(side_effect=[None, SystemExit]))
        with patch.object(trial, "step", side_effect=ValueError) as step, patch("builtins.print"), self.assertRaises(SystemExit):
            trial.watch([])
        self.assertEqual(step.call_count, 2)


class PublishTest(unittest.TestCase):
    """Runs against real repositories in a temporary folder."""

    def git(self, folder, *args):
        return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout

    def clone(self, name):
        folder = self.root / name
        self.git(self.root, "clone", "-q", "-b", "boat-odds", str(self.root / "remote.git"), str(folder))
        for key, value in (("user.name", "test"), ("user.email", "test@example.com"), ("commit.gpgsign", "false")):
            self.git(folder, "config", key, value)
        return folder

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git(self.root, "init", "-q", "--bare", "-b", "boat-odds", str(self.root / "remote.git"))
        seed = self.root / "seed"
        self.git(self.root, "init", "-q", "-b", "boat-odds", str(seed))
        (seed / "odds.json").write_text("{}\n", encoding="utf-8")
        self.git(seed, "add", "odds.json")
        self.git(seed, "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
                 "commit", "-qm", "seed")
        self.git(seed, "push", "-q", str(self.root / "remote.git"), "boat-odds")

    @staticmethod
    def feed(day, **races):
        return {"date": day, "updated_at": None, "races": {
            key.replace("_", "-"): {"fetched_at": f"{day}T{clock}+09:00", "mark": mark}
            for key, (clock, mark) in races.items()}}

    def published(self):
        return json.loads(self.git(self.root / "remote.git", "show", "boat-odds:odds.json"))

    def publish(self, folder, feed):
        with patch("time.sleep"), patch("builtins.print"):
            return boat_live_odds.publish(folder / "odds.json", feed)

    def test_captures_of_another_run_are_kept(self):
        one, two = self.clone("one"), self.clone("two")
        day = "2026-12-23"
        self.assertTrue(self.publish(one, self.feed(day, v02_1=("10:00:00", "one"), v02_2=("10:30:00", "old"))))
        feed = self.feed(day, v02_2=("10:31:00", "new"), v02_3=("11:00:00", "two"))
        self.assertTrue(self.publish(two, feed))
        marks = {key: row["mark"] for key, row in self.published()["races"].items()}
        self.assertEqual(marks, {"v02-1": "one", "v02-2": "new", "v02-3": "two"})
        self.assertEqual(set(feed["races"]), set(marks))
        # History is extended, never rewritten.
        self.assertEqual(self.git(self.root / "remote.git", "rev-list", "--count", "boat-odds").strip(), "3")
        feed["races"]["v02-4"] = {"fetched_at": f"{day}T11:30:00+09:00", "mark": "two"}
        self.assertTrue(self.publish(two, feed))

    def diverge(self):
        """Two runs hold different races and only the first one has reached the branch."""
        one, two = self.clone("one"), self.clone("two")
        day = "2026-12-23"
        first = self.feed(day, v02_1=("11:05:00", "one"))
        first["updated_at"] = f"{day}T11:05:00+09:00"
        self.assertTrue(self.publish(one, first))
        second = self.feed(day, v02_2=("11:00:00", "two"))
        second["updated_at"] = f"{day}T11:00:00+09:00"
        return two, second

    def git_stub(self, command, outcome):
        """Let one git command fail or time out. Everything else runs for real."""
        real = subprocess.run
        seen = []

        def run(args, **options):
            if args[0] == "git" and args[3] == command:
                seen.append(command)
                if outcome == "timeout":
                    raise subprocess.TimeoutExpired(args, options.get("timeout"))
                return subprocess.CompletedProcess(args, 128, b"", b"")
            return real(args, **options)

        return patch("data_branch.subprocess.run", side_effect=run), seen

    def test_merged_feed_carries_the_newest_time(self):
        two, feed = self.diverge()
        self.assertTrue(self.publish(two, feed))
        self.assertEqual(self.published()["updated_at"], "2026-12-23T11:05:00+09:00")
        self.assertEqual(feed["updated_at"], "2026-12-23T11:05:00+09:00")
        # The time of a capture counts when neither feed has one, whatever its offset.
        rows = {"date": "2026-12-23", "updated_at": None, "races": {
            "a": {"fetched_at": "2026-12-23T11:06:00+09:00"}, "b": {"fetched_at": "2026-12-23T02:07:00+00:00"}}}
        merged, _ = data_branch.merge({"date": "2026-12-23", "updated_at": None, "races": {}}, rows)
        self.assertEqual(merged["updated_at"], "2026-12-23T02:07:00+00:00")

    def test_unreadable_remote_is_never_replaced(self):
        for outcome in ("error", "timeout"):
            with self.subTest(outcome):
                self.setUp()
                two, feed = self.diverge()
                before = self.git(self.root / "remote.git", "rev-parse", "boat-odds")
                stub, seen = self.git_stub("show", outcome)
                with stub:
                    self.assertFalse(self.publish(two, feed))
                self.assertEqual(seen, ["show"])
                self.assertEqual(set(feed["races"]), {"v02-2"})
                self.assertEqual(self.git(self.root / "remote.git", "rev-parse", "boat-odds"), before)
                # The next capture sends both.
                self.assertTrue(self.publish(two, feed))
                self.assertEqual(set(self.published()["races"]), {"v02-1", "v02-2"})

    def test_damaged_remote_index_is_never_replaced(self):
        for text in ('{"date":"2026-12-23","races":{"v02', '{"date":"2026-12-23"}', "[]"):
            with self.subTest(text):
                self.setUp()
                one, two = self.clone("one"), self.clone("two")
                (one / "odds.json").write_text(text, encoding="utf-8")
                self.git(one, "commit", "-qam", "damaged")
                self.git(one, "push", "-q", "origin", "boat-odds")
                self.assertFalse(self.publish(two, self.feed("2026-12-23", v02_2=("11:00:00", "two"))))
                self.assertEqual(self.git(self.root / "remote.git", "show", "boat-odds:odds.json"), text)

    def test_branch_without_an_index_is_filled(self):
        one, two = self.clone("one"), self.clone("two")
        self.git(one, "rm", "-q", "odds.json")
        self.git(one, "commit", "-qm", "empty")
        self.git(one, "push", "-q", "origin", "boat-odds")
        self.assertTrue(self.publish(two, self.feed("2026-12-23", v02_2=("11:00:00", "two"))))
        self.assertEqual(set(self.published()["races"]), {"v02-2"})

    def test_failed_step_of_the_merge_neither_stops_the_watch_nor_loses_races(self):
        for command in ("fetch", "reset", "add", "commit"):
            for outcome in ("error", "timeout"):
                with self.subTest(command=command, outcome=outcome):
                    self.setUp()
                    two, feed = self.diverge()
                    # The regular commit of the run itself comes first. Only the merge fails.
                    self.git(two, "commit", "-q", "--allow-empty", "-m", "local")
                    before = self.git(self.root / "remote.git", "rev-parse", "boat-odds")
                    stub, seen = self.git_stub(command, outcome)
                    with stub, patch("time.sleep"), patch("builtins.print"):
                        self.assertFalse(data_branch.push_odds(two, "boat-odds", feed, "merge"))
                    self.assertEqual(seen, [command])
                    self.assertEqual(self.git(self.root / "remote.git", "rev-parse", "boat-odds"), before)
                    self.assertTrue(self.publish(two, feed))
                    self.assertEqual(set(self.published()["races"]), {"v02-1", "v02-2"})

    def test_killed_git_leaves_no_lock(self):
        folder = self.clone("one")
        lock = folder / ".git" / "index.lock"
        lock.touch()
        stub, _ = self.git_stub("reset", "timeout")
        with stub, patch("builtins.print"):
            self.assertEqual(data_branch.git(folder, "reset", "--hard").returncode, 124)
        self.assertFalse(lock.exists())

    def test_merged_index_over_the_size_limit_is_not_sent(self):
        two, feed = self.diverge()
        before = self.git(self.root / "remote.git", "rev-parse", "boat-odds")
        one_race = len(gzip.compress(json.dumps(feed, separators=(",", ":")).encode(), mtime=0))
        with patch("data_branch.MAX_GZIP_BYTES", one_race + 5):
            self.assertFalse(self.publish(two, feed))
        self.assertEqual(set(feed["races"]), {"v02-2"})
        self.assertEqual(json.loads((two / "odds.json").read_bytes()), feed)
        self.assertEqual(self.git(self.root / "remote.git", "rev-parse", "boat-odds"), before)
        self.assertEqual(data_branch.MAX_GZIP_BYTES, 500 * 1024)

    def test_the_trial_record_travels_with_the_odds(self):
        one, two = self.clone("one"), self.clone("two")
        trial = boat_site_exhibition.Trial("2026-12-31")
        with patch("time.sleep"), patch("builtins.print"):
            self.assertTrue(boat_live_odds.publish(one / "odds.json", self.feed("2026-12-31", v02_1=("10:00:00", "a")), trial))
            self.assertFalse((one / boat_site_exhibition.FILE).exists())  # nothing read yet
            trial.record["races"]["19-1"] = {"venue": "19"}
            feed = self.feed("2026-12-31", v02_2=("10:30:00", "b"))
            self.assertTrue(boat_live_odds.publish(two / "odds.json", feed, trial))  # the branch has moved on
            self.assertTrue(boat_live_odds.publish(two / "odds.json", feed, trial))
        saved = json.loads(self.git(self.root / "remote.git", "show", f"boat-odds:{boat_site_exhibition.FILE}"))
        self.assertEqual(saved["races"], trial.record["races"])
        self.assertEqual(set(self.published()["races"]), {"v02-1", "v02-2"})

    def test_the_numbers_of_a_race_come_with_its_odds(self):
        folder, trial = self.clone("one"), boat_site_exhibition.Trial("2026-12-31")
        full = [[37.0, 5.5, 7.1]] * 6
        for key, *values in (("v02-1", full), ("v02-2", None, full), ("v02-3", [[37.0, None, 7.1], *full[1:]]), ("v02-4", [None, *full[1:]]),
                             ("v02-5", None), ("v02-7", full)):
            trial.record["races"][key] = {"readings": [{"values": v} for v in values]}
        feed = self.feed("2026-12-31", **{f"v02_{n}": ("10:00:00", "a") for n in range(1, 7)})
        with patch("builtins.print"):
            self.assertTrue(boat_live_odds.publish(folder / "odds.json", feed, trial))
        self.assertEqual({key: row["site"] for key, row in self.published()["races"].items() if "site" in row},
                         {"v02-1": full, "v02-2": full})

    def test_newer_day_is_not_replaced(self):
        one, two = self.clone("one"), self.clone("two")
        self.assertTrue(self.publish(one, self.feed("2026-12-24", v02_1=("08:00:00", "new"))))
        self.assertFalse(self.publish(two, self.feed("2026-12-23", v02_1=("20:00:00", "old"))))
        self.assertEqual(self.published()["date"], "2026-12-24")

    def test_refused_push_is_sent_with_the_next_one(self):
        one = self.clone("one")
        feed = self.feed("2026-12-23", v02_1=("10:00:00", "one"))
        remote = self.root / "remote.git"
        remote.rename(self.root / "away.git")
        self.assertFalse(self.publish(one, feed))
        (self.root / "away.git").rename(remote)
        self.assertTrue(self.publish(one, feed))
        self.assertEqual(set(self.published()["races"]), {"v02-1"})


if __name__ == "__main__":
    unittest.main()
