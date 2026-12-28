#!/usr/bin/env python3
"""100% Official JRA data collector using www.jra.go.jp/JRADB/ public endpoints.

Collects multi-year official JRA race results, entries, corner passing orders, lap times,
payouts, horse pedigrees (sire/damsire), and live weekend racecards (出馬表) into a compact
SQLite archive (.work/jra_history.sqlite) and exports jra/data/today_races.json.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html as html_lib
import http.client
import json
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from official import write_json
from race_snapshots import OBSERVATIONS, job_summary, record_snapshots

JST = timezone(timedelta(hours=9))
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

JYO_MAP = {
    "01": ("札幌", "北海道"),
    "02": ("函館", "北海道"),
    "03": ("福島", "東北"),
    "04": ("新潟", "甲信越"),
    "05": ("東京", "関東"),
    "06": ("中山", "関東"),
    "07": ("中京", "東海"),
    "08": ("京都", "関西"),
    "09": ("阪神", "関西"),
    "10": ("小倉", "九州"),
}

ALLOWANCE_MAP = {"★": 4, "▲": 3, "◇": 2, "△": 2, "☆": 1}

_TLS = threading.local()
_RATE_LOCK = threading.Lock()
_RATE_BLOCKED = False
_CONSEC_BLOCKS = 0


def _get_conn() -> http.client.HTTPSConnection:
    conn = getattr(_TLS, "conn", None)
    if conn is None:
        conn = http.client.HTTPSConnection("www.jra.go.jp", timeout=20)
        _TLS.conn = conn
    return conn


def _close_conn() -> None:
    conn = getattr(_TLS, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
        _TLS.conn = None


def jra_request(path: str, cname: str | None = None, retries: int = 3, pause: float = 0.0) -> str | None:
    global _RATE_BLOCKED, _CONSEC_BLOCKS
    if _RATE_BLOCKED:
        return None
    if pause > 0:
        time.sleep(pause)
    for attempt in range(retries):
        if _RATE_BLOCKED:
            return None
        try:
            conn = _get_conn()
            if cname is not None:
                body = urllib.parse.urlencode({"cname": cname})
                headers = {
                    "User-Agent": UA,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Referer": "https://www.jra.go.jp/",
                    "Accept-Encoding": "gzip",
                    "Connection": "keep-alive",
                }
                conn.request("POST", path, body=body, headers=headers)
            else:
                headers = {
                    "User-Agent": UA,
                    "Referer": "https://www.jra.go.jp/",
                    "Accept-Encoding": "gzip",
                    "Connection": "keep-alive",
                }
                conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.getheader("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            if resp.status == 200:
                with _RATE_LOCK:
                    _CONSEC_BLOCKS = 0
                if path == "/JRADB/accessD.html":
                    _TLS.denma_body_sha = hashlib.sha256(raw).hexdigest()
                if path == "/JRADB/accessS.html":
                    _TLS.result_body_sha = hashlib.sha256(raw).hexdigest()
                return raw.decode("cp932", errors="replace")
            if resp.status in (403, 429):
                _close_conn()
                with _RATE_LOCK:
                    _CONSEC_BLOCKS += 1
                    if _CONSEC_BLOCKS >= 4:
                        _RATE_BLOCKED = True
                        print("::warning::JRA endpoint rate limit detected (HTTP 403/429); stopping politely and saving progress.", flush=True)
                return None
            if resp.status in (404, 410):
                return None
            _close_conn()
            time.sleep(1.0 * (attempt + 1))
        except Exception:
            _close_conn()
            time.sleep(1.0 * (attempt + 1))
    return None


def strip_tags(s: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", html_lib.unescape(re.sub(r"<[^>]+>", " ", s))).split())


def unlinked_name(text: str) -> str:
    """Jockeys and trainers from outside JRA have no profile there. Their name stands in the racecard as plain text."""
    text = re.sub(r"[★▲◇△☆]|\([^)]*\)", " ", strip_tags(text)).strip()
    if re.fullmatch(r"(?:(?:[A-Z]&[A-Z]|[A-Z])[\.・])+[ァ-ヶー・]+|(?:[A-Z]&[A-Z]) [ァ-ヶー・]+|[^\W\d_]{1,6} [^\W\d_]{1,6}", text):
        return text
    if text:
        print(f"::warning::Racecard name not understood: {text[:40]}", flush=True)
    return ""


def unlinked_jockey(cell: str) -> str:
    named = re.search(r'<(p|div) class="jockey[^"]*">(.*?)</\1>', cell, re.S)
    return unlinked_name(named.group(2) if named else re.sub(
        r'<(p|div) class="(?:age|weight|rating)[^"]*">.*?</\1>', " ", cell, flags=re.S))


def unlinked_trainer(cell: str) -> str:
    """The name comes right before the stable."""
    named = re.search(r'>([^<>]*[^<>\s][^<>]*)(?:</\w+>\s*)?<span class="division">', cell)
    return unlinked_name(named.group(1) if named else "")


def parse_time_sec(s: str) -> float | None:
    s = s.strip()
    m = re.match(r"^(\d+):(\d{2}\.\d+)$", s)
    if m:
        return round(int(m.group(1)) * 60 + float(m.group(2)), 2)
    m = re.match(r"^(\d+\.\d+)$", s)
    if m:
        return round(float(m.group(1)), 2)
    return None


def cname_to_race_id(cname: str) -> tuple[str, str, str, int, int, int] | None:
    """Parse JRA cname like pw01sde1006202605011120261205/1B -> (race_id, race_date, jyo, kai, day, rno)."""
    m = re.match(r"pw01[sd]de\d{2}(\d{2})(\d{4})(\d{2})(\d{2})(\d{2})(\d{8})/", cname)
    if not m:
        return None
    jyo, yyyy, kai, day, rno, ymd = m.groups()
    race_id = f"{yyyy}{jyo}{kai}{day}{rno}"
    race_date = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
    return race_id, race_date, jyo, int(kai), int(day), int(rno)


def normalize_grade(icon_src: str, class_text: str, title: str) -> str:
    ic = icon_src.lower()
    if "icon_grade_g1" in ic or "icon_grade_jg1" in ic:
        return "G1"
    if "icon_grade_g2" in ic or "icon_grade_jg2" in ic:
        return "G2"
    if "icon_grade_g3" in ic or "icon_grade_jg3" in ic:
        return "G3"
    if "icon_grade_l" in ic:
        return "L"
    joined = f"{class_text} {title}"
    if "新馬" in joined:
        return "新馬"
    if "未勝利" in joined:
        return "未勝利"
    if "1勝クラス" in joined or "500万" in joined:
        return "1勝"
    if "2勝クラス" in joined or "1000万" in joined:
        return "2勝"
    if "3勝クラス" in joined or "1600万" in joined:
        return "3勝"
    if "オープン" in joined:
        return "OP"
    return "一般"


def parse_jra_header(cname: str, page_html: str) -> dict | None:
    parsed_id = cname_to_race_id(cname)
    if not parsed_id:
        return None
    race_id, race_date, jyo, kai, day, rno = parsed_id

    hm = re.search(r'<div class="race_header">(.*?)(?:</caption>|<thead|<tbody|<table)', page_html, re.S)
    block = hm.group(1) if hm else page_html

    header_text = strip_tags(block)
    tm = re.search(r"発走時刻\s*:\s*(\d{1,2})\s*時\s*(\d{2})\s*分", header_text)
    start_time = f"{int(tm.group(1)):02d}:{tm.group(2)}" if tm else ""
    cutoff = re.search(r"(?:発売|投票)締切(?:時刻)?\s*:?\s*(\d{1,2})\s*(?:時|:)\s*(\d{2})", header_text)
    deadline = f"{int(cutoff[1]):02d}:{cutoff[2]}" if cutoff else None

    wm = re.search(r'<li class="weather">.*?<span class="txt">([^<]+)</span>', block, re.S)
    weather = wm.group(1).strip() if wm else ""

    # Track condition (芝 or ダート)
    bm = re.search(r'<li class="(?:turf|durt|dirt)">.*?<span class="txt">([^<]+)</span>', block, re.S)
    track_cond = bm.group(1).strip() if bm else ""

    # Race name & grade icon
    rnm = re.search(r'<span class="race_name">(.*?)</span>\s*</span>\s*</h2>', block, re.S)
    if not rnm:
        rnm = re.search(r'<span class="race_name">(.*?)</span>', block, re.S)
    rn_raw = rnm.group(1) if rnm else ""
    gim = re.search(r'src="([^"]*icon_grade[^"]*)"', rn_raw)
    icon_src = gim.group(1) if gim else ""
    title = strip_tags(rn_raw)

    def cell(cls_name: str) -> str:
        cm = re.search(rf'<div class="cell {cls_name}">(.*?)</div>', block, re.S)
        return strip_tags(cm.group(1)) if cm else ""

    age_cond = cell("category")
    class_cond = cell("class")
    weight_cond = cell("weight")
    course_txt = cell("course")

    dist_m = re.search(r"([\d,]+)\s*メートル", course_txt)
    distance = int(dist_m.group(1).replace(",", "")) if dist_m else 0

    surface = "芝"
    if "障害" in age_cond or "障害" in title or "ジャンプ" in title or "ステープル" in title:
        surface = "障害"
    elif "ダート" in course_txt:
        surface = "ダート"
    elif "芝" in course_txt:
        surface = "芝"

    direction = ""
    if "直線" in course_txt:
        direction = "直線"
    elif "左" in course_txt:
        direction = "左"
    elif "右" in course_txt:
        direction = "右"

    grade = normalize_grade(icon_src, class_cond, title)

    pm = re.search(r"1着\s*([\d,]+)", strip_tags(block))
    prize1 = int(pm.group(1).replace(",", "")) if pm else 0

    return {
        "race_id": race_id,
        "race_date": race_date,
        "jyo": jyo,
        "kai": kai,
        "day": day,
        "rno": rno,
        "start_time": start_time,
        "deadline": deadline,
        "title": title,
        "grade": grade,
        "surface": surface,
        "direction": direction,
        "distance": distance,
        "weather": weather,
        "track_cond": track_cond or "良",
        "age_cond": age_cond,
        "weight_cond": weight_cond,
        "prize1": prize1,
        "result_cname": cname if "sde" in cname else "",
    }


def parse_jra_payouts(page_html: str) -> dict:
    """Read the visible fields in JRA's payout area, including aria-decorated rows."""
    area = re.search(
        r'<div class="refund_area(?: [^"]*)?"[^>]*>(.*?)(?=<div class="caution\b|</section>)',
        page_html, re.S,
    )
    if not area:
        return {}
    legs = {"単勝": 1, "複勝": 1, "枠連": 2, "ワイド": 2, "馬連": 2,
            "馬単": 2, "3連複": 3, "3連単": 3}
    payouts = {}
    for dl in re.findall(r"<dl(?:\s+[^>]*)?>(.*?)</dl>", area[1], re.S):
        label = re.search(r"<dt(?:\s+[^>]*)?>(.*?)</dt>", dl, re.S)
        kind = strip_tags(label[1]) if label else ""
        if kind not in legs:
            continue
        rows = re.split(r'<div class="line"[^>]*>', dl)[1:]
        for row in rows:
            def value(field):
                cell = re.search(rf'<div class="{field}"[^>]*>(.*?)</div>', row, re.S)
                return strip_tags(cell[1]) if cell else ""

            combo = re.sub(r"\s*-\s*", "-", value("num"))
            numbers = combo.split("-")
            if len(numbers) != legs[kind] or any(not re.fullmatch(r"[1-9][0-9]?", n) for n in numbers):
                continue
            limit = 8 if kind == "枠連" else 18
            if any(int(n) > limit for n in numbers) or (kind != "枠連" and len(set(numbers)) != len(numbers)):
                continue
            amount = re.fullmatch(r"([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\s*円?", value("yen"))
            if not amount:
                continue
            pay = int(amount[1].replace(",", ""))
            if pay <= 0:
                continue
            popularity = re.fullmatch(r"([0-9]+)\s*(?:番人気)?", value("pop"))
            payouts.setdefault(kind, []).append({"c": combo, "p": pay, "pop": int(popularity[1]) if popularity else None})
    return payouts


