"""Unit tests for scripts/jra/live_odds.py (JRA T-3m official 3連単 odds collector)."""
from __future__ import annotations

from datetime import datetime, timedelta
import gzip
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_jra as jra
import data_branch
import live_odds as lo


def make_jra_odds_html(
    *,
    day: str = "2026-12-20",
    jyo: str = "06",
    kai: int = 5,
    day_num: int = 6,
    rno: int = 11,
    start_time: str = "15:40",
    explicit_deadline: str | None = None,
    odds_updated: str | None = "15:36",
    closed: bool = False,
    previous_day: bool = False,
    prefix: str = "S3",
    with_result_link: bool = False,
    horses: list[tuple[int, str]] | None = None,
    scratched: dict[int, str] | None = None,
    zero_triples: set[tuple[int, int, int]] | None = None,
    novote_triples: set[tuple[int, int, int]] | None = None,
    odds_fn=None,
) -> tuple[str, str]:
    """Build realistic official JRA pw158ou HTML matching www.jra.go.jp/JRADB/accessO.html."""
    horses = horses or [(i, f"テストホース{i}") for i in range(1, 7)]
    scratched = scratched or {}
    zero_triples = zero_triples or set()
    novote_triples = novote_triples or set()

    yyyy, mm, dd = day.split("-")
    cname = f"pw158ou{prefix}{jyo}{yyyy}{kai:02d}{day_num:02d}{rno:02d}{yyyy}{mm}{dd}Z/AA"
    sh, sm = start_time.split(":")
    dl_html = ""
    if explicit_deadline:
        dh, dm = explicit_deadline.split(":")
        dl_html = f'<div class="cell deadline">発売締切時刻：<strong>{int(dh)}時{dm}分</strong></div>'

    if previous_day:
        refresh_inner = '<div class="cell time"><strong>前日最終オッズ</strong></div>'
    elif closed:
        refresh_inner = '<div class="cell time"><strong>最終オッズ</strong></div>'
    elif odds_updated:
        uh, um = odds_updated.split(":")
        refresh_inner = f'<div class="cell time"><strong>{int(uh)}時{um}分現在オッズ</strong></div>'
    else:
        refresh_inner = '<div class="cell time"><strong>発売中</strong></div>'

    if with_result_link:
        refresh_inner += (
            f'<div class="mt10"><a href="/JRADB/accessS.html?CNAME='
            f'pw01sde10{jyo}{yyyy}{kai:02d}{day_num:02d}{rno:02d}{yyyy}{mm}{dd}/0B">レース結果</a></div>'
        )

    options = ['<option value="99/EE" selected>すべて</option>']
    for u, name in horses:
        suffix = f"({scratched[u]})" if u in scratched else ""
        options.append(f'<option value="{u:02d}/00">{u}.&nbsp;{name}{suffix}</option>')

    all_u = [u for u, _ in horses]
    units_html = []
    for u1, name1 in horses:
        lis = []
        for u2 in all_u:
            if u2 == u1:
                continue
            trs = []
            for u3 in all_u:
                if u3 == u1:
                    continue
                if u3 == u2:
                    trs.append(f"<tr><th scope=\"row\">{u3}</th><td>&nbsp;</td></tr>")
                elif u1 in scratched or u2 in scratched or u3 in scratched:
                    reason = scratched.get(u1) or scratched.get(u2) or scratched.get(u3)
                    trs.append(f'<tr><th scope="row">{u3}</th><td class="cancel">{reason}</td></tr>')
                elif (u1, u2, u3) in zero_triples:
                    trs.append(f"<tr><th scope=\"row\">{u3}</th><td>0.0</td></tr>")
                elif (u1, u2, u3) in novote_triples:
                    trs.append(f"<tr><th scope=\"row\">{u3}</th><td>票数なし</td></tr>")
                else:
                    val = odds_fn(u1, u2, u3) if odds_fn else round(10.0 + u1 * 7.3 + u2 * 3.1 + u3 * 1.9, 1)
                    trs.append(f"<tr><th scope=\"row\">{u3}</th><td>{val:.1f}</td></tr>")
            lis.append(
                f'<li><div class="p_line"><div class="inner"><div class="cap"><span>1着</span></div><div class="num">{u1}</div></div></div>'
                f'<div class="p_line"><div class="inner"><div class="cap"><span>2着</span></div><div class="num">{u2}</div></div></div>'
                f'<table class="basic narrow-xy tan3"><caption><div class="p_line"><span class="cap">3着</span></div></caption>'
                f'<tbody>{"".join(trs)}</tbody></table></li>'
            )
        units_html.append(
            f'<div class="tan3_unit mt30"><h4 class="sub_header lg">'
            f'<span class="inner"><span class="num">{u1}</span><span class="name">{name1}</span></span></h4>'
            f'<ul class="tan3_list mt15">{"".join(lis)}</ul></div>'
        )

    html = f"""<!DOCTYPE html><html><body>
<div class="race_header mt15">
  <div class="left">
    <div class="date_line"><div class="inner">
      <div class="cell date">{int(yyyy)}年{int(mm)}月{int(dd)}日（日曜） {kai}回中山{day_num}日</div>
      <div class="cell time">発走時刻：<strong>{int(sh)}時{sm}分</strong></div>
      {dl_html}
    </div></div>
  </div>
  <div class="right set_live_btn">
    <div class="refresh_line">{refresh_inner}</div>
  </div>
</div>
<div id="navigation_skip_odds"></div>
<div id="odds_list">
  <select name="juma1" id="juma1">{"".join(options)}</select>
  <input type="hidden" name="xW15" id="xW15" value="{cname}">
  {"".join(units_html)}
</div>
<div class="caution">注記</div>
</body></html>"""
    return html, cname


def make_jra_wide_html(trifecta_cname: str, horses, scratched=(), *, updated="15:35", state="{}現在オッズ", odds_fn=None):
    """The ワイド page as the official site had it on 2026-12-27: six tables to a list, then the table of votes."""
    cname = trifecta_cname.replace("pw158", "pw155").rsplit("/", 1)[0] + "/86"
    day = cname.split("Z/")[0][-8:]
    hour, minute = updated.split(":")
    tables = []
    for i, a in enumerate(horses[:-1]):
        rows = ""
        for b in horses[i + 1:]:
            low, high = odds_fn(a, b) if odds_fn else (a + b, a + b + 0.5)
            cell = ('<td class="odds cancel"><span class="inner"><span>取消</span></span></td>' if {a, b} & set(scratched) else
                    f'<td class="odds"><span class="inner"><span class="min">{low:,.1f}</span><span class="cap">-</span>'
                    f'<span class="max">{high:,.1f}</span></span></td>')
            rows += f'<tr>\n <th scope="row">{b}</th>\n {cell}</tr>\n'
        tables.append(f'<li>\n<table class="basic narrow-xy wide">\n<caption>{a}</caption>\n<tbody>\n{rows}</tbody>\n</table>\n</li>')
    lists = "".join(f'<ul class="wide_list mt15">{"".join(tables[k:k + 6])}</ul>' for k in range(0, len(tables), 6))
    html = f"""<div class="race_header mt15"><div class="cell date">{day[:4]}年{int(day[4:6])}月{int(day[6:])}日（日曜） 5回中山6日</div>
<div class="cell time">発走時刻：<strong>15時40分</strong></div>
<div class="refresh_line"><div class="cell time"><strong>{state.format(f"{int(hour)}時{minute}分")}</strong></div></div></div>
<div id="navigation_skip_odds"></div><div id="odds_list" class="mt25"><h3>ワイドオッズ（馬番順）</h3>{lists}
<table class="basic"><caption class="simple title-s"><div class="main">発売票数</div></caption>
<tbody><tr><th scope="row">ワイド</th><td>78,444,659</td></tr></tbody></table></div>"""
    return html, cname


