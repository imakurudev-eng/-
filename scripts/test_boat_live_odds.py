"""Unit tests for BOAT RACE T-3min official 3連単 odds collector."""
from datetime import datetime
import itertools
import unittest

from boat_live_odds import (
    ORDERS,
    build_race_cards,
    capture_due_races,
    deadline_dt,
    due_for_capture,
    names_match,
    next_wait_seconds,
    parse_odds3t,
)
from official import JST


def _sample_odds_html(
    *,
    names=("岩崎正哉", "淺香文武", "浅見宗孝", "黄金井力良", "田頭虎親", "廣瀬真也"),
    deadline="08:35",
    updated="8:32",
    scratched_frame=None,
    closed=False,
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
    return f"<html><body>{upd_tag}<table>{dl_bar}</table><table>{head}<tbody class=\"is-p3-0\">{''.join(rows_html)}</tbody></table></body></html>"


class BoatLiveOddsTest(unittest.TestCase):
    def test_parse_all_120_trifectas_commas_zeros_and_scratches(self):
        html = _sample_odds_html()
        parsed = parse_odds3t(html)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["deadline"], "08:35")
        self.assertEqual(parsed["odds_updated"], "08:32")
        self.assertFalse(parsed["closed"])
        self.assertEqual(parsed["scratched"], [])
        self.assertEqual(len(parsed["trifecta"]), 120)
        self.assertEqual(parsed["trifecta"][ORDERS.index((1, 2, 3))], 12.3)
        self.assertEqual(parsed["trifecta"][ORDERS.index((6, 5, 4))], 1234.5)
        self.assertIsNone(parsed["trifecta"][ORDERS.index((6, 4, 5))])  # 0.0 -> None

        html_scr = _sample_odds_html(scratched_frame=4)
        parsed_scr = parse_odds3t(html_scr)
        self.assertEqual(parsed_scr["scratched"], [4])
        self.assertEqual(sum(v is not None for v in parsed_scr["trifecta"]), 60)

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
        # Closed page marks race terminally done so watcher does not re-fetch it in a spin loop.
        self.assertIsNone(next_wait_seconds(day, cards, feed, t_capture, failures))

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

        t0 = datetime.fromisoformat("2026-12-22T08:32:00+09:00")
        capture_due_races(day, cards, feed, now_fn=lambda: t0, fetcher=failing_fetch, pause=0, failures=failures)
        self.assertEqual(calls, 1)
        # Immediately after failure, next_wait_seconds backs off by 30s and capture_due_races skips within cooldown.
        self.assertAlmostEqual(next_wait_seconds(day, cards, feed, t0, failures), 30.0, delta=0.5)
        t_soon = datetime.fromisoformat("2026-12-22T08:32:10+09:00")
        capture_due_races(day, cards, feed, now_fn=lambda: t_soon, fetcher=failing_fetch, pause=0, failures=failures)
        self.assertEqual(calls, 1)
        # After cooldown elapses twice more (total 3 failed attempts), race is dropped from wait queue.
        t1 = datetime.fromisoformat("2026-12-22T08:32:31+09:00")
        capture_due_races(day, cards, feed, now_fn=lambda: t1, fetcher=failing_fetch, pause=0, failures=failures)
        t2 = datetime.fromisoformat("2026-12-22T08:33:02+09:00")
        capture_due_races(day, cards, feed, now_fn=lambda: t2, fetcher=failing_fetch, pause=0, failures=failures)
        self.assertEqual(calls, 3)
        self.assertIsNone(next_wait_seconds(day, cards, feed, t2, failures))


if __name__ == "__main__":
    unittest.main()