def keep_verified_payouts(result, previous):
    """A partial refresh must not erase a payout for the same result."""
    if not previous or not previous.get("payouts"):
        return result
    if result is None:
        return previous

    def identity(row):
        # The same result may be served under different JRA reference strings.
        race = cname_to_race_id(row.get("result_cname") or "")
        return (race, row.get("time"), sorted(row.get("starters") or []), row.get("exception"),
                sorted((p["fin"], p["u"]) for p in row["podium"]))

    if identity(result) != identity(previous):
        return result
    fresh = {kind: rows for kind, rows in (result.get("payouts") or {}).items() if rows}
    places = sorted((p["fin"], p["u"]) for p in result["podium"])
    if [rank for rank, _ in places] == [1, 2, 3] and "3連単" in fresh:
        winning = "-".join(str(u) for _, u in places)
        tickets = fresh["3連単"]
        if (len(tickets) != 1 or tickets[0].get("c") != winning
                or type(tickets[0].get("p")) is not int or tickets[0]["p"] <= 0):
            del fresh["3連単"]
    return {**result, "payouts": {**previous["payouts"], **fresh}}


def parse_jra_result(cname: str, page_html: str) -> tuple[dict, list[dict], list[tuple[str, str, str]], list[tuple[str, str, str]]] | None:
    """Parse official JRA result page.

    Returns (hdr, entries, horse_cnames[(hid, name, cname)], trainer_cnames[(tid, name, cname)]).
    """
    hdr = parse_jra_header(cname, page_html)
    if not hdr or hdr["distance"] <= 0:
        return None
    tables = re.findall(r"<table[^>]*>(.*?)</table>", page_html, re.S)
    if not tables:
        return None

    # Parse entries from T0
    tbody_m = re.search(r"<tbody>(.*?)</tbody>", tables[0], re.S)
    trs = re.findall(r"<tr[^>]*>(.*?)</tr>", tbody_m.group(1) if tbody_m else tables[0], re.S)

    entries: list[dict] = []
    horse_cnames: list[tuple[str, str, str]] = []
    trainer_cnames: list[tuple[str, str, str]] = []
    win_time: float | None = None
    timed_count = 0

    for tr in trs:
        if "<th" in tr and '<td class="place">' not in tr:
            continue

        def td_by_class(cls_name: str) -> str:
            m = re.search(rf'<td class="{cls_name}[^"]*">(.*?)</td>', tr, re.S)
            return m.group(1) if m else ""

        place_txt = strip_tags(td_by_class("place"))
        finish = int(place_txt) if place_txt.isdigit() else None
        finish_status = "" if finish is not None else place_txt

        waku_td = td_by_class("waku")
        wm = re.search(r"waku/(\d)\.png", waku_td)
        waku = int(wm.group(1)) if wm else 0

        num_txt = strip_tags(td_by_class("num"))
        if not num_txt.isdigit():
            continue
        umaban = int(num_txt)

        horse_td = td_by_class("horse")
        hm = re.search(r'accessU\.html\?CNAME=(pw01dud\d{2}(\d{10})/[0-9A-F]{2})[^>]*>(.*?)</a>', horse_td, re.S | re.I)
        if hm:
            h_cname, horse_id, horse_name = hm.group(1), hm.group(2), strip_tags(hm.group(3))
            horse_cnames.append((horse_id, horse_name, h_cname))
        else:
            horse_id = ""
            horse_name = strip_tags(horse_td)
        blinker = 1 if "icon_blinker" in horse_td else 0

        age_txt = strip_tags(td_by_class("age"))
        am = re.search(r"(牡|牝|せん)(\d+)", age_txt)
        sex = ("セ" if am.group(1) == "せん" else am.group(1)) if am else ""
        age = int(am.group(2)) if am else 0

        wt_txt = strip_tags(td_by_class("weight"))
        wt_m = re.search(r"(\d{2}\.\d)", wt_txt)
        wt_carried = float(wt_m.group(1)) if wt_m else None

        j_td = td_by_class("jockey")
        allowance = 0
        for sym, kg in ALLOWANCE_MAP.items():
            if sym in j_td:
                allowance = kg
                break
        jm = re.search(r"pw04kmk\d{2}(\d{4,5})/[0-9A-F]{2}'\);?\"?>(.*?)</a>", j_td, re.S | re.I)
        if jm:
            jockey_id = jm.group(1).zfill(5)
            jockey_name = strip_tags(jm.group(2))
        else:
            jockey_id = ""
            jockey_name = re.sub(r"[★▲◇△☆]", "", strip_tags(j_td)).strip()

        time_sec = parse_time_sec(strip_tags(td_by_class("time")))
        if time_sec is not None:
            timed_count += 1
            if finish == 1:
                win_time = time_sec

        # Corner passing positions from <td class="corner"><li>...</li>
        c_td = td_by_class("corner")
        c_nums = [int(x) for x in re.findall(r"<li[^>]*>(\d+)</li>", c_td)]
        c1_pos = c_nums[0] if c_nums else None
        c4_pos = c_nums[-1] if c_nums else None

        ft_txt = strip_tags(td_by_class("f_time"))
        last_3f = float(ft_txt) if re.match(r"^\d{2}\.\d$", ft_txt) else None

        hw_txt = strip_tags(td_by_class("h_weight"))
        hw = None
        hw_diff = None
        hwm = re.search(r"(\d{3,4})\s*\(([+-]?\d+)\)", hw_txt)
        if hwm:
            hw = int(hwm.group(1))
            hw_diff = int(hwm.group(2))
        else:
            hwm2 = re.search(r"(\d{3,4})", hw_txt)
            if hwm2:
                hw = int(hwm2.group(1))
                hw_diff = 0

        t_td = td_by_class("trainer")
        trm = re.search(r"(pw05cmk\d{2}(\d{4,5})/[0-9A-F]{2})'\);?\"?>(.*?)</a>", t_td, re.S | re.I)
        if trm:
            t_cname = trm.group(1)
            trainer_id = trm.group(2).zfill(5)
            trainer_name = strip_tags(trm.group(3))
            trainer_cnames.append((trainer_id, trainer_name, t_cname))
        else:
            trainer_id = ""
            trainer_name = strip_tags(t_td)

        pop_txt = strip_tags(td_by_class("pop"))
        pop = int(pop_txt) if pop_txt.isdigit() else None

        entries.append(
            {
                "race_id": hdr["race_id"],
                "umaban": umaban,
                "waku": waku,
                "finish": finish,
                "finish_status": finish_status,
                "horse_id": horse_id,
                "horse_name": horse_name,
                "sex": sex,
                "age": age,
                "weight_carried": wt_carried,
                "allowance": allowance,
                "jockey_id": jockey_id,
                "jockey_name": jockey_name,
                "trainer_id": trainer_id,
                "trainer_name": trainer_name,
                "horse_weight": hw,
                "weight_diff": hw_diff,
                "blinker": blinker,
                "time_sec": time_sec,
                "margin_sec": None,
                "last_3f": last_3f,
                "c1_pos": c1_pos,
                "c4_pos": c4_pos,
                "odds": None,
                "pop": pop,
            }
        )

    # Guard against provisional unfinalized results (require at least 3 timed finishers)
    if len(entries) < 3 or timed_count < 3:
        return None

    if win_time is not None:
        for e in entries:
            if e["time_sec"] is not None:
                e["margin_sec"] = round(max(0.0, e["time_sec"] - win_time), 2)

    # Extract lap times & first_3f / last_3f from T1 (ハロンタイム)
    laps: list[float] = []
    first_3f = None
    last_3f_race = None
    if len(tables) >= 2:
        t1_txt = strip_tags(tables[1])
        lm = re.search(r"ハロンタイム\s*([\d.\s-]+)", t1_txt)
        if lm:
            laps = [float(x) for x in re.findall(r"\d+\.\d", lm.group(1))]
            if len(laps) >= 3:
                # First 3F: sum of first 3 furlongs (adjust if distance is odd-hundred like 1300/1500/1700/1900/2100/2500)
                if hdr["distance"] % 200 == 0:
                    first_3f = round(sum(laps[:3]), 2)
                elif len(laps) >= 4:
                    first_3f = round(laps[0] + laps[1] + laps[2] + 0.5 * laps[3], 2)
                last_3f_race = round(sum(laps[-3:]), 2)
        f3m = re.search(r"3F\s*(\d{2}\.\d)", t1_txt)
        if f3m:
            last_3f_race = float(f3m.group(1))

    payouts = parse_jra_payouts(page_html)
    # Fill winner's win odds from 単勝 payout if available (reference only)
    for wp in payouts.get("単勝") or []:
        if wp["c"].isdigit():
            wu = int(wp["c"])
            for e in entries:
                if e["umaban"] == wu:
                    e["odds"] = round(wp["p"] / 100.0, 1)

    starters = sum(1 for e in entries if e["finish"] is not None or e["finish_status"] in ("中止", "失格"))
    hdr["n_starters"] = starters
    hdr["first_3f"] = first_3f
    hdr["last_3f"] = last_3f_race
    hdr["pace_diff"] = round(last_3f_race - first_3f, 2) if (first_3f and last_3f_race) else None
    hdr["payload"] = json.dumps(
        {"payouts": payouts, "laps": laps, "result_cname": cname},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hdr, entries, horse_cnames, trainer_cnames


def parse_jra_past_td(td: str) -> dict | None:
    """Parse one official JRA past-run cell (<td class="past p1..p4">) including NAR & overseas runs."""
    dm = re.search(r'<div class="date">(\d{4})年(\d{1,2})月(\d{1,2})日</div>', td)
    if not dm:
        return None
    rdate = f"{int(dm.group(1)):04d}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}"
    rcm = re.search(r'<div class="rc">(.*?)</div>', td, re.S)
    venue = strip_tags(rcm.group(1)) if rcm else ""
    rnm = re.search(r'<div class="name">(.*?)</div>', td, re.S)
    rname = strip_tags(rnm.group(1)) if rnm else ""
    gm = re.search(r"icon_grade_s_([a-z0-9]+)\.png", td, re.I)
    graw = gm.group(1).lower() if gm else ""
    gmap = {
        "g1": "G1", "jpn1": "G1", "jg1": "G1",
        "g2": "G2", "jpn2": "G2", "jg2": "G2",
        "g3": "G3", "jpn3": "G3", "jg3": "G3",
        "listed": "L", "l": "L",
    }
    grade = gmap.get(graw, "")
    if not grade:
        rc_m = re.search(r'<div class="r_class">(.*?)</div>', td, re.S)
        rctxt = strip_tags(rc_m.group(1)) if rc_m else ""
        if "新馬" in rctxt:
            grade = "新馬"
        elif "未勝利" in rctxt:
            grade = "未勝利"
        elif "1勝" in rctxt or "500万" in rctxt:
            grade = "1勝"
        elif "2勝" in rctxt or "1000万" in rctxt:
            grade = "2勝"
        elif "3勝" in rctxt or "1600万" in rctxt:
            grade = "3勝"
        elif "オープン" in rctxt or "OP" in rctxt:
            grade = "OP"
        else:
            grade = "一般"
    plm = re.search(r'<div class="place">(\d+)', td)
    fin = int(plm.group(1)) if plm else None
    mxm = re.search(r'<span class="max">(\d+)', td)
    n_st = int(mxm.group(1)) if mxm else 14
    ppm = re.search(r'<span class="pop">(\d+)', td)
    pop = int(ppm.group(1)) if ppm else None
    jm = re.search(r'<div class="jockey">(.*?)</div>', td, re.S)
    jname = strip_tags(jm.group(1)) if jm else ""
    wtm = re.search(r'<div class="weight">([\d.]+)', td)
    wt = float(wtm.group(1)) if wtm else None
    dsm = re.search(r'<span class="dist">(\d+)(芝|ダ|障)', td)
    dist = int(dsm.group(1)) if dsm else 0
    surf = {"芝": "芝", "ダ": "ダート", "障": "障害"}.get(dsm.group(2), "芝") if dsm else "芝"
    tm = re.search(r'<p class="time">(.*?)</p>', td)
    tsec = parse_time_sec(strip_tags(tm.group(1))) if tm else None
    cdm = re.search(r'<span class="condition">(.*?)</span>', td)
    cond = strip_tags(cdm.group(1)) if cdm else "良"
    rtm = re.search(r'<p class="rating">(\d+)', td)
    rating = int(rtm.group(1)) if rtm else None
    hwm = re.search(r'<p class="h_weight">(\d{3,4})', td)
    hw = int(hwm.group(1)) if hwm else None
    corners = [int(x) for x in re.findall(r'<li[^>]*title="\dコーナー通過順位"[^>]*>(\d+)</li>', td)]
    f3m = re.search(r'<div class="f3">\s*3F\s*([\d.]+)', td)
    l3 = float(f3m.group(1)) if f3m else None
    mgm = re.search(r'<p class="fin">.*?<span class="time">\(([+-]?[\d.]+)\)</span>', td, re.S)
    raw_mg = float(mgm.group(1)) if mgm else None
    # CRITICAL: for 1st-place winners, <span class="time"> is the winning margin over 2nd place -> deficit behind winner is 0.0!
    margin = 0.0 if fin == 1 else (max(0.0, raw_mg) if raw_mg is not None else None)
    return {
        "d": rdate,
        "v": venue,
        "nm": rname[:12],
        "gr": grade,
        "f": fin,
        "n": n_st,
        "pop": pop,
        "j": jname,
        "wt": wt,
        "dist": dist,
        "sf": surf,
        "t": tsec,
        "cd": cond,
        "rt": rating,
        "hw": hw,
        "c1": corners[0] if corners else None,
        "c4": corners[-1] if corners else None,
        "l3": l3,
        "mg": margin,
    }


def parse_jra_denma(cname: str, page_html: str) -> tuple[dict, list[dict], list[dict]] | None:
    """Parse official JRA live 出馬表 page (accessD.html) including all 4 past runs (NAR/overseas included)."""
    hdr = parse_jra_header(cname, page_html)
    if not hdr:
        return None
    hdr["denma_cname"] = cname
    tables = re.findall(r"<table[^>]*>(.*?)</table>", page_html, re.S)
    if not tables:
        return None
    tbody_m = re.search(r"<tbody>(.*?)</tbody>", tables[0], re.S)
    trs = re.findall(r"<tr[^>]*>(.*?)</tr>", tbody_m.group(1) if tbody_m else tables[0], re.S)

    entries: list[dict] = []
    pedigrees: list[dict] = []
    scratched: list[dict] = []

    for tr in trs:
        if "<th" in tr and '<td class="waku">' not in tr:
            continue
        wm = re.search(r'<td class="waku[^"]*">.*?waku/(\d)\.png', tr, re.S)
        num_td_m = re.search(r'<td class="num[^"]*">(.*?)</td>', tr, re.S)
        if not num_td_m:
            continue
        num_td = num_td_m.group(1)
        uma_m = re.search(r"(\d+)", strip_tags(num_td))
        if not uma_m:
            continue
        waku = int(wm.group(1)) if wm else 0
        umaban = int(uma_m.group(1))

        htd_m = re.search(r'<td class="horse[^"]*">(.*?)</td>', tr, re.S)
        jtd_m = re.search(r'<td class="jockey[^"]*">(.*?)</td>', tr, re.S)

        # Explicitly detect scratches (出走取消) and exclusions (競走除外) before skipping rows
        # A cancellation in a past-run cell does not scratch this starter.
        current = tr.partition('<td class="past')[0]
        tr_plain = strip_tags(current)
        cancel_reason = None
        if "競走除外" in tr_plain or "除外" in strip_tags(num_td):
            cancel_reason = "除外"
        elif "出走取消" in tr_plain or "取消" in strip_tags(num_td) or re.search(r'class="[^"]*cancel', current, re.I):
            cancel_reason = "取消"
        if cancel_reason or not htd_m or not jtd_m:
            if htd_m:
                hm_c = re.search(r'accessU\.html\?CNAME=[^>]*>(.*?)</a>', htd_m.group(1), re.S | re.I)
                nm_c = re.search(r'<div class="name">(.*?)</div>', htd_m.group(1), re.S)
                sc_name = strip_tags(hm_c.group(1)) if hm_c else (strip_tags(nm_c.group(1)) if nm_c else "")
                if cancel_reason:
                    scratched.append({"u": umaban, "w": waku, "name": sc_name, "reason": cancel_reason})
            if not cancel_reason:
                print(f"::warning::Racecard {cname}: missing horse/jockey cell for horse {umaban}", flush=True)
                return None
            continue

        htd = htd_m.group(1)
        jtd = jtd_m.group(1)

        # Horse ID, name, blinker (icon may appear inside td.num or td.horse)
        hm = re.search(r'accessU\.html\?CNAME=(pw01dud\d{2}(\d{10})/[0-9A-F]{2})[^>]*>(.*?)</a>', htd, re.S | re.I)
        if hm:
            h_cname, horse_id, horse_name = hm.group(1), hm.group(2), strip_tags(hm.group(3))
        else:
            h_cname, horse_id = "", ""
            nm2 = re.search(r'<div class="name">(.*?)</div>', htd, re.S)
            horse_name = strip_tags(nm2.group(1)) if nm2 else ""
        blinker = 1 if ("icon_blinker" in num_td or "icon_blinker" in htd or "ブリンカー" in num_td or "ブリンカー" in htd) else 0

        # Live odds & pop (reference only! Single-digit favorites use <strong class="red">)
        odds = None
        pop = None
        om = re.search(r'<div class="odds_line">.*?<strong[^>]*>([\d.]+)</strong>', htd, re.S)
        if om:
            odds = float(om.group(1))
        pm = re.search(r'<span class="pop_rank">\((\d+)', htd, re.S)
        if pm:
            pop = int(pm.group(1))

        # Live horse weight (published ~1h before race; also supports debut weights without diff parens)
        hw = None
        hw_diff = None
        hwm = re.search(r'(\d{3,4})\s*kg\s*\(([+-]?\d+|前計不)\)', strip_tags(htd))
        if not hwm:
            hwm = re.search(r'class="[^"]*weight[^"]*"[^>]*>(\d{3,4})\s*\(([+-]?\d+|前計不)\)', htd)
        if hwm:
            hw = int(hwm.group(1))
            if re.match(r"^[+-]?\d+$", hwm.group(2)):
                hw_diff = int(hwm.group(2))
        else:
            hwm_solo = re.search(r'(\d{3,4})\s*kg', strip_tags(htd))
            if hwm_solo and 340 <= int(hwm_solo.group(1)) <= 640:
                hw = int(hwm_solo.group(1))

        # Trainer & stable
        trm = re.search(r"pw05cmk\d{2}(\d{4,5})/[0-9A-F]{2}'\);?\"?>(.*?)</a>", htd, re.S | re.I)
        trainer_id = trm.group(1).zfill(5) if trm else ""
        trainer_name = strip_tags(trm.group(2)) if trm else unlinked_trainer(htd)
        stm = re.search(r'<span class="division">\(([^)]+)\)</span>', htd)
        stable = stm.group(1).strip() if stm else ""

        # Sire & damsire
        sm = re.search(r'<li class="sire"><span>父：</span>(.*?)</li>', htd, re.S)
        sire_name = strip_tags(sm.group(1)) if sm else ""
        dsm = re.search(r'<span class="bloodmare">\(母の父：([^)]+)\)</span>', htd, re.S)
        damsire_name = strip_tags(dsm.group(1)) if dsm else ""

        # Sex, age, coat, weight carried, jockey, allowance, JRA pre-rating
        agm = re.search(r'<p class="age">(.*?)</p>', jtd, re.S)
        age_raw = strip_tags(agm.group(1)) if agm else ""
        am = re.search(r"(牡|牝|せん)(\d+)", age_raw)
        sex = ("セ" if am.group(1) == "せん" else am.group(1)) if am else ""
        age = int(am.group(2)) if am else 0
        coat = age_raw.split("/")[-1].strip() if "/" in age_raw else ""

        wtm = re.search(r'<p class="weight">(.*?)</p>', jtd, re.S)
        wt_raw = strip_tags(wtm.group(1)) if wtm else ""
        wfm = re.search(r"(\d{2}\.\d)", wt_raw)
        wt_carried = float(wfm.group(1)) if wfm else None

        allowance = 0
        for sym, kg in ALLOWANCE_MAP.items():
            if sym in jtd:
                allowance = kg
                break
        jm = re.search(r"pw04kmk\d{2}(\d{4,5})/[0-9A-F]{2}'\);?\"?>(.*?)</a>", jtd, re.S | re.I)
        jockey_id = jm.group(1).zfill(5) if jm else ""
        jockey_name = strip_tags(jm.group(2)) if jm else unlinked_jockey(jtd)

        rt_m = re.search(r'<div class="rating">.*?<span class="num">(\d+)</span>', jtd, re.S)
        pre_rating = int(rt_m.group(1)) if rt_m else None

        # Career record (W.2nd.3rd.out) & career prize money (万円)
        recm = re.search(r'<div class="cell result">\(([^)]+)\)</div>', htd)
        career_str = recm.group(1) if recm else ""
        winp_m = re.search(r'<div class="cell win"[^>]*title="([\d,]+)円"', htd)
        prize_man = int(int(winp_m.group(1).replace(",", "")) // 10000) if winp_m else None

        # Parse ALL 4 official past-run cells (<td class="past ...">)
        past_tds = re.findall(r'<td class="past[^"]*">(.*?)</td>', tr, re.S)
        if not past_tds:
            all_tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
            past_tds = all_tds[4:8]
        past_runs = [p for ptd in past_tds if (p := parse_jra_past_td(ptd))]

        if horse_id and sire_name:
            pedigrees.append(
                {
                    "horse_id": horse_id,
                    "horse_name": horse_name,
                    "horse_cname": h_cname,
                    "sire_name": sire_name,
                    "damsire_name": damsire_name,
                    "coat": coat,
                }
            )
        entries.append(
            {
                "umaban": umaban,
                "waku": waku,
                "horse_id": horse_id,
                "horse_name": horse_name,
                "sex": sex,
                "age": age,
                "weight_carried": wt_carried,
                "allowance": allowance,
                "jockey_id": jockey_id,
                "jockey_name": jockey_name,
                "trainer_id": trainer_id,
                "trainer_name": trainer_name,
                "stable": stable,
                "sire_name": sire_name,
                "damsire_name": damsire_name,
                "horse_weight": hw,
                "weight_diff": hw_diff,
                "blinker": blinker,
                "odds": odds,
                "pop": pop,
                "career": career_str,
                "prize_man": prize_man,
                "pre_rating": pre_rating,
                "past_runs": past_runs,
            }
        )

    if not entries:
        return None
    hdr["n_starters"] = len(entries)
    if scratched:
        hdr["scratched"] = scratched
    return hdr, entries, pedigrees


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA journal_mode=WAL;")
    con.execute("PRAGMA synchronous=NORMAL;")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS races (
            race_id TEXT PRIMARY KEY,
            race_date TEXT NOT NULL,
            jyo TEXT NOT NULL,
            kai INTEGER,
            day INTEGER,
            rno INTEGER,
            start_time TEXT,
            title TEXT,
            grade TEXT,
            surface TEXT,
            direction TEXT,
            distance INTEGER,
            weather TEXT,
            track_cond TEXT,
            age_cond TEXT,
            weight_cond TEXT,
            prize1 INTEGER,
            n_starters INTEGER,
            first_3f REAL,
            last_3f REAL,
            pace_diff REAL,
            payload TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_races_date ON races(race_date, race_id);

        CREATE TABLE IF NOT EXISTS entries (
            race_id TEXT NOT NULL,
            umaban INTEGER NOT NULL,
            waku INTEGER,
            finish INTEGER,
            finish_status TEXT,
            horse_id TEXT,
            horse_name TEXT,
            sex TEXT,
            age INTEGER,
            weight_carried REAL,
            allowance INTEGER,
            jockey_id TEXT,
            jockey_name TEXT,
            trainer_id TEXT,
            trainer_name TEXT,
            horse_weight INTEGER,
            weight_diff INTEGER,
            blinker INTEGER,
            time_sec REAL,
            margin_sec REAL,
            last_3f REAL,
            c1_pos INTEGER,
            c4_pos INTEGER,
            odds REAL,
            pop INTEGER,
            PRIMARY KEY (race_id, umaban)
        );
        CREATE INDEX IF NOT EXISTS idx_entries_horse ON entries(horse_id);
        CREATE INDEX IF NOT EXISTS idx_entries_jockey ON entries(jockey_id);
        CREATE INDEX IF NOT EXISTS idx_entries_trainer ON entries(trainer_id);

        CREATE TABLE IF NOT EXISTS horses (
            horse_id TEXT PRIMARY KEY,
            horse_name TEXT,
            horse_cname TEXT,
            sire_name TEXT,
            damsire_name TEXT,
            coat TEXT
        );

        CREATE TABLE IF NOT EXISTS trainers (
            trainer_id TEXT PRIMARY KEY,
            trainer_name TEXT,
            trainer_cname TEXT,
            stable TEXT
        );

        CREATE TABLE IF NOT EXISTS pre_race_snapshots (
            source TEXT NOT NULL,
            race_date TEXT NOT NULL,
            venue TEXT NOT NULL,
            rno INTEGER NOT NULL DEFAULT 0,
            fetched_at TEXT NOT NULL,
            deadline_at TEXT,
            source_ver TEXT,
            pre_deadline INTEGER NOT NULL,
            payload_sha TEXT NOT NULL,
            payload_gz BLOB NOT NULL,
            PRIMARY KEY (source, race_date, venue, rno, payload_sha)
        ) WITHOUT ROWID;
        """
    )
    con.execute(OBSERVATIONS)
    return con


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _jst_deadline_utc(race_date: str | None, hhmm: str | None) -> str | None:
    if not race_date or not hhmm or ":" not in str(hhmm):
        return None
    try:
        h, m = map(int, str(hhmm).strip().split(":")[:2])
        dt = datetime.fromisoformat(f"{race_date}T{h:02d}:{m:02d}:00").replace(tzinfo=JST)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except ValueError:
        return None



def upsert_race_and_entries(con: sqlite3.Connection, hdr: dict, entries: list[dict], horse_cnames, trainer_cnames):
    con.execute(
        """
        INSERT OR REPLACE INTO races (
            race_id, race_date, jyo, kai, day, rno, start_time, title, grade,
            surface, direction, distance, weather, track_cond, age_cond, weight_cond,
            prize1, n_starters, first_3f, last_3f, pace_diff, payload
        ) VALUES (
            :race_id, :race_date, :jyo, :kai, :day, :rno, :start_time, :title, :grade,
            :surface, :direction, :distance, :weather, :track_cond, :age_cond, :weight_cond,
            :prize1, :n_starters, :first_3f, :last_3f, :pace_diff, :payload
        )
        """,
        hdr,
    )
    con.executemany(
        """
        INSERT OR REPLACE INTO entries (
            race_id, umaban, waku, finish, finish_status, horse_id, horse_name, sex, age,
            weight_carried, allowance, jockey_id, jockey_name, trainer_id, trainer_name,
            horse_weight, weight_diff, blinker, time_sec, margin_sec, last_3f,
            c1_pos, c4_pos, odds, pop
        ) VALUES (
            :race_id, :umaban, :waku, :finish, :finish_status, :horse_id, :horse_name, :sex, :age,
            :weight_carried, :allowance, :jockey_id, :jockey_name, :trainer_id, :trainer_name,
            :horse_weight, :weight_diff, :blinker, :time_sec, :margin_sec, :last_3f,
            :c1_pos, :c4_pos, :odds, :pop
        )
        """,
        entries,
    )
    if horse_cnames:
        con.executemany(
            """
            INSERT INTO horses (horse_id, horse_name, horse_cname, sire_name, damsire_name, coat)
            VALUES (?, ?, ?, '', '', '')
            ON CONFLICT(horse_id) DO UPDATE SET
                horse_cname = CASE WHEN excluded.horse_cname != '' THEN excluded.horse_cname ELSE horses.horse_cname END,
                horse_name = CASE WHEN excluded.horse_name != '' THEN excluded.horse_name ELSE horses.horse_name END
            """,
            horse_cnames,
        )
    if trainer_cnames:
        con.executemany(
            """
            INSERT INTO trainers (trainer_id, trainer_name, trainer_cname, stable)
            VALUES (?, ?, ?, '')
            ON CONFLICT(trainer_id) DO UPDATE SET
                trainer_cname = CASE WHEN excluded.trainer_cname != '' THEN excluded.trainer_cname ELSE trainers.trainer_cname END
            """,
            trainer_cnames,
        )


def discover_jra_day_cnames(n_months: int) -> list[str]:
    """Walk JRA Official past-results archive month-by-month and return all pw01srl day cnames."""
    srl_set: set[str] = set()
    cur_cname = "pw01skl00999999/B3"
    visited_months: set[str] = set()

    for step in range(n_months):
        html = jra_request("/JRADB/accessS.html", cur_cname)
        if not html:
            break
        srls = re.findall(r"pw01srl[0-9A-Z]+/[0-9A-F]{2}", html, re.I)
        srl_set.update(srls)

        # Find current month YYYYMM from srls or cname
        cur_ym_m = re.search(r"pw01skl\d{2}(\d{6})/", cur_cname)
        if cur_ym_m:
            cur_ym = cur_ym_m.group(1)
        elif srls:
            # pw01srl10062026050120261205/72 -> last 8 digits before / are YYYYMMDD
            ym_m = re.search(r"(\d{6})\d{2}/", srls[0])
            cur_ym = ym_m.group(1) if ym_m else "999999"
        else:
            break
        visited_months.add(cur_ym)

        # Pick the immediately preceding month link (max YYYYMM < cur_ym)
        skl_full = re.findall(r"(pw01skl\d{2}(\d{6})/[0-9A-F]{2})", html, re.I)
        prev_cands = [(ym, cn) for cn, ym in skl_full if ym < cur_ym and ym not in visited_months]
        if not prev_cands:
            break
        prev_cands.sort(key=lambda x: x[0], reverse=True)
        cur_cname = prev_cands[0][1]
        if (step + 1) % 6 == 0 or step == n_months - 1:
            print(f"  archive walk: {step + 1}/{n_months} months, {len(srl_set)} venue-days found (at {cur_ym})", flush=True)

    return sorted(srl_set)


def fetch_results_for_days(
    con: sqlite3.Connection,
    day_cnames: list[str],
    workers: int = 3,
    pause: float = 0.25,
    max_races: int = 0,
) -> int:
    recent_floor = (datetime.now(JST).date() - timedelta(days=14)).isoformat()
    existing = set()
    missing_payout_keys: set[str] = set()
    for rid, rdate, n_st, raw_payload in con.execute("SELECT race_id, race_date, n_starters, payload FROM races"):
        needs_payout = False
        if rdate and rdate >= recent_floor and (n_st or 0) >= 3:
            try:
                pays = (json.loads(raw_payload or "{}").get("payouts") or {})
            except ValueError:
                pays = {}
            if not pays.get("3連単"):
                needs_payout = True
                missing_payout_keys.add(rid[:10])
        if not needs_payout:
            existing.add(rid)
    day_counts: dict[str, int] = defaultdict(int)
    for rid in existing:
        day_counts[rid[:10]] += 1

    # Filter day_cnames that already have 12 races cached, and sort NEWEST DATE FIRST across all 10 venues!
    todo_days_dated: list[tuple[str, str]] = []
    for dc in day_cnames:
        m = re.match(r"pw01srl\d{2}(\d{2})(\d{4})(\d{2})(\d{2})(\d{8})/", dc)
        if m:
            jyo, yyyy, kai, day, ymd = m.groups()
            key = f"{yyyy}{jyo}{kai}{day}"
            if day_counts.get(key, 0) >= 12 and key not in missing_payout_keys:
                continue
            todo_days_dated.append((ymd, dc))
        else:
            todo_days_dated.append(("00000000", dc))

    todo_days_dated.sort(key=lambda x: x[0], reverse=True)
    todo_days = [dc for _, dc in todo_days_dated]
    if max_races > 0:
        max_days = max(12, (max_races // 12) + 8)
        todo_days = todo_days[:max_days]

    if not todo_days:
        print("All venue-days already stored.", flush=True)
        return 0

    print(f"Listing races for {len(todo_days)} venue-days (newest-first across all 10 venues)...", flush=True)
    todo_sdes_dated: list[tuple[str, str]] = []

    def _list_day(dc: str) -> list[str]:
        html = jra_request("/JRADB/accessS.html", dc, pause=pause)
        if not html:
            return []
        return sorted(set(re.findall(r"pw01sde[0-9A-Z]+/[0-9A-F]{2}", html, re.I)))

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for sdes in ex.map(_list_day, todo_days):
            for sde in sdes:
                p = cname_to_race_id(sde)
                if p and p[0] not in existing:
                    todo_sdes_dated.append((p[1], sde))

    seen_sde = set()
    todo_sdes: list[str] = []
    for _, sde in sorted(todo_sdes_dated, key=lambda x: (x[0], x[1]), reverse=True):
        if sde not in seen_sde:
            seen_sde.add(sde)
            todo_sdes.append(sde)
    if max_races > 0:
        todo_sdes = todo_sdes[:max_races]
    if not todo_sdes:
        print("No new finalized races to fetch.", flush=True)
        return 0

    print(f"Fetching {len(todo_sdes)} official JRA race results...", flush=True)
    t0 = time.time()
    added = 0
    done = 0
    batch = []

    def _fetch_res(sde: str):
        html = jra_request("/JRADB/accessS.html", sde, pause=pause)
        if not html:
            return None
        return parse_jra_result(sde, html)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_fetch_res, sde) for sde in todo_sdes]
        for fut in as_completed(futs):
            done += 1
            res = fut.result()
            if res is not None:
                batch.append(res)
                added += 1
            if len(batch) >= 50:
                with con:
                    for hdr, ents, hcs, tcs in batch:
                        upsert_race_and_entries(con, hdr, ents, hcs, tcs)
                batch.clear()
            if done % 300 == 0 or done == len(todo_sdes):
                rate = done / max(0.1, time.time() - t0)
                print(f"  results: {done}/{len(todo_sdes)} checked, +{added} stored ({rate:.1f} req/s)", flush=True)

    if batch:
        with con:
            for hdr, ents, hcs, tcs in batch:
                upsert_race_and_entries(con, hdr, ents, hcs, tcs)
    return added


def fetch_trainer_stables(con: sqlite3.Connection, workers: int = 8, pause: float = 0.01):
    rows = con.execute(
        "SELECT trainer_id, trainer_cname FROM trainers WHERE (stable IS NULL OR stable = '') AND trainer_cname != ''"
    ).fetchall()
    if not rows:
        return
    print(f"Fetching {len(rows)} official JRA trainer affiliations (美浦/栗東)...", flush=True)

    def _job(item):
        tid, tc = item
        html = jra_request("/JRADB/accessC.html", tc, pause=pause)
        if not html:
            return tid, ""
        m = re.search(r"(美浦|栗東)", html)
        return tid, m.group(1) if m else ""

    updates = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for tid, st in ex.map(_job, rows):
            if st:
                updates.append((st, tid))
    if updates:
        with con:
            con.executemany("UPDATE trainers SET stable = ? WHERE trainer_id = ?", updates)
    print(f"Updated {len(updates)} trainer stables.", flush=True)


def fetch_horse_pedigrees(con: sqlite3.Connection, workers: int = 8, pause: float = 0.01, limit: int = 20000):
    """Fetch official sire/damsire/coat from JRA accessU.html, prioritizing most-recent & active horses."""
    rows = con.execute(
        """
        SELECT h.horse_id, h.horse_cname, COUNT(e.race_id) AS cnt, MAX(r.race_date) AS last_d
        FROM horses h
        JOIN entries e ON e.horse_id = h.horse_id
        JOIN races r ON r.race_id = e.race_id
        WHERE (h.sire_name IS NULL OR h.sire_name = '') AND h.horse_cname != ''
        GROUP BY h.horse_id
        ORDER BY cnt DESC, last_d DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    if not rows:
        print("All horses already have official sire/damsire pedigrees.", flush=True)
        return 0

    print(f"Fetching official pedigrees for {len(rows):,} horses...", flush=True)
    t0 = time.time()
    done = 0
    batch = []

    def _job(item):
        hid, hc = item[0], item[1]
        html = jra_request(f"/JRADB/accessU.html?CNAME={hc}", pause=pause)
        if not html:
            return None
        def fld(lbl: str) -> str:
            m = re.search(rf"<dt>{lbl}</dt>\s*<dd>(.*?)</dd>", html, re.S)
            return strip_tags(m.group(1)) if m else ""
        sire = fld("父")
        damsire = fld("母の父")
        coat = fld("毛色")
        return (sire, damsire, coat, hid)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_job, row) for row in rows]
        for fut in as_completed(futs):
            done += 1
            res = fut.result()
            if res and res[0]:
                batch.append(res)
            if len(batch) >= 200:
                with con:
                    con.executemany(
                        "UPDATE horses SET sire_name=?, damsire_name=?, coat=? WHERE horse_id=?",
                        batch,
                    )
                batch.clear()
            if done % 500 == 0 or done == len(rows):
                rate = done / max(0.1, time.time() - t0)
                print(f"  pedigrees: {done}/{len(rows)} ({rate:.1f} req/s)", flush=True)

    if batch:
        with con:
            con.executemany(
                "UPDATE horses SET sire_name=?, damsire_name=?, coat=? WHERE horse_id=?",
                batch,
            )
    have = con.execute("SELECT COUNT(*) FROM horses WHERE sire_name != ''").fetchone()[0]
    print(f"Official pedigree cache now has {have:,} horses.", flush=True)
    return done


def fetch_baba_info() -> dict[str, dict]:
    """Fetch official JRA Cushion Value (+diff), Turf/Dirt Moisture % (Goal & 4C), Rail Course (A-D), and live cond."""
    out: dict[str, dict] = {}
    name_to_jyo = {v[0]: k for k, v in JYO_MAP.items()}

    # 1. Official Cushion Value (_data_cushion.html)
    ch = jra_request("/keiba/baba/_data_cushion.html") or ""
    for m in re.finditer(r'<div id="rc([A-Z])" title="([^"]+)">(.*?)</div><!-- /\[#rc\1\] -->', ch, re.S):
        _, vname, blk = m.groups()
        jyo = name_to_jyo.get(vname.strip())
        if not jyo:
            continue
        units = re.findall(
            r'<div class="unit">.*?<div class="time">(.*?)</div>.*?<div class="cushion">([\d.]+)</div>',
            blk, re.S,
        )
        if units:
            cur = float(units[0][1])
            prev = float(units[1][1]) if len(units) >= 2 else None
            b = out.setdefault(jyo, {})
            b["cushion"] = cur
            if prev is not None:
                b["cushion_diff"] = round(cur - prev, 1)
            b["cushion_time"] = strip_tags(units[0][0])

    # 2. Official Moisture % (_data_moist.html: turf & dirt Goal / 4C + rain note)
    mh = jra_request("/keiba/baba/_data_moist.html") or ""
    for m in re.finditer(r'<div id="rc([A-Z])" title="([^"]+)">(.*?)</div><!-- /\[#rc\1\] -->', mh, re.S):
        _, vname, blk = m.groups()
        jyo = name_to_jyo.get(vname.strip())
        if not jyo:
            continue
        um = re.search(r'<div class="unit">(.*?)</div>\s*(?=<div class="unit">|$)', blk, re.S)
        if not um:
            continue
        u0 = um.group(1)
        b = out.setdefault(jyo, {})
        mt_m = re.search(r'<div class="time">(.*?)</div>', u0, re.S)
        if mt_m:
            b["moist_time"] = strip_tags(mt_m.group(1))
        tm = re.search(r'<div class="turf">(.*?)</div>', u0, re.S)
        dm = re.search(r'<div class="dirt">(.*?)</div>', u0, re.S)
        if tm:
            mg = re.search(r'class="mg"[^>]*>([\d.]+)<', tm.group(1))
            m4 = re.search(r'class="m4c"[^>]*>([\d.]+)<', tm.group(1))
            if mg:
                b["moist_t_g"] = float(mg.group(1))
                b["moisture"] = float(mg.group(1))  # backward-compatible alias
            if m4:
                b["moist_t_4c"] = float(m4.group(1))
        if dm:
            mg = re.search(r'class="mg"[^>]*>([\d.]+)<', dm.group(1))
            m4 = re.search(r'class="m4c"[^>]*>([\d.]+)<', dm.group(1))
            if mg:
                b["moist_d_g"] = float(mg.group(1))
            if m4:
                b["moist_d_4c"] = float(m4.group(1))
        nm = re.search(r"注記：([^<]+)", u0)
        if nm:
            ntxt = nm.group(1).strip()
            if "特になし" not in ntxt and "0.0ミリ" not in ntxt:
                b["note"] = ntxt

    # 3. Live weather / turf & dirt condition / rail course (accessJ.html + baba/index{,2,3}.html)
    jh = jra_request("/JRADB/accessJ.html", "pw01iwtS3/CD")
    if jh:
        try:
            jobj = json.loads(jh)
            smap = {"A": "/keiba/baba/index.html", "B": "/keiba/baba/index2.html", "C": "/keiba/baba/index3.html"}
            for k in jobj.get("kaisai_info") or []:
                jyo = name_to_jyo.get(k.get("jyoname", ""))
                if not jyo:
                    continue
                b = out.setdefault(jyo, {})
                b["weather"] = k.get("weather", "")
                b["ba_s"] = k.get("ba_s", "")
                b["ba_d"] = k.get("ba_d", "")
                b["decided"] = k.get("decided", "")
                bp = smap.get(k.get("sort"))
                if bp:
                    bh = jra_request(bp) or ""
                    rcm = re.search(r"使用コース\s*([A-D])\s*コース", strip_tags(bh))
                    if rcm:
                        b["course"] = rcm.group(1) + "コース"
        except Exception:
            pass
    return out


def cmd_backfill(args):
    con = init_db(args.db)
    day_cnames = discover_jra_day_cnames(args.months)
    print(f"Discovered {len(day_cnames)} official JRA venue-days across {args.months} months.", flush=True)
    fetch_results_for_days(con, day_cnames, workers=args.workers, pause=args.pause, max_races=args.max_races)
    fetch_trainer_stables(con, workers=args.workers, pause=args.pause)
    if args.with_pedigrees:
        fetch_horse_pedigrees(con, workers=args.workers, pause=args.pause, limit=args.pedigree_limit)
    n_races = con.execute("SELECT COUNT(*) FROM races").fetchone()[0]
    n_ents = con.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    n_h = con.execute("SELECT COUNT(*) FROM horses WHERE sire_name != ''").fetchone()[0]
    minmax = con.execute("SELECT MIN(race_date), MAX(race_date) FROM races").fetchone()
    print(f"DB summary: {n_races:,} races, {n_ents:,} entries, {n_h:,} pedigrees, range {minmax[0]}..{minmax[1]}", flush=True)
    con.close()


def cmd_pedigrees(args):
    con = init_db(args.db)
    fetch_trainer_stables(con, workers=args.workers, pause=args.pause)
    fetch_horse_pedigrees(con, workers=args.workers, pause=args.pause, limit=args.limit)
    con.close()


def cmd_daily(args):
    con = init_db(args.db)
    day_cnames = discover_jra_day_cnames(args.months)
    added = fetch_results_for_days(con, day_cnames, workers=args.workers, pause=args.pause)
    fetch_trainer_stables(con, workers=args.workers, pause=args.pause)
    fetch_horse_pedigrees(con, workers=args.workers, pause=args.pause, limit=args.pedigree_limit)
    n_races = con.execute("SELECT COUNT(*) FROM races").fetchone()[0]
    minmax = con.execute("SELECT MIN(race_date), MAX(race_date) FROM races").fetchone()
    print(f"Daily done (+{added} races). DB total: {n_races:,} races ({minmax[0]}..{minmax[1]})", flush=True)
    con.close()


class RacecardsUnavailable(RuntimeError):
    """The official site has not supplied a complete racecard set."""


def same_day_links(previous, day):
    """Reuse only the official locators. Every race must still be freshly retrieved."""
    links = {}
    for venue, races in previous.get("days", {}).get(day, {}).items():
        for card in races:
            link = card.get("dcn") or ""
            identity = cname_to_race_id(link)
            if (not link.startswith("pw01dde") or not identity or identity[1:3] != (day, venue)
                    or identity[0] != card.get("rid") or identity[-1] != card.get("rno")
                    or identity[0] in links):
                return []
            links[identity[0]] = link
    return sorted(links.values())


def official_card_links(args):
    d_idx = jra_request("/JRADB/accessD.html", "pw01dli00/F3")
    if not d_idx:
        raise RacecardsUnavailable("Could not retrieve the official racecard index.")
    drls = sorted(set(re.findall(r"pw01drl[0-9A-Z]+/[0-9A-F]{2}", d_idx, re.I)))
    if not drls:
        raise RacecardsUnavailable("The official index currently lists no racecard venues.")

    def _list_drl(drl: str) -> list[str]:
        h = jra_request("/JRADB/accessD.html", drl, pause=args.pause)
        if not h:
            return []
        return sorted(set(re.findall(r"pw01dde[0-9A-Z]+/[0-9A-F]{2}", h, re.I)))

    ddes: list[str] = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for drl, lst in zip(drls, ex.map(_list_drl, drls)):
            if not lst:
                raise RacecardsUnavailable(f"Official venue index {drl} has no available race links.")
            ddes.extend(lst)
    ddes = sorted(set(ddes))
    return ddes


def result_links(live_dates, workers, pause):
    s_idx = jra_request("/JRADB/accessS.html", "pw01sli00/AF")
    srls = sorted(set(re.findall(r"pw01srl[0-9A-Z]+/[0-9A-F]{2}", s_idx or "", re.I)))
    sde_by_rid: dict[str, str] = {}
    matching_srls = []
    for srl in srls:
        m = re.search(r"(\d{4})(\d{2})(\d{2})/", srl)
        if m and f"{m.group(1)}-{m.group(2)}-{m.group(3)}" in live_dates:
            matching_srls.append(srl)

    def _list_srl(srl: str) -> list[str]:
        h = jra_request("/JRADB/accessS.html", srl, pause=pause)
        return sorted(set(re.findall(r"pw01sde[0-9A-Z]+/[0-9A-F]{2}", h or "", re.I)))

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for lst in ex.map(_list_srl, matching_srls):
            for sde in lst:
                p = cname_to_race_id(sde)
                if p:
                    sde_by_rid[p[0]] = sde

    return sde_by_rid


def card_result(sde, rparsed):
    res_info = winner_meta = None
    rhdr, rents, _, _ = rparsed
    finished = sorted([x for x in rents if x["finish"] is not None], key=lambda x: (x["finish"], x["umaban"]))
    podium = [
        {
            "fin": e["finish"],
            "u": e["umaban"],
            "w": e["waku"],
            "name": e["horse_name"],
            "j": e["jockey_name"],
            "t": e["time_sec"],
            "l3": e["last_3f"],
            "pop": e["pop"],
        }
        for e in finished if e["finish"] <= 3
    ]
    if len(podium) >= 3:
        rp = json.loads(rhdr["payload"])
        res_info = {
            "podium": podium,
            "payouts": rp.get("payouts", {}),
            "first_3f": rhdr.get("first_3f"),
            "last_3f": rhdr.get("last_3f"),
            "result_cname": sde,
            "time": rhdr["start_time"],
            "starters": sorted([[e["umaban"], e["horse_id"]] for e in rents
                                if e["finish"] is not None or e["finish_status"] in ("中止", "失格")]),
            "exception": any(e["finish_status"] for e in rents),
        }
        w0 = finished[0]
        n_f = max(5, len(finished))
        c4_pct = (w0["c4_pos"] - 1.0) / max(1.0, n_f - 1.0) if w0.get("c4_pos") is not None else None
        winner_meta = {
            "waku": w0.get("waku") or 0,
            "is_front": (c4_pct <= 0.35) if c4_pct is not None else None,
        }
    return res_info, winner_meta


def race_conditions(card, final, published):
    """Weather and going to show. JRA clears both from a card once its race is over.

    The result page has the official pair. Until it can be read, keep the pair already published.
    """
    for weather, going in ((final.get("weather"), final.get("track_cond")),
                           (card.get("weather"), card.get("track_cond")),
                           (published.get("wth"), published.get("cond"))):
        if weather and going:
            return weather, going
    return "", card.get("track_cond") or "良"


def fill_missing_cards(ddes, days_out, published):
    """Add the last published card of each race that could not be read now, and count the rest by date.

    Runners have no numbers until the draw, about a day ahead: on a Friday only Saturday's cards are out.
    """
    fresh = {r["rid"] for venues in days_out.values() for races in venues.values() for r in races}
    kept = 0
    waiting: dict[str, int] = defaultdict(int)
    meetings: dict[tuple[str, str], bool] = {}
    for dde in ddes if fresh else ():
        rid, rdate, jyo, *_ = cname_to_race_id(dde)
        known = rid in fresh
        if not known and (rdate, rid) in published:
            days_out[rdate][jyo].append(published[rdate, rid])
            kept += 1
            known = True
        waiting[rdate] += not known
        meetings[rdate, jyo] = meetings.get((rdate, jyo), True) and known
    # A few early cards do not replace the last meetings, and mostly old cards are not an update.
    if not any(meetings.values()) or kept > len(fresh):
        raise RacecardsUnavailable(f"Retrieved {len(fresh)}/{len(ddes)} advertised racecards.")
    return kept, {day: n for day, n in waiting.items() if n}


def runs_sidecar_path(output: Path) -> Path:
    return output.with_name("today_runs.json")


def _strip_run_extras(runs: list[dict]) -> list[dict]:
    return [{k: v for k, v in rn.items() if k not in ("mg", "pop")} for rn in runs[:3]]


def _load_previous_runs(output: Path, old_cards: dict) -> dict[str, dict[str, list[dict]]]:
    prev: dict[str, dict[str, list[dict]]] = {}
    sidecar = runs_sidecar_path(output)
    if sidecar.is_file():
        try:
            raw = json.loads(sidecar.read_bytes())
            for rid, by_uma in (raw.get("races") or {}).items():
                if isinstance(by_uma, dict):
                    prev[str(rid)] = {
                        str(u): _strip_run_extras(rs)
                        for u, rs in by_uma.items()
                        if isinstance(rs, list) and rs
                    }
        except Exception:
            pass
    for venues in (old_cards.get("days") or {}).values():
        for races in venues.values():
            for race in races:
                rid = race.get("rid")
                if not rid or rid in prev:
                    continue
                by_uma = {}
                for h in race.get("horses") or []:
                    if h.get("runs"):
                        by_uma[str(h["u"])] = _strip_run_extras(h["runs"])
                if by_uma:
                    prev[str(rid)] = by_uma
    return prev


def cmd_racecard(args):
    """Fetch official live JRA racecards (accessD.html) + live cushion/moisture + any finished results -> today_races.json."""
    now_jst = datetime.now(JST)
    today_iso = now_jst.date().isoformat()
    old = json.loads(args.output.read_bytes()) if args.output.is_file() else {}
    prev_runs = _load_previous_runs(args.output, old)
    published = {(day, r.get("rid")): r for day, venues in old.get("days", {}).items()
                 for races in venues.values() for r in races}

    try:
        ddes = official_card_links(args)
        reused_index = False
    except RacecardsUnavailable:
        if not args.keep_existing or _RATE_BLOCKED or not old:
            raise
        ddes = same_day_links(old, today_iso)
        if not ddes:
            raise
        reused_index = True
        print("::warning::JRA index unavailable. Rechecking known official race links for today.", flush=True)
    print(f"Found {len(ddes)} official live racecards.", flush=True)

    live_dates = set()
    for dde in ddes:
        p = cname_to_race_id(dde)
        if p:
            live_dates.add(p[1])

    sde_by_rid = result_links(live_dates, args.workers, args.pause)

    baba_info = fetch_baba_info()

    snapshots_by_date: dict[str, tuple] = {}
    if args.db.exists() and live_dates:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from train_jra import build_latest_snapshots
            for rdate in sorted(live_dates):
                snapshots_by_date[rdate] = build_latest_snapshots(
                    args.db, before_date=rdate, with_course_biases=True
                )
        except Exception as exc:
            print(f"Note: walk-forward snapshot skipped ({exc})", flush=True)

    unnumbered: set[str] = set()

    def _fetch_one(dde: str):
        p = cname_to_race_id(dde)
        if not p:
            return None
        rid = p[0]
        dhtml = jra_request("/JRADB/accessD.html", dde, pause=args.pause)
        if not dhtml:
            return None
        fetched_at = _utc_now_iso()
        body_sha = getattr(_TLS, "denma_body_sha", None)
        dparsed = parse_jra_denma(dde, dhtml)
        if not dparsed:
            if (p[1], rid) not in published:
                unnumbered.add(dde)
            return None
        hdr, ents, peds = dparsed
        hdr["body_sha"] = body_sha
        res_info = None
        winner_meta = None
        final = {}
        sde = sde_by_rid.get(rid)
        if sde:
            rhtml = jra_request("/JRADB/accessS.html", sde, pause=args.pause)
            if rhtml:
                rparsed = parse_jra_result(sde, rhtml)
                if rparsed:
                    res_info, winner_meta = card_result(sde, rparsed)
                    final = rparsed[0]
        # Sync live weather / track condition from official accessJ baba_info for today's unfinished races
        if not res_info and hdr["race_date"] == today_iso:
            b = baba_info.get(hdr["jyo"])
            if b:
                if b.get("weather") and not hdr.get("weather"):
                    hdr["weather"] = b["weather"]
                live_cond = b.get("ba_d") if hdr["surface"] == "ダート" else b.get("ba_s")
                if live_cond in ("良", "稍重", "重", "不良"):
                    hdr["track_cond"] = live_cond
        return hdr, ents, peds, res_info, winner_meta, fetched_at, final

    days_out: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    runs_by_rid: dict[str, dict[str, list[dict]]] = {}
    winner_meta_by_rid: dict[str, dict] = {}
    all_peds: list[dict] = []
    snap_rows: list[tuple] = []

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        results = list(ex.map(_fetch_one, ddes))
        # A page that was served without numbered runners is waiting for the draw. Later runs read it again.
        missing = [i for i, res in enumerate(results) if res is None and ddes[i] not in unnumbered]
        # One unavailable page used to hold back every meeting until the next full run.
        if 0 < len(missing) < len(ddes) and not _RATE_BLOCKED:
            print(f"Retrying {len(missing)} missing official racecards.", flush=True)
            for i in missing:
                if _RATE_BLOCKED:
                    break
                results[i] = _fetch_one(ddes[i])
        for res in results:
            if res is None:
                continue
            hdr, ents, peds, res_info, winner_meta, fetched_at, final = res
            all_peds.extend(peds)
            rdate = hdr["race_date"]
            hist_snap_fn, bias_fn = snapshots_by_date.get(rdate, (None, None))
            jyo = hdr["jyo"]
            start = _jst_deadline_utc(rdate, hdr["start_time"])
            started = bool(start and fetched_at >= start)
            before = published.get((rdate, hdr["race_id"]), {}) if started else {}
            weather, going = race_conditions(hdr, final, before)
            # The career records go with them, and the features of a horse new to JRA start from its record.
            careers = {h["hid"]: h.get("car") for h in before.get("horses", []) if h.get("hid")}
            for e in ents:
                e["career"] = e["career"] or careers.get(e["horse_id"]) or ""
            if winner_meta:
                winner_meta_by_rid[hdr["race_id"]] = winner_meta
            horses_out = []
            race_runs: dict[str, list[dict]] = {}
            prior_race_runs = prev_runs.get(hdr["race_id"], {}) if started else {}
            for e in ents:
                # The history has no number for a jockey without a JRA profile, so the model learned such rides as
                # unknown. Their names are for the page only.
                known = e if e["jockey_id"] else {**e, "jockey_name": ""}
                snap = hist_snap_fn(known, hdr) if hist_snap_fn else None
                # Compact last 3 official runs (includes NAR & overseas!) written to today_runs.json sidecar
                compact_runs = [
                    {
                        "d": pr["d"][5:],  # MM-DD
                        "v": pr["v"],
                        "nm": pr["nm"][:8],
                        "gr": pr["gr"],
                        "f": pr["f"],
                        "n": pr["n"],
                        "dist": pr["dist"],
                        "sf": "ダ" if pr["sf"] == "ダート" else ("障" if pr["sf"] == "障害" else "芝"),
                        "l3": pr["l3"],
                    }
                    for pr in (e.get("past_runs") or [])[:3]
                ]
                if not compact_runs and prior_race_runs:
                    compact_runs = prior_race_runs.get(str(e["umaban"]), [])
                if compact_runs:
                    race_runs[str(e["umaban"])] = compact_runs
                h_obj = {
                    "u": e["umaban"],
                    "w": e["waku"],
                    "hid": e["horse_id"],
                    "name": e["horse_name"],
                    "sex": e["sex"],
                    "age": e["age"],
                    "wt": e["weight_carried"],
                    "alw": e["allowance"],
                    "jid": e["jockey_id"],
                    "j": e["jockey_name"],
                    "tid": e["trainer_id"],
                    "t": e["trainer_name"],
                    "st": e["stable"],
                    "sire": e["sire_name"],
                    "dsire": e["damsire_name"],
                    "hw": e["horse_weight"],
                    "hwd": e["weight_diff"],
                    "blk": e["blinker"],
                    "odds": e["odds"],
                    "pop": e["pop"],
                    "car": e["career"],
                    "snap": snap,
                }
                if e.get("pre_rating") is not None:
                    h_obj["rt"] = e["pre_rating"]
                horses_out.append(h_obj)
            if race_runs:
                runs_by_rid[hdr["race_id"]] = race_runs

            race_obj = {
                "biases": bias_fn(hdr) if bias_fn else [0.0] * 5,
                "rid": hdr["race_id"],
                "rno": hdr["rno"],
                "time": hdr["start_time"],
                "title": hdr["title"],
                "grade": hdr["grade"],
                "surf": hdr["surface"],
                "dir": hdr["direction"],
                "dist": hdr["distance"],
                "wth": weather,
                "cond": going,
                "age": hdr["age_cond"],
                "wtc": hdr["weight_cond"],
                "prize": hdr["prize1"],
                "dcn": hdr["denma_cname"],
                "fetched_at": fetched_at,
                "deadline": hdr.get("deadline"),
                "body_sha256": hdr["body_sha"],
                "history_before": rdate if hist_snap_fn else None,
                "horses": horses_out,
            }
            if hdr.get("scratched"):
                race_obj["scratched"] = hdr["scratched"]
            if res_info:
                race_obj["result"] = res_info
            elif any(h["odds"] is not None for h in horses_out):
                # The live weight feed replaces fetched_at, so the page needs the time of these odds separately.
                race_obj["odds_at"] = fetched_at
            days_out[rdate][jyo].append(race_obj)

            # A card read after the start is not a pre-race observation. Keeping one per visit also made the
            # nightly refit see new inputs until the next cards came out.
            if started:
                continue
            snap_payload = {
                "scheduled": hdr["start_time"],
                "body_sha256": hdr["body_sha"],
                "history_before": rdate if hist_snap_fn else None,
                "rid": hdr["race_id"],
                "context": [hdr["surface"], hdr["distance"], hdr["grade"], hdr["direction"],
                            hdr["prize1"], hdr["weight_cond"]],
                "entries": [[e[k] for k in ("umaban", "waku", "horse_id", "jockey_id", "trainer_id", "sex",
                                           "age", "weight_carried", "allowance", "blinker", "stable",
                                           "horse_weight", "weight_diff", "sire_name", "damsire_name")] for e in ents],
                "cond": hdr["track_cond"] or "",
                "wth": hdr["weather"] or "",
                "scratched": hdr.get("scratched") or [],
            }
            snap_rows.append((
                "jra_denma", rdate, jyo, hdr["rno"], fetched_at,
                _jst_deadline_utc(rdate, hdr.get("deadline")),
                hdr.get("denma_cname") or "", snap_payload,
            ))

    if baba_info:
        baba_at = _utc_now_iso()
        baba_date = today_iso if today_iso in days_out else (sorted(days_out.keys())[-1] if days_out else today_iso)
        for jyo, b_obj in baba_info.items():
            ver = b_obj.get("cushion_time") or b_obj.get("moist_time") or b_obj.get("decided") or ""
            snap_rows.append(("jra_baba", baba_date, jyo, 0, baba_at, _jst_deadline_utc(baba_date, "09:50"), ver, b_obj))

    if args.db.exists():
        con = init_db(args.db)
        if all_peds:
            with con:
                con.executemany(
                    """
                    INSERT INTO horses (horse_id, horse_name, horse_cname, sire_name, damsire_name, coat)
                    VALUES (:horse_id, :horse_name, :horse_cname, :sire_name, :damsire_name, :coat)
                    ON CONFLICT(horse_id) DO UPDATE SET
                        sire_name = CASE WHEN excluded.sire_name != '' THEN excluded.sire_name ELSE horses.sire_name END,
                        damsire_name = CASE WHEN excluded.damsire_name != '' THEN excluded.damsire_name ELSE horses.damsire_name END,
                        coat = CASE WHEN excluded.coat != '' THEN excluded.coat ELSE horses.coat END
                    """,
                    all_peds,
                )
        added_snaps = record_snapshots(con, snap_rows)
        parsed = sum(res is not None for res in results)
        cards = [row for row in snap_rows if row[0] == "jra_denma"]
        pre_snaps = sum(bool(row[5] and row[4] < row[5]) for row in cards)
        complete = sum(bool(row[5] and row[4] < row[5] and all(
            isinstance(e[11], int) and 340 <= e[11] <= 640 for e in row[-1]["entries"]
        )) for row in cards)
        job_summary("JRA racecard snapshots",
                    f"requested={len(ddes)}, parsed={parsed}, before the start={len(cards)}, "
                    f"before known deadline={pre_snaps}, "
                    f"complete weights before deadline={complete}, new observations={added_snaps}")
        con.close()

    kept, waiting = fill_missing_cards(ddes, days_out, published)
    if kept or waiting:
        job_summary("JRA racecards published in part", f"{len(ddes)} advertised, {kept} kept from the previous "
                    f"publication, {sum(waiting.values())} still to come. Later runs will add them.")

    # Sort races by rno and attach strictly CAUSAL same-day earlier-race track bias per (date, jyo, surf)!
    for rdate in days_out:
        for jyo in days_out[rdate]:
            rlist = days_out[rdate][jyo]
            rlist.sort(key=lambda r: r["rno"])
            surf_acc: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0, 0])  # [n, in_w, out_w, fr_w, cl_w]
            for r in rlist:
                sf = r["surf"]
                st = surf_acc[sf]
                if st[0] > 0:
                    r["day_bias"] = {
                        "n": st[0],
                        "in_w": st[1],
                        "out_w": st[2],
                        "fr_w": st[3],
                        "cl_w": st[4],
                    }
                wm = winner_meta_by_rid.get(r["rid"])
                if wm:
                    st[0] += 1
                    if 1 <= wm["waku"] <= 3:
                        st[1] += 1
                    elif wm["waku"] >= 6:
                        st[2] += 1
                    if wm["is_front"] is True:
                        st[3] += 1
                    elif wm["is_front"] is False:
                        st[4] += 1

    if args.db.exists():
        # An addition to v3. The cards go out without it when it fails.
        try:
            from market_prior import attach
            scored, kept_scores = attach(args.db, days_out, published)
            print(f"Market scores: {scored} cards scored, {kept_scores} kept from the previous publication.", flush=True)
        except Exception as exc:
            print(f"::warning::Market scores not updated: {exc!r}", flush=True)

    total_r = sum(len(rs) for venues in days_out.values() for rs in venues.values())
    if reused_index:
        for other, venues in old["days"].items():
            if other != today_iso:
                days_out[other] = venues
        waiting.update({day: n for day, n in old.get("waiting", {}).items() if day != today_iso})
    sorted_dates = sorted(days_out)
    previous = {rid: r.get("result") for (_, rid), r in published.items()}
    runs_out: dict[str, dict[str, list[dict]]] = {}
    for venues in days_out.values():
        for races in venues.values():
            for race in races:
                after = keep_verified_payouts(race.get("result"), previous.get(race["rid"]))
                if after is not None:
                    race["result"] = after
                rid = race["rid"]
                inline_runs: dict[str, list[dict]] = {}
                for h in race.get("horses") or []:
                    if "runs" in h:
                        if h["runs"]:
                            inline_runs[str(h["u"])] = _strip_run_extras(h["runs"])
                        del h["runs"]
                kept_runs = runs_by_rid.get(rid) or prev_runs.get(rid) or inline_runs
                if kept_runs:
                    runs_out[rid] = kept_runs

    results = [r["result"] for v in days_out.values() for rs in v.values() for r in rs if r.get("result")]
    missing = sum(not r["payouts"].get("3連単") for r in results)
    job_summary("JRA official payouts", f"Results: {len(results)}; trifecta payouts unconfirmed: {missing}")
    if results and missing == len(results):
        print("::warning::No official trifecta payouts could be confirmed; returns are pending.", flush=True)

    default_date = next((d for d in sorted_dates if d >= today_iso), sorted_dates[-1])
    updated_str = now_jst.strftime("%Y-%m-%d %H:%M JST")

    payload = {
        "updated_at": updated_str,
        "source": "JRA公式 (www.jra.go.jp)",
        "default_date": default_date,
        "dates": sorted_dates,
        "baba": baba_info,
        "days": {d: dict(sorted(days_out[d].items())) for d in sorted_dates},
    }
    if waiting:
        payload["waiting"] = dict(sorted(waiting.items()))
    if reused_index:
        payload["index_source"] = "cached_links"
    write_json(args.output, payload)
    gz = len(gzip.compress(args.output.read_bytes(), mtime=0))
    runs_path = runs_sidecar_path(args.output)
    write_json(runs_path, {"updated_at": updated_str, "races": dict(sorted(runs_out.items()))})
    runs_gz = len(gzip.compress(runs_path.read_bytes(), mtime=0))
    print(f"Wrote {args.output} ({total_r} races across {len(days_out)} days, gzip {gz:,} bytes) + {runs_path.name} (gzip {runs_gz:,} bytes)", flush=True)