def make_jra_win_place_html(trifecta_cname: str, horses, scratched=(), *, updated="15:35", state="{}現在オッズ", paid=3, odds_fn=None):
    """The 単勝・複勝 page as the official site had it on 2026-12-27: two horses to a bracket, short odds in red."""
    cname = trifecta_cname.replace("pw158", "pw151").rsplit("/", 1)[0] + "/3C"
    day = cname.split("Z/")[0][-8:]
    hour, minute = updated.split(":")
    rows = ""
    for i, u in enumerate(horses):
        win, low, high = odds_fn(u) if odds_fn else (u * 2.5, u, u + 0.4)
        tan = f'<strong class="red">{win:.1f}</strong>' if win < 10 else f"{win:,.1f}"
        cells = ('<td class="odds_tan cancel">取消</td><td class="odds_fuku cancel">取消</td>' if u in scratched else
                 f'<td class="odds_tan">{tan}</td><td class="odds_fuku"><span class="inner"><span class="min">{low:,.1f}</span>'
                 f'<span class="cap">-</span><span class="max">{high:,.1f}</span></span></td>')
        bracket = "" if i % 2 else f'<td class="waku" rowspan="2"><img src="/JRADB/img/waku/{i // 2 + 1}.png" alt="枠{i // 2 + 1}" /></td>'
        rows += f"""<tr>
                {bracket}<td class="num">{u}</td>
                <td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud0020241{u:05d}/1E">ウマ{u}</a></td>
                {cells}<td class="age">牡2</td>
                <td class="h_weight">
                528<span>(+6)</span></td>
              </tr>"""
    html = f"""<div class="race_header mt15"><div class="cell date">{day[:4]}年{int(day[4:6])}月{int(day[6:])}日（日曜） 5回中山6日</div>
<div class="cell time">発走時刻：<strong>15時40分</strong></div>
<div class="refresh_line"><div class="cell time"><strong>{state.format(f"{int(hour)}時{minute}分")}</strong></div></div></div>
<div id="navigation_skip_odds"></div><div id="odds_list" class="mt25">
      <table class="basic narrow-xy tanpuku">
        <caption class="h3"><div class="inner"><div class="main">単勝・複勝オッズ（馬番順）</div></div></caption>
        <thead><tr><th class="waku" scope="col">枠</th><th class="num" scope="col">馬番</th><th class="horse" scope="col">馬名</th>
            <th class="odds_tan" scope="col">単勝</th>
            <th class="odds_fuku" scope="col">複勝（{paid}着払い）</th><th class="age" scope="col">性齢</th></tr></thead>
        <tbody>{rows}</tbody>
      </table></div>
<div class="mt20" id="votes"><table class="basic narrow auto"><caption class="simple title-s">発売票数</caption>
<tbody><tr><th scope="row">単勝</th><td>632,515</td></tr><tr><th scope="row">複勝</th><td>890,016</td></tr></tbody></table></div>"""
    return html, cname


def make_card(
    *,
    day: str = "2026-12-20",
    jyo: str = "06",
    kai: int = 5,
    day_num: int = 6,
    rno: int = 11,
    start_time: str = "15:40",
    explicit_deadline: str | None = None,
    horses: list[tuple[int, str]] | None = None,
    scratched: list[dict] | None = None,
) -> dict:
    yyyy, mm, dd = day.split("-")
    horses = horses or [(i, f"テストホース{i}") for i in range(1, 7)]
    rid = f"{yyyy}{jyo}{kai:02d}{day_num:02d}{rno:02d}"
    return {
        "rid": rid,
        "venue": jyo,
        "number": rno,
        "dcn": f"pw01dde10{jyo}{yyyy}{kai:02d}{day_num:02d}{rno:02d}{yyyy}{mm}{dd}/4F",
        "start_time": start_time,
        "explicit_deadline": explicit_deadline,
        "deadline": lo.effective_deadline(day, start_time, explicit_deadline),
        "horses": [{"u": u, "hid": f"202310{u:04d}", "name": name} for u, name in horses],
        "scratched": scratched or [],
        "result": None,
    }