def refresh_racecard(args):
    try:
        cmd_racecard(args)
    except RacecardsUnavailable as exc:
        if not args.keep_existing or not args.output.is_file():
            raise
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        if not any(any(venues.values()) for venues in previous.get("days", {}).values()):
            raise
        job_summary("JRA racecards pending", f"{exc} Retained the previous publication. Later runs will retry.")


def main():
    cli = argparse.ArgumentParser(description="Official JRA data collector (www.jra.go.jp)")
    cli.add_argument("--db", default=".work/jra_history.sqlite", type=Path)
    cli.add_argument("--workers", default=3, type=int)
    cli.add_argument("--pause", default=0.25, type=float)
    sub = cli.add_subparsers(dest="cmd", required=True)

    p_bf = sub.add_parser("backfill")
    p_bf.add_argument("--months", default=24, type=int)
    p_bf.add_argument("--max-races", default=0, type=int)
    p_bf.add_argument("--with-pedigrees", action="store_true")
    p_bf.add_argument("--pedigree-limit", default=2500, type=int)

    p_ped = sub.add_parser("pedigrees")
    p_ped.add_argument("--limit", default=2500, type=int)

    p_d = sub.add_parser("daily")
    p_d.add_argument("--months", default=2, type=int)
    p_d.add_argument("--pedigree-limit", default=800, type=int)

    p_rc = sub.add_parser("racecard")
    p_rc.add_argument("--output", default=Path("jra/data/today_races.json"), type=Path)
    p_rc.add_argument("--keep-existing", action="store_true")

    args = cli.parse_args()
    if args.cmd == "backfill":
        cmd_backfill(args)
    elif args.cmd == "pedigrees":
        cmd_pedigrees(args)
    elif args.cmd == "daily":
        cmd_daily(args)
    elif args.cmd == "racecard":
        refresh_racecard(args)


if __name__ == "__main__":
    main()