class JraLiveOddsTests(unittest.TestCase):
    def test_parse_full_gate_18_horses_and_small_field(self):
        horses18 = [(i, f"フルゲート馬{i}") for i in range(1, 19)]
        html, cname = make_jra_odds_html(
            horses=horses18,
            zero_triples={(1, 2, 3), (18, 17, 16)},
            novote_triples={(5, 10, 15)},
            odds_fn=lambda a, b, c: 12.3 if (a, b, c) == (1, 2, 4) else 999999.9 if (a, b, c) == (18, 17, 15) else 45.6,
        )
        parsed = lo.parse_jra_odds3t(html, cname=cname)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["n"], 18)
        self.assertEqual(parsed["horses"], list(range(1, 19)))
        self.assertEqual(parsed["scratched"], [])
        self.assertEqual(parsed["total_count"], 18 * 17 * 16)
        self.assertEqual(parsed["valid_count"], 4896 - 3)
        self.assertFalse(parsed["closed"])
        self.assertEqual(parsed["start_time"], "15:40")
        self.assertEqual(parsed["odds_updated"], "15:36")
        # 1-2-3 is index 0 -> 0.0 must become 0 (null)
        self.assertEqual(parsed["t"][0], 0)
        # 1-2-4 is index 1 -> 12.3 -> 123 tenths
        self.assertEqual(parsed["t"][1], 123)
        # 18-17-16 is last index -> 0
        self.assertEqual(parsed["t"][-1], 0)
        # 18-17-15 is second-to-last -> 9999999 tenths
        self.assertEqual(parsed["t"][-2], 9999999)

        # Small field (5 horses)
        horses5 = [(i, f"少頭数馬{i}") for i in range(1, 6)]
        html5, cname5 = make_jra_odds_html(horses=horses5)
        parsed5 = lo.parse_jra_odds3t(html5, cname=cname5)
        self.assertEqual(parsed5["n"], 5)
        self.assertEqual(parsed5["total_count"], 60)
        self.assertEqual(parsed5["valid_count"], 60)

    def test_scratched_and_excluded_horses_and_lineup_matching(self):
        all_horses = [(i, f"ウマ{i}") for i in range(1, 9)]
        html, cname = make_jra_odds_html(horses=all_horses, scratched={2: "取消", 7: "除外"})
        parsed = lo.parse_jra_odds3t(html, cname=cname)
        self.assertEqual(parsed["horses"], [1, 3, 4, 5, 6, 8])
        self.assertEqual(parsed["scratched"], [2, 7])
        self.assertEqual(parsed["n"], 6)
        self.assertEqual(parsed["total_count"], 6 * 5 * 4)

        # Case A: today_races still had all 8 horses before late scratch -> matches cleanly!
        card_all = make_card(horses=all_horses)
        self.assertTrue(lo.lineup_matches(card_all, parsed))

        # Case B: today_races already removed scratched horses -> matches cleanly!
        card_active = make_card(horses=[(u, nm) for u, nm in all_horses if u not in (2, 7)])
        self.assertTrue(lo.lineup_matches(card_active, parsed))

        # Case C: wrong horse name -> rejected!
        bad_name_card = make_card(horses=[(u, "別馬名" if u == 3 else nm) for u, nm in all_horses])
        self.assertFalse(lo.lineup_matches(bad_name_card, parsed))

        # Case D: wrong race ID -> rejected!
        bad_rid_card = make_card(rno=12, horses=all_horses)
        self.assertFalse(lo.lineup_matches(bad_rid_card, parsed))

        # Case E: extra unknown active horse on odds page -> rejected!
        short_card = make_card(horses=[(u, nm) for u, nm in all_horses if u != 8])
        self.assertFalse(lo.lineup_matches(short_card, parsed))

    def test_links_of_the_current_meeting_and_of_past_ones_are_found(self):
        # Names as the official pages had them on 2026-12-26 (S3) and for a past meeting (digits).
        day = "2026-12-27"
        for name in ("pw158ouS306202605081120261227Z/12", "pw158ou1006202605081120261227Z/90"):
            self.assertEqual(lo.cname_to_odds_id(name), ("202606050811", day, "06", 5, 8, 11))
            pages = {
                lo.ODDS_INDEX_CNAME: "doAction('/JRADB/accessO.html', 'pw15orl00062026050820261227/94');",
                "pw15orl00062026050820261227/94": f"doAction('/JRADB/accessO.html', '{name}');",
            }
            found = lo.discover_odds3t_cnames(
                day, [{"rid": "202606050811", "dcn": ""}], requester=lambda _path, cname, **_k: pages.get(cname), pause=0.0)
            self.assertEqual(found, {"202606050811": name})

    def test_odds_of_the_day_before_are_neither_closed_nor_published(self):
        day = "2026-12-20"
        card = make_card(day=day, start_time="15:40")
        old, cname = make_jra_odds_html(day=day, start_time="15:40", previous_day=True)
        live, _ = make_jra_odds_html(day=day, start_time="15:40", odds_updated="15:35")
        final, _ = make_jra_odds_html(day=day, start_time="15:40", closed=True)
        self.assertEqual([(p["closed"], p["previous_day"]) for p in (lo.parse_jra_odds3t(h, cname=cname) for h in (old, live, final))],
                         [(False, True), (False, False), (True, False)])
        feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        failures = {}
        for html, clock, expected in ((old, "15:35:00", 0), (live, "15:35:31", 1)):  # Tried again, then captured.
            self.assertEqual(lo.capture_due_races(
                day, [card], {card["rid"]: cname}, feed, {},
                now_fn=lambda clock=clock: datetime.fromisoformat(f"{day}T{clock}+09:00"),
                requester=lambda *_a, html=html, **_k: html, pause=0.0, failures=failures), expected)
        self.assertEqual(feed["races"][card["rid"]]["odds_updated"], "15:35")

    def test_an_announced_deadline_beside_the_update_time_is_not_the_end_of_the_sale(self):
        html, cname = make_jra_odds_html(odds_updated="15:36")
        html = html.replace("現在オッズ</strong></div>", "現在オッズ</strong></div><div>発売締切 15時38分</div>")
        parsed = lo.parse_jra_odds3t(html, cname=cname)
        self.assertEqual((parsed["closed"], parsed["explicit_deadline"], parsed["odds_updated"]), (False, "15:38", "15:36"))
        self.assertTrue(lo.parse_jra_odds3t(html.replace("発売締切 15時38分", "発売締切"), cname=cname)["closed"])

    def test_t4m_window_and_post_close_rejection(self):
        day = "2026-12-20"
        card = make_card(day=day, start_time="15:40")  # IPAT deadline 15:39
        self.assertEqual(card["deadline"], "15:39")
        html_live, cname = make_jra_odds_html(day=day, start_time="15:40", odds_updated="15:35", closed=False)
        html_closed, _ = make_jra_odds_html(day=day, start_time="15:40", closed=True, with_result_link=True)
        cnames = {card["rid"]: cname}

        # Too early (15:34:00 = 300s > 270s before 15:39 deadline) -> not due
        feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        details = {}
        n_early = lo.capture_due_races(
            day, [card], cnames, feed, details,
            now_fn=lambda: datetime.fromisoformat(f"{day}T15:34:00+09:00"),
            requester=lambda *a, **k: html_live,
            pause=0.0,
        )
        self.assertEqual(n_early, 0)
        self.assertEqual(feed["races"], {})

        # Inside T-4m window (15:35:00 = 240s before 15:39 deadline) with closed HTML -> REJECTED!
        n_closed = lo.capture_due_races(
            day, [card], cnames, feed, details,
            now_fn=lambda: datetime.fromisoformat(f"{day}T15:35:00+09:00"),
            requester=lambda *a, **k: html_closed,
            pause=0.0,
        )
        self.assertEqual(n_closed, 0)
        self.assertEqual(feed["races"], {})

        # Too late (15:38:50 = 10s < MIN_LEAD_SEC) -> REJECTED!
        n_late = lo.capture_due_races(
            day, [card], cnames, feed, details,
            now_fn=lambda: datetime.fromisoformat(f"{day}T15:38:50+09:00"),
            requester=lambda *a, **k: html_live,
            pause=0.0,
        )
        self.assertEqual(n_late, 0)

        # Inside T-4m window (15:35:05 = 235s before 15:39) with live HTML -> CAPTURED!
        n_ok = lo.capture_due_races(
            day, [card], cnames, feed, details,
            now_fn=lambda: datetime.fromisoformat(f"{day}T15:35:05+09:00"),
            requester=lambda *a, **k: html_live,
            pause=0.0,
        )
        self.assertEqual(n_ok, 1)
        row = feed["races"][card["rid"]]
        self.assertEqual(row["deadline"], "15:39")
        self.assertEqual(row["start_time"], "15:40")
        self.assertEqual(row["lead_sec"], 235)
        self.assertEqual(row["file"], f"odds/{card['rid']}.json")
        self.assertIn(card["rid"], details)

        # Calling again at 15:36:00 for same deadline -> skips duplicate capture
        n_dup = lo.capture_due_races(
            day, [card], cnames, feed, {},
            now_fn=lambda: datetime.fromisoformat(f"{day}T15:36:00+09:00"),
            requester=lambda *a, **k: html_live,
            pause=0.0,
        )
        self.assertEqual(n_dup, 0)

    def test_official_wide_odds_join_the_trifecta_odds_and_never_cost_them(self):
        day, runners = "2026-12-20", [(u, f"ウマ{u}") for u in range(1, 10)]
        numbers = [u for u, _ in runners]
        card = make_card(day=day, horses=runners)
        page, cname = make_jra_odds_html(day=day, horses=runners, scratched={4: "取消"}, odds_updated="15:35")
        good, wide_name = make_jra_wide_html(cname, numbers, [4], odds_fn=lambda a, b: (1234.5, 1240.0) if (a, b) == (8, 9) else (a + b, a + b + .5))
        link = '<a href="#" onclick="return doAction(\'/JRADB/accessO.html\', \'{}\');">ワイド</a><div id="odds_list">'
        linked = page.replace('<div id="odds_list">', link.format(wide_name.replace("11202", "12202")) + link.format(wide_name)[:-20], 1)

        def capture(wide_page, trifecta=linked):
            asked, details = [], {}

            def request(_path, name, **options):
                asked.append((name[:7], options["retries"]))
                if name.startswith("pw158"):
                    return trifecta
                if isinstance(wide_page, Exception):
                    raise wide_page
                return wide_page
            feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
            self.assertEqual(lo.capture_due_races(
                day, [make_card(day=day, horses=runners)], {card["rid"]: cname}, feed, details,
                now_fn=lambda: datetime.fromisoformat(f"{day}T15:35:05+09:00"), requester=request, pause=0.0), 1)
            self.assertEqual(len(details[card["rid"]]["t"]), 8 * 7 * 6)
            return asked, details[card["rid"]].get("wide")

        asked, wide = capture(good)
        self.assertEqual(asked, [("pw158ou", 2), ("pw155ou", 1)])  # Once, and only the page of this race.
        self.assertEqual(wide["odds_updated"], "15:35")
        self.assertEqual((len(wide["t"]), wide["t"][:4], wide["t"][-2:]), (8 * 7, [30, 35, 40, 45], [12345, 12400]))
        self.assertEqual(capture(good, page), ([("pw158ou", 2)], None))  # No link, no request.

        wrong = lambda **k: make_jra_wide_html(cname, numbers, [4], **k)[0]
        for name, bad in {
            "unread": None, "failed": OSError("timed out"), "another layout": good.replace('class="min"', 'class="low"', 1).replace("wide\">", "w\">", 1),
            "a missing pair": good.replace("<caption>7</caption>", "<caption>x</caption>"), "old copy": wrong(updated="15:20"),
            "final": wrong(state="最終オッズ"), "day before": wrong(state="前日最終オッズ"), "high below low": wrong(odds_fn=lambda a, b: (5, 4)),
            "another scratch": make_jra_wide_html(cname, numbers, [5])[0], "another day": good.replace("12月20日", "12月19日"),
        }.items():
            with self.subTest(name):
                self.assertIsNone(capture(bad)[1])

    def test_win_and_place_odds_join_the_day_index_and_never_cost_the_trifecta_odds(self):
        day, runners = "2026-12-20", [(u, f"ウマ{u}") for u in range(1, 10)]
        numbers = [u for u, _ in runners]
        rid = make_card(day=day, horses=runners)["rid"]
        page, cname = make_jra_odds_html(day=day, horses=runners, scratched={4: "取消"}, odds_updated="15:35")
        odds = {8: (1234.5, 98.7, 1240.0), 9: (12.0, 0, 0)}
        good, name = make_jra_win_place_html(cname, numbers, [4], odds_fn=lambda u: odds.get(u, (u + .5, 1 + u / 10, 1 + u / 5)))
        wide, wide_name = make_jra_wide_html(cname, numbers, [4])
        link = '<a href="#" onclick="return doAction(\'/JRADB/accessO.html\', \'{}\');">'
        # The page links the other odds of its own race. The first link is one of another race.
        linked = page.replace('<div id="odds_list">', "".join(link.format(x) for x in (name.replace("11202", "12202"), name, wide_name))
                              + '<div id="odds_list">', 1)

        def capture(win_place, trifecta=linked):
            asked, details = [], {}

            def request(_path, cname, **options):
                asked.append((cname, options["retries"], options["pause"]))
                got = {"pw158": trifecta, "pw155": wide}.get(cname[:5], win_place)
                if isinstance(got, Exception):
                    raise got
                return got
            feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
            with patch("builtins.print") as log:
                self.assertEqual(lo.capture_due_races(
                    day, [make_card(day=day, horses=runners)], {rid: cname}, feed, details,
                    now_fn=lambda: datetime.fromisoformat(f"{day}T15:35:05+09:00"), requester=request, pause=0.25), 1)
            self.assertEqual((len(details[rid]["t"]), len(feed["races"][rid]["horses"])), (8 * 7 * 6, 8))
            self.assertNotIn("win_place", details[rid])
            return asked, feed["races"][rid].get("win_place"), log.call_args_list[-1].args[0], details[rid]

        asked, got, line, detail = capture(good)
        self.assertEqual(asked, [(cname, 2, 0.0), (wide_name, 1, 0.0), (name, 1, 0.25)])  # Once, and only of this race.
        self.assertEqual(got, {
            "odds_updated": "15:35", "paid": 3, "win": [15, 25, 35, 55, 65, 75, 12345, 120],
            "place": [11, 12, 12, 14, 13, 16, 15, 20, 16, 22, 17, 24, 987, 12400, 0, 0],
        })
        self.assertIn("wide 15:35, win/place 15:35)", line)
        two = capture(make_jra_win_place_html(cname, numbers, [4], paid=2)[0])[1]
        self.assertEqual((two["paid"], two["win"][:2], two["place"][:4]), (2, [25, 50], [10, 14, 20, 24]))
        self.assertEqual(capture(good, page)[:2], ([(cname, 2, 0.0)], None))  # No link, no request.

        wrong = lambda **k: make_jra_win_place_html(cname, numbers, [4], **k)[0]
        for label, bad in {
            "unread": None, "failed": OSError("timed out"), "another table": good.replace("tanpuku", "ninki"),
            "no number of paid places": good.replace("複勝（3着払い）", "複勝"), "a missing horse": good.replace('<td class="num">7</td>', '<td class="num">17</td>'),
            "a horse twice": good.replace('<td class="num">7</td>', '<td class="num">6</td>'), "no column for the place": good.replace('class="odds_fuku"', 'class="fuku"'),
            "another scratch": make_jra_win_place_html(cname, numbers, [5])[0], "scratched on this page only": make_jra_win_place_html(cname, numbers, [4, 5])[0],
            "low without high": good.replace('<span class="max">1.2</span>', '<span class="max">0.0</span>'), "high below low": wrong(odds_fn=lambda u: (5, 4, 3)),
            "old copy": wrong(updated="15:20"), "final": wrong(state="最終オッズ"), "day before": wrong(state="前日最終オッズ"),
            "another day": good.replace("12月20日", "12月19日"),
        }.items():
            with self.subTest(label):
                _, got, line, detail = capture(bad)
                self.assertIsNone(got)
                self.assertIn("wide 15:35, win/place none)", line)
                self.assertEqual(len(detail["wide"]["t"]), 8 * 7)

    def test_earlier_official_start_is_captured_once(self):
        day = "2026-12-20"
        card = make_card(day=day, start_time="15:41")  # deadline 15:40; the official page says 15:39
        html, cname = make_jra_odds_html(day=day, start_time="15:40", odds_updated="15:36", closed=False)
        feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        counts = []
        for clock in ("15:36:10", "15:36:30", "15:37:30"):
            now = datetime.fromisoformat(f"{day}T{clock}+09:00")
            counts.append(lo.capture_due_races(
                day, [card], {card["rid"]: cname}, feed, {}, now_fn=lambda: now,
                requester=lambda *a, **k: html, pause=0.0,
            ))
            self.assertIsNone(lo.next_wait_seconds(day, [card], feed, now))
        self.assertEqual(counts, [1, 0, 0])
        self.assertEqual(feed["races"][card["rid"]]["deadline"], "15:39")

    def test_start_time_delay_defers_and_recaptures_at_new_t4m(self):
        day = "2026-12-20"
        card = make_card(day=day, start_time="15:40")  # initially deadline 15:39
        html_delayed, cname = make_jra_odds_html(day=day, start_time="15:50", odds_updated="15:35", closed=False)
        html_new_t4m, _ = make_jra_odds_html(
            day=day, start_time="15:50", odds_updated="15:45", closed=False,
            odds_fn=lambda a, b, c: 25.5,
        )
        cnames = {card["rid"]: cname}
        feed = {"date": day, "updated_at": None, "target_lead_sec": 240, "races": {}}
        details = {}

        # At original T-4m (15:35:00), page reports start delayed to 15:50 (deadline 15:49 -> lead 840s).
        # Should update card deadline to 15:49 and NOT publish premature odds yet.
        n1 = lo.capture_due_races(
            day, [card], cnames, feed, details,
            now_fn=lambda: datetime.fromisoformat(f"{day}T15:35:00+09:00"),
            requester=lambda *a, **k: html_delayed,
            pause=0.0,
        )
        self.assertEqual(n1, 0)
        self.assertEqual(card["start_time"], "15:50")
        self.assertEqual(card["deadline"], "15:49")
        self.assertEqual(feed["races"], {})

        # Next wait at 15:35:00 should point to 15:45:00 (600s away)
        wait = lo.next_wait_seconds(day, [card], feed, datetime.fromisoformat(f"{day}T15:35:00+09:00"))
        self.assertAlmostEqual(wait, 600.0)

        # At rescheduled T-4m (15:45:00), captures fresh odds for 15:49 deadline!
        n2 = lo.capture_due_races(
            day, [card], cnames, feed, details,
            now_fn=lambda: datetime.fromisoformat(f"{day}T15:45:00+09:00"),
            requester=lambda *a, **k: html_new_t4m,
            pause=0.0,
        )
        self.assertEqual(n2, 1)
        self.assertEqual(feed["races"][card["rid"]]["deadline"], "15:49")
        self.assertEqual(feed["races"][card["rid"]]["odds_updated"], "15:45")
        self.assertEqual(details[card["rid"]]["t"][0], 255)

    def test_deadline_on_the_racecard_does_not_outlive_its_start_time(self):
        day = "2026-12-20"
        for start, announced, expected in (("15:50", None, "15:49"), ("15:50", "15:48", "15:48"), ("15:40", None, "15:38")):
            with self.subTest(start=start, announced=announced):
                card = make_card(day=day, start_time="15:40", explicit_deadline="15:38")
                html, cname = make_jra_odds_html(day=day, start_time=start, explicit_deadline=announced, odds_updated="15:34")
                feed = {"date": day, "updated_at": None, "races": {}}
                now = datetime.fromisoformat(f"{day}T15:34:00+09:00")
                with patch("builtins.print"):
                    count = lo.capture_due_races(day, [card], {card["rid"]: cname}, feed, {}, now_fn=lambda: now,
                                                 requester=lambda *a, **k: html, pause=0.0)
                self.assertEqual(card["deadline"], expected)
                self.assertEqual(count, int(start == "15:40"))

    def test_sync_restores_delayed_and_advanced_races(self):
        day = "2026-12-20"
        cards = [make_card(day=day, rno=rno, start_time="15:40", explicit_deadline=explicit)
                 for rno, explicit in ((1, "15:38"), (2, None), (3, "15:38"), (4, None), (5, None))]
        rids = [card["rid"] for card in cards]
        stamp = f"{day}T15:3%d:00+09:00"
        feed = {
            "date": day,
            "shifted_deadlines": {
                rids[0]: {"start_time": "15:50", "explicit_deadline": None, "deadline": "15:49", "updated_at": stamp % 4},
                rids[1]: {"start_time": "15:35", "explicit_deadline": "15:33", "deadline": "15:33", "updated_at": stamp % 0},
                rids[3]: {"start_time": "15:50", "explicit_deadline": None, "deadline": "15:49", "updated_at": stamp % 1},
            },
            "races": {
                rids[2]: {"start_time": "15:36", "deadline": "15:35", "fetched_at": stamp % 1, "lead_sec": 235},
                rids[3]: {"start_time": "15:38", "deadline": "15:37", "fetched_at": stamp % 3, "lead_sec": 235},
            },
        }
        lo.sync_shifted_deadlines(day, cards, feed)
        self.assertEqual([(c["start_time"], c["explicit_deadline"], c["deadline"]) for c in cards], [
            ("15:50", None, "15:49"), ("15:35", "15:33", "15:33"), ("15:36", None, "15:35"),
            ("15:38", None, "15:37"), ("15:40", None, "15:39")])

    def test_delay_survives_the_change_of_window(self):
        """Window 1 ends between the notice of a delay and the new T-4min. Window 2 must capture the race."""
        day = "2026-12-20"
        program_card = make_card(day=day, start_time="15:40")
        rid = program_card["rid"]
        delayed, cname = make_jra_odds_html(day=day, start_time="15:50", odds_updated="15:35")

        class Clock:
            now = datetime.fromisoformat(f"{day}T15:34:30+09:00")

        def sleep(seconds):
            Clock.now += timedelta(seconds=seconds)

        published = []

        def watch(folder, hours):
            real = lo.publish

            def publish(target, feed, details, **options):
                real(target, feed, details, git_push=False, status_out=options.get("status_out"))
                published.append((json.loads((target / "odds.json").read_bytes()), sorted(details)))

            with patch.object(lo, "datetime", wraps=datetime) as clock, \
                    patch.object(lo.time, "sleep", side_effect=sleep), \
                    patch.object(lo.time, "monotonic", side_effect=lambda: Clock.now.timestamp()), \
                    patch.object(lo, "load_program", return_value={}), \
                    patch.object(lo, "build_race_cards", side_effect=lambda *_: [dict(program_card)]), \
                    patch.object(lo, "discover_odds3t_cnames", return_value={rid: cname}), \
                    patch.object(lo.jra, "jra_request", return_value=delayed), \
                    patch.object(lo, "publish", side_effect=publish), \
                    patch.object(lo, "write_github_output") as output, \
                    patch.object(sys, "argv", ["live_odds.py", "--publish", str(folder), "--max-hours", str(hours)]), \
                    patch("builtins.print"):
                clock.now.side_effect = lambda _tz=None: Clock.now
                lo.main()
            return output.call_args.args

        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(watch(Path(tmp), 4 / 60), ("finished", "false"))
            self.assertEqual(len(published), 1)  # The note is sent once, without any odds.
            note, details = published[0]
            self.assertEqual((note["races"], details), ({}, []))
            self.assertEqual({k: v for k, v in note["shifted_deadlines"][rid].items() if k != "updated_at"},
                             {"start_time": "15:50", "explicit_deadline": None, "deadline": "15:49"})
            self.assertEqual(note["updated_at"], note["shifted_deadlines"][rid]["updated_at"])
            self.assertEqual(watch(Path(tmp), 1), ("finished", "true"))
        feed, details = published[-1]
        self.assertEqual((len(published), details), (2, [rid]))
        self.assertEqual(feed["races"][rid]["deadline"], "15:49")
        self.assertIn(feed["races"][rid]["lead_sec"], range(240, 271))
        self.assertNotIn("shifted_deadlines", feed)

    def test_a_start_before_dawn_keeps_the_first_races(self):
        """The morning starts can come hours late. An earlier one waits, without a request to JRA."""
        day = "2026-12-20"
        races = [make_card(day=day, rno=1, start_time="09:40"), make_card(day=day, rno=12, start_time="16:25")]

        def start(at, drawn="00:00"):
            now = datetime.fromisoformat(f"{day}T{at}:00+09:00")
            events = []

            def log(name):
                events.append(f"{now:%H:%M} {name}")

            def sleep(seconds):
                nonlocal now
                now += timedelta(seconds=seconds)

            def capture(day, cards, cnames, feed, details, **_):
                for card in cards:
                    deadline = lo.deadline_dt(day, card["deadline"])
                    if lo.due_for_capture(deadline, now, feed["races"].get(card["rid"]), card["deadline"]):
                        lead = (deadline - now).total_seconds()
                        feed["races"][card["rid"]] = {"deadline": card["deadline"], "lead_sec": lead}
                        log(f"{card['number']}R")
                return []

            with tempfile.TemporaryDirectory() as tmp, \
                    patch.object(lo, "datetime", wraps=datetime) as clock, \
                    patch.object(lo.time, "sleep", side_effect=sleep), \
                    patch.object(lo.time, "monotonic", side_effect=lambda: now.timestamp()), \
                    patch.object(lo, "load_program", return_value={}), \
                    patch.object(lo, "build_race_cards", side_effect=lambda *_: [
                        dict(r) for r in (races if f"{now:%H:%M}" >= drawn else races[1:])]), \
                    patch.object(lo, "discover_odds3t_cnames", side_effect=lambda *_: log("links") or {}), \
                    patch.object(lo.subprocess, "run", side_effect=lambda cmd, **_: log(cmd[3])), \
                    patch.object(lo, "capture_due_races", side_effect=capture), \
                    patch.object(lo, "write_github_output", side_effect=lambda _, value: log(f"finished={value}")), \
                    patch.object(sys, "argv", ["live_odds.py", "--publish", tmp]), \
                    patch("builtins.print"):
                clock.now.side_effect = lambda _tz=None: now
                lo.main()
            return events

        # Three windows cannot reach the last race from here. A later start takes the day.
        self.assertEqual(start("00:31"), ["00:31 finished=true"])
        self.assertEqual(start("02:24"), ["07:36 finished=false"])
        self.assertEqual(start("07:36"), ["08:25 jra-weights.yml", "08:25 links", "09:35 1R", "12:48 finished=false"])
        self.assertEqual(start("12:48"), ["15:10 jra-weights.yml", "15:10 links", "16:20 12R", "16:20 finished=true"])
        # A late start loses no time.
        self.assertEqual(start("09:34"), ["09:34 links", "09:35 1R", "14:46 finished=false"])
        # Only the main race was published at first. The cards added during the wait are watched too.
        self.assertEqual(start("05:10", drawn="05:17"),
                         ["08:25 jra-weights.yml", "08:25 links", "09:35 1R", "10:22 finished=false"])

    def test_a_waiting_watch_reads_the_racecards_on_main(self):
        day = "2026-12-20"
        old, new = ({"days": {day: {"06": [{"rid": rid}]}}} for rid in ("old", "new"))
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(lo.subprocess, "check_output", return_value=json.dumps(new)) as request:
            path = Path(tmp, "today_races.json")
            path.write_text(json.dumps(old))
            self.assertEqual(lo.load_program(day, path), old)
            request.assert_not_called()
            self.assertEqual(lo.load_program(day, path, latest=True), new)
            request.side_effect = subprocess.TimeoutExpired("gh", 15)
            self.assertEqual(lo.load_program(day, path, latest=True), old)

    def test_the_weight_watch_does_not_stop_the_odds(self):
        for error in (FileNotFoundError(), subprocess.CalledProcessError(1, "gh"), subprocess.TimeoutExpired("gh", 20)):
            with patch.object(lo.subprocess, "run", side_effect=error), patch("builtins.print") as log:
                lo.start_weight_watch()
            self.assertIn("::warning::", log.call_args.args[0])

    def test_36_full_gate_18h_races_stay_far_below_500kib_gzip_and_prune_stale(self):
        rng = random.Random(20261220)
        day = "2026-12-20"
        feed = {"date": day, "updated_at": f"{day}T16:22:00+09:00", "target_lead_sec": 180, "races": {}}
        details = {}
        for idx in range(36):
            jyo = ("06", "07", "09")[idx // 12]
            rno = (idx % 12) + 1
            rid = f"2026{jyo}0506{rno:02d}"
            t_arr = [rng.randint(15, 2500000) for _ in range(18 * 17 * 16)]
            feed["races"][rid] = {
                "venue": jyo, "number": rno, "n": 18,
                "horses": list(range(1, 19)), "scratched": [],
                "start_time": "15:40", "deadline": "15:39",
                "odds_updated": "15:36", "fetched_at": f"{day}T15:36:05+09:00",
                "lead_sec": 175, "valid_count": 4896, "total_count": 4896,
                "file": f"odds/{rid}.json",
                "win_place": {"odds_updated": "15:36", "paid": 3, "win": [rng.randint(10, 9999) for _ in range(18)],
                              "place": [rng.randint(10, 9999) for _ in range(36)]},
            }
            details[rid] = {
                "date": day, "rid": rid, "venue": jyo, "number": rno,
                "n": 18, "horses": list(range(1, 19)),
                "hids": [f"202310{u:04d}" for u in range(1, 19)],
                "scratched": [], "start_time": "15:40", "deadline": "15:39",
                "odds_updated": "15:36", "fetched_at": f"{day}T15:36:05+09:00",
                "lead_sec": 175, "scale": 10, "t": t_arr,
            }

        with tempfile.TemporaryDirectory() as tmp:
            pub = Path(tmp)
            stale = pub / "odds" / "202606050501.json"
            stale.parent.mkdir(parents=True, exist_ok=True)
            stale.write_text("{}", encoding="utf-8")

            sizes = lo.publish(pub, feed, details, git_push=False)
            self.assertFalse(stale.exists(), "Stale race odds file from prior date must be pruned")
            self.assertLess(sizes["odds.json"], 50 * 1024)
            for name, sz in sizes.items():
                self.assertLess(sz, 500 * 1024, f"{name} exceeded 500 KiB gzip")
            # Re-verify actual written files on disk
            for p in [pub / "odds.json", *sorted((pub / "odds").glob("*.json"))]:
                gz = len(gzip.compress(p.read_bytes(), mtime=0))
                self.assertLess(gz, 500 * 1024, f"On-disk {p.name} exceeded 500 KiB gzip")

    def test_captures_and_details_of_another_run_are_kept(self):
        day = "2026-12-20"

        def git(folder, *args):
            return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True,
                                  encoding="utf-8").stdout

        def capture(rid, clock, mark):
            return {rid: {"fetched_at": f"{day}T{clock}+09:00", "file": f"odds/{rid}.json"}}, {rid: {"mark": mark}}

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            remote = root / "remote.git"
            git(root, "init", "-q", "--bare", "-b", "jra-odds", str(remote))
            folders = [root / "one", root / "two"]
            for i, folder in enumerate(folders):
                git(root, "clone", "-q", str(remote), str(folder))
                for key, value in (("user.name", "test"), ("user.email", "test@example.com"), ("commit.gpgsign", "false")):
                    git(folder, "config", key, value)
                if i == 0:
                    git(folder, "checkout", "-qB", "jra-odds")
                    git(folder, "commit", "-q", "--allow-empty", "-m", "seed")
                    git(folder, "push", "-q", "origin", "jra-odds")
            # The second run captures one race while the branch is unreachable, and another after it moved.
            runs = [(folders[1], capture("202609050601", "10:00:00", "two"), False),
                    (folders[0], capture("202609050602", "10:30:00", "one"), True),
                    (folders[1], capture("202609050603", "11:00:00", "two"), True)]
            feeds = {folder: {"date": day, "races": {}} for folder in folders}
            for folder, (row, detail), online in runs:
                feeds[folder]["races"].update(row)
                if not online:
                    remote.rename(root / "away.git")
                status = {}
                with patch("time.sleep"), patch("builtins.print"):
                    lo.publish(folder, feeds[folder], detail, force_push=True, status_out=status)
                if not online:
                    (root / "away.git").rename(remote)
                self.assertEqual(status["pushed"], online)
            races = json.loads(git(remote, "show", "jra-odds:odds.json"))["races"]
            self.assertEqual(sorted(races), ["202609050601", "202609050602", "202609050603"])
            marks = [json.loads(git(remote, "show", f"jra-odds:odds/{rid}.json"))["mark"] for rid in sorted(races)]
            self.assertEqual(marks, ["two", "one", "two"])

    def test_interrupted_merge_does_not_bring_back_an_old_detail_file(self):
        day, rid = "2026-12-20", "202609050601"

        def git(folder, *args):
            return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True,
                                  encoding="utf-8").stdout

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            remote = root / "remote.git"
            git(root, "init", "-q", "--bare", "-b", "jra-odds", str(remote))
            git(root, "init", "-q", "-b", "jra-odds", str(root / "seed"))
            identity = ("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")
            git(root / "seed", *identity, "commit", "-q", "--allow-empty", "-m", "seed")
            git(root / "seed", "push", "-q", str(remote), "jra-odds")
            feeds = {}
            for name, clock in (("late", "10:01:00"), ("early", "10:00:00")):
                git(root, "clone", "-q", str(remote), str(root / name))
                for key, value in (("user.name", "test"), ("user.email", "test@example.com"), ("commit.gpgsign", "false")):
                    git(root / name, "config", key, value)
                feeds[name] = {"date": day, "races": {rid: {"fetched_at": f"{day}T{clock}+09:00"}}}
            real = data_branch.git
            failed = []

            def fail_once(folder, *args, **options):
                if args[0] == "reset" and not failed:
                    failed.append(args)
                    return subprocess.CompletedProcess(args, 124, b"", b"")
                return real(folder, *args, **options)

            with patch("time.sleep"), patch("builtins.print"), patch("data_branch.git", side_effect=fail_once):
                status = {}
                lo.publish(root / "late", feeds["late"], {rid: {"mark": "late"}}, status_out=status)
                self.assertTrue(status["pushed"])
                lo.publish(root / "early", feeds["early"], {rid: {"mark": "early"}}, status_out=status)
                self.assertFalse(status["pushed"])
                lo.publish(root / "early", feeds["early"], {}, force_push=True, status_out=status)
                self.assertTrue(status["pushed"])
            self.assertEqual(json.loads(git(remote, "show", "jra-odds:odds.json"))["races"], feeds["late"]["races"])
            self.assertEqual(json.loads(git(remote, "show", f"jra-odds:odds/{rid}.json")), {"mark": "late"})

    def test_merge_keeps_delays_until_the_race_is_captured(self):
        day = "2026-12-20"

        def note(deadline, clock):
            return {"start_time": deadline, "explicit_deadline": None, "deadline": deadline,
                    "updated_at": f"{day}T{clock}+09:00"}

        def row(deadline, clock, lead):
            return {"deadline": deadline, "fetched_at": f"{day}T{clock}+09:00", "lead_sec": lead}

        mine = {"date": day, "updated_at": None, "races": {"r3": row("15:49", "15:45:00", 240)},
                "shifted_deadlines": {"r1": note("15:49", "15:35:00"), "r2": note("15:49", "15:35:00")}}
        theirs = {"date": day, "updated_at": None,
                  "races": {"r4": row("15:20", "15:16:00", 240), "r5": row("15:30", "15:27:00", 180)},
                  "shifted_deadlines": {"r2": note("15:55", "15:45:00"), "r3": note("15:49", "15:35:00"),
                                        "r4": note("15:40", "15:18:00"), "r5": note("15:33", "15:20:00")}}
        before = json.dumps(mine)
        merged, taken = data_branch.merge(mine, theirs)
        self.assertEqual(json.dumps(mine), before)
        self.assertEqual(taken, {"r4", "r5"})
        # r3 is captured for the noted deadline and r5 after the note. r4 moved again after its capture.
        self.assertEqual({rid: shift["deadline"] for rid, shift in merged["shifted_deadlines"].items()},
                         {"r1": "15:49", "r2": "15:55", "r4": "15:40"})
        mine["shifted_deadlines"] = {"r3": note("15:49", "15:35:00")}
        self.assertNotIn("shifted_deadlines", data_branch.merge(mine, {"races": {}})[0])

    def test_push_that_hangs_is_tried_again(self):
        hang = subprocess.TimeoutExpired("git push", 90)
        with patch("data_branch.subprocess.run", side_effect=[hang, None]) as run, \
                patch("time.sleep") as pause, patch("builtins.print"):
            data_branch.push_commit(Path("unused"), "jra-weights")
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [90, 90])
        self.assertEqual(pause.call_count, 1)
        with patch("data_branch.subprocess.run", side_effect=[hang] * 3) as run, \
                patch("time.sleep"), patch("builtins.print"), self.assertRaises(subprocess.TimeoutExpired):
            data_branch.push_commit(Path("unused"), "jra-weights")
        self.assertEqual(run.call_count, 3)

    def test_failure_backoff_and_closed_terminal_prevent_rate_block_spin(self):
        day = "2026-06-05"
        card = {
            "rid": "202606050611",
            "venue": "06",
            "number": 11,
            "start_time": "15:40",
            "explicit_deadline": None,
            "deadline": "15:39",
            "result": None,
            "horses": [{"u": u, "hid": f"202310{u:04d}", "name": f"テスト馬{u}"} for u in range(1, 7)],
        }
        cname = "pw158ou0006202605061120260605/AA"
        cnames = {card["rid"]: cname}
        feed = {"date": day, "updated_at": None, "target_lead_sec": 180, "races": {}}
        details = {}
        failures = {}
        calls = 0

        def failing_req(*_a, **_k):
            nonlocal calls
            calls += 1
            return None

        t0 = datetime.fromisoformat(f"{day}T15:36:00+09:00")
        lo.capture_due_races(day, [card], cnames, feed, details, now_fn=lambda: t0, requester=failing_req, pause=0.0, failures=failures)
        self.assertEqual(calls, 1)
        self.assertAlmostEqual(lo.next_wait_seconds(day, [card], feed, t0, failures), 30.0, delta=0.5)
        # Within 30s cooldown, must NOT re-request JRA.
        t_soon = datetime.fromisoformat(f"{day}T15:36:10+09:00")
        lo.capture_due_races(day, [card], cnames, feed, details, now_fn=lambda: t_soon, requester=failing_req, pause=0.0, failures=failures)
        self.assertEqual(calls, 1)
        # After MAX_FAILED_ATTEMPTS total failed attempts, race is removed from wait queue.
        t_last = t0
        for step in range(1, lo.MAX_FAILED_ATTEMPTS):
            t_last = t0 + timedelta(seconds=31 * step)
            lo.capture_due_races(day, [card], cnames, feed, details, now_fn=lambda t=t_last: t, requester=failing_req, pause=0.0, failures=failures)
        self.assertEqual(calls, lo.MAX_FAILED_ATTEMPTS)
        self.assertIsNone(lo.next_wait_seconds(day, [card], feed, t_last, failures))

        # Closed odds page immediately terminates waiting for that race.
        closed_html, closed_cname = make_jra_odds_html(
            day=day,
            start_time="15:40",
            odds_updated="15:39",
            closed=True,
            horses=[(u, f"テスト馬{u}") for u in range(1, 7)],
        )
        failures_closed = {}
        lo.capture_due_races(
            day, [card], {card["rid"]: closed_cname}, feed, details,
            now_fn=lambda: t0,
            requester=lambda *_a, **_k: closed_html,
            pause=0.0,
            failures=failures_closed,
        )
        self.assertIsNone(lo.next_wait_seconds(day, [card], feed, t0, failures_closed))

    def test_rate_block_with_remaining_races_pauses_before_the_next_window(self):
        # The windows and their handover would otherwise ask JRA again within a minute, all day long.
        self.assertEqual(self.run_until_rate_block("15:00:00"), ([lo.RATE_BLOCK_PAUSE_SEC], ("finished", "false")))
        self.assertGreaterEqual(lo.RATE_BLOCK_PAUSE_SEC, 600)
        # The last sale closes during the pause, so no window is left to start.
        self.assertEqual(self.run_until_rate_block("15:35:00"), ([lo.RATE_BLOCK_PAUSE_SEC], ("finished", "true")))
        # The pause never outlasts the window of the job.
        self.assertEqual(self.run_until_rate_block("15:30:00", max_hours="0.1"), ([360.0], ("finished", "false")))

    def run_until_rate_block(self, clock_time, max_hours="1"):
        day = "2026-12-20"
        card = make_card(day=day, start_time="15:40")
        now = datetime.fromisoformat(f"{day}T{clock_time}+09:00")
        start, slept = now, []

        def sleep(seconds):
            nonlocal now
            slept.append(seconds)
            now += timedelta(seconds=seconds)

        def hit_block(*_a, **_k):
            lo.jra._RATE_BLOCKED = True
            return 0

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(lo, "datetime", wraps=datetime) as clock, \
                patch.object(lo.time, "monotonic", side_effect=lambda: (now - start).total_seconds()), \
                patch.object(lo.time, "sleep", side_effect=sleep), \
                patch.object(lo, "load_program", return_value={}), \
                patch.object(lo, "build_race_cards", return_value=[card]), \
                patch.object(lo, "discover_odds3t_cnames", return_value={card["rid"]: "pw158/00"}), \
                patch.object(lo, "capture_due_races", side_effect=hit_block), \
                patch.object(lo, "write_github_output") as output, \
                patch.object(sys, "argv", ["live_odds.py", "--publish", tmp, "--max-hours", max_hours]), \
                patch("builtins.print"):
            clock.now.side_effect = lambda _tz=None: now
            prev_blocked = lo.jra._RATE_BLOCKED
            try:
                lo.jra._RATE_BLOCKED = False
                lo.main()
            finally:
                lo.jra._RATE_BLOCKED = prev_blocked
        return slept, output.call_args.args


if __name__ == "__main__":
    unittest.main()
