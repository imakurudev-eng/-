"""Collect official JRA 3連単 odds ~3 minutes before each race betting deadline.

Publishes a lightweight daily index (odds.json) and per-race lossless 3連単 odds
files (odds/{rid}.json) to a dedicated orphan branch (jra-odds) without touching
main, Pages builds, model parameters, or prediction features. Odds are strictly
post-prediction display inputs for EV ranking and formation generation.

The ワイド odds join the 3連単 file of the race. The win and place odds (単勝・複勝) join
the index, which lists the whole day. The history of the branch keeps them for past days.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fetch_jra as jra
from data_branch import push_odds, timestamp
from official import write_json

CARDS = Path("jra/data/today_races.json")
ODDS_INDEX_CNAME = "pw15oli00/6D"
JRA_ODDS_PATH = "/JRADB/accessO.html"
JRA_DENMA_PATH = "/JRADB/accessD.html"

TARGET_LEAD_SEC = 240   # Capture at T-4 minutes before effective betting deadline.
EARLY_WINDOW_SEC = 270  # Begin capture window at T-4m30s (handles burst overlap).
MIN_LEAD_SEC = 15       # Never publish post-close or near-close odds.
DEFAULT_IPAT_LEAD_MIN = 1  # JRA IPAT betting closes 1 minute before scheduled post time.
REQUEST_PAUSE_SEC = 1.0
RETRY_COOLDOWN_SEC = 30
MAX_FAILED_ATTEMPTS = 5
RATE_BLOCK_PAUSE_SEC = 10 * 60  # The next window asks JRA again, and must not do so right after a refusal.
EXTRA_MAX_AGE_MIN = 10   # JRA can serve an old copy of a page. The 3連単 pages were at most 5 minutes behind.
DEFAULT_MAX_HOURS = 5.2
WINDOWS = 3             # The workflow runs up to three watch windows, one after the other.
PREPARE_SEC = 70 * 60   # Look up the odds pages and start the weight watch this long before the first capture.
RELOAD_SEC = 30 * 60    # While waiting for the first race, read the published racecards again this often.
MAX_SLEEP_SEC = 60
MAX_GZIP_BYTES = 500 * 1024

_CLOCK_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
# The two characters after "ou" are "S3" on the pages of the current meeting and digits on past ones.
_PW158_RE = re.compile(
    r"pw158ou[0-9A-Z]{2}(\d{2})(\d{4})(\d{2})(\d{2})(\d{2})(\d{8})[A-Z]?/[0-9A-F]{2}",
    re.I,
)
# The ワイド and the 単勝・複勝 page of the same race. Their links stand on the 3連単 page.
_PW155_RE = re.compile(
    r"pw155ou[0-9A-Z]{2}(\d{2})(\d{4})(\d{2})(\d{2})(\d{2})\d{8}[A-Z]?/[0-9A-F]{2}",
    re.I,
)
_PW151_RE = re.compile(
    r"pw151ou[0-9A-Z]{2}(\d{2})(\d{4})(\d{2})(\d{2})(\d{2})\d{8}[A-Z]?/[0-9A-F]{2}",
    re.I,
)
_WIDE_TABLE_RE = re.compile(
    r'<table class="[^"]*\bwide\b[^"]*">\s*<caption>\s*(\d+)\s*</caption>([\s\S]*?)</table>', re.I)
_RANGE_RE = re.compile(
    r'<span class="min">([\d,.]+)</span>\s*<span class="cap">[^<]*</span>\s*<span class="max">([\d,.]+)</span>', re.I)
_WIN_PLACE_TABLE_RE = re.compile(r'<table class="[^"]*\btanpuku\b[^"]*">([\s\S]*?)</table>', re.I)
_PAID_PLACES_RE = re.compile(r"複勝\s*\(\s*([23])\s*着払い")
_CELL_CLASS_RE = re.compile(r'class="([\w-]+)')
_PW15ORL_RE = re.compile(
    r"pw15orl\d{2}(\d{2})(\d{4})(\d{2})(\d{2})(\d{8})/[0-9A-F]{2}",
    re.I,
)
_TAN3_UNIT_RE = re.compile(
    r'<div class="tan3_unit[^"]*">([\s\S]*?)(?=<div class="tan3_unit|<div class="caution|<div id="footer"|</body>|$)',
    re.I,
)
_H4_NUM_NAME_RE = re.compile(
    r'<h4[^>]*>[\s\S]*?<span class="num">(\d+)</span>\s*<span class="name">([\s\S]*?)</span>',
    re.I,
)
_LI_RE = re.compile(r"<li[^>]*>([\s\S]*?)</li>", re.I)
_PLACE_NUM_RE = re.compile(
    r'<div class="cap">\s*<span>([12])着</span>\s*</div>\s*<div class="num">(\d+)</div>',
    re.I,
)
_TR_RE = re.compile(r"<tr[^>]*>([\s\S]*?)</tr>", re.I)
_TH_NUM_RE = re.compile(r"<th[^>]*>\s*(\d+)\s*</th>", re.I)
_TD_RE = re.compile(r"<td([^>]*)>([\s\S]*?)</td>", re.I)
_SELECT_JUMA1_RE = re.compile(r'<select[^>]*id="juma1"[^>]*>([\s\S]*?)</select>', re.I)
_OPTION_RE = re.compile(r"<option[^>]*>([\s\S]*?)</option>", re.I)
_XW15_RE = re.compile(r'id="xW15"[^>]*value="([^"]+)"', re.I)
_DATE_RE = re.compile(r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日")
_START_TIME_RE = re.compile(r"発走時刻\s*[：:]\s*(\d{1,2})\s*(?:時|:)\s*(\d{2})\s*分?")
_DEADLINE_RE = re.compile(r"(?:発売|投票)締切(?:時刻)?\s*[：:]?\s*(\d{1,2})\s*(?:時|:)\s*(\d{2})\s*分?")
_REFRESH_BLOCK_RE = re.compile(
    r'<div class="refresh_line"[^>]*>([\s\S]*?)(?=<div id="navigation_skip_odds"|<ul class="nav|$)',
    re.I,
)
_ODDS_UPDATED_RE = re.compile(r"(\d{1,2})\s*(?:時|:)\s*(\d{2})\s*分?\s*現在")
_RESULT_LINK_RE = re.compile(r'href="/JRADB/accessS\.html\?CNAME=pw01sde', re.I)


def _norm_clock(raw: str | None) -> str | None:
    if not raw:
        return None
    parts = raw.strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return None
    clock = f"{int(parts[0]):02d}:{int(parts[1]):02d}"
    return clock if _CLOCK_RE.match(clock) else None


def _norm_name(raw: str | None) -> str:
    text = unicodedata.normalize("NFKC", jra.strip_tags(str(raw or "")))
    text = re.sub(r"\((?:取消|除外)\)$", "", text)
    return re.sub(r"[\s\u3000・.．]+", "", text)


def cname_to_odds_id(cname: str) -> tuple[str, str, str, int, int, int] | None:
    """Parse pw158ou... -> (race_id, race_date, jyo, kai, day, rno)."""
    m = _PW158_RE.fullmatch((cname or "").strip())
    if not m:
        return None
    jyo, yyyy, kai, day_num, rno, ymd = m.groups()
    race_id = f"{yyyy}{jyo}{kai}{day_num}{rno}"
    race_date = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
    return race_id, race_date, jyo, int(kai), int(day_num), int(rno)


def deadline_dt(day: str, clock: str) -> datetime:
    return datetime.fromisoformat(f"{day}T{clock}:00+09:00")


def effective_deadline(day: str, start_time: str, explicit_deadline: str | None = None) -> str:
    """Return effective betting deadline HH:MM (explicit deadline or IPAT post-time minus 1 min)."""
    st_clock = _norm_clock(start_time)
    if not st_clock:
        raise ValueError(f"Invalid start_time: {start_time!r}")
    st_dt = deadline_dt(day, st_clock)
    dl_clock = _norm_clock(explicit_deadline)
    if dl_clock:
        dl_dt = deadline_dt(day, dl_clock)
        return min(st_dt, dl_dt).strftime("%H:%M")
    return (st_dt - timedelta(minutes=DEFAULT_IPAT_LEAD_MIN)).strftime("%H:%M")


def _parse_odds_cell(attrs: str, body: str) -> tuple[int, bool]:
    """Return (tenths_int, is_scratched) where 0 means unavailable/null."""
    text = jra.strip_tags(body).replace(",", "").strip()
    is_cancel_cls = bool(re.search(r'class="[^"]*\bcancel\b', attrs or "", re.I))
    if not text or text in ("-", "—", "―", "---", "票数なし", "発売なし"):
        return 0, is_cancel_cls
    if "取消" in text or "除外" in text or "中止" in text or "返還" in text:
        return 0, True
    try:
        val = float(text)
    except ValueError:
        return 0, is_cancel_cls
    if val < 1.0:
        return 0, False
    return int(round(val * 10)), False


def _header(html: str) -> str:
    end = html.find('id="odds_list"')
    head = html[:end] if end > 0 else html[:20000]
    start = head.find('class="race_header')
    return head[start:] if start >= 0 else head


def _sale_state(header_scope: str) -> tuple[str | None, bool, bool]:
    """Return (time of the odds, sale closed, odds of the day before) from the header of an odds page."""
    m_ref = _REFRESH_BLOCK_RE.search(header_scope)
    refresh_text = jra.strip_tags(m_ref.group(1) if m_ref else header_scope)
    m_upd = _ODDS_UPDATED_RE.search(refresh_text)
    odds_updated = _norm_clock(f"{int(m_upd.group(1)):02d}:{m_upd.group(2)}") if m_upd else None

    # 前日最終オッズ is what the page shows between the sale of the day before and the race-day sale. It is
    # not the end of the sale, and neither is the announced time of the deadline.
    previous_day = "前日最終オッズ" in refresh_text
    sale_text = _DEADLINE_RE.sub("", refresh_text.replace("前日最終オッズ", ""))
    closed = (
        "最終オッズ" in sale_text
        or "確定オッズ" in sale_text
        or "発売終了" in sale_text
        or "発売締切" in sale_text
        or bool(_RESULT_LINK_RE.search(header_scope))
    )
    return odds_updated, closed, previous_day


def _is_of_day(header: str, day: str) -> bool:
    m_date = _DATE_RE.search(jra.strip_tags(header))
    return bool(m_date) and f"{int(m_date[1]):04d}-{int(m_date[2]):02d}-{int(m_date[3]):02d}" == day


def _parse_range(body: str) -> tuple[int, int]:
    """Return the lowest and the highest odds of a cell in tenths, (0, 0) while there are none."""
    quoted = _RANGE_RE.search(body)
    low, high = (_parse_odds_cell("", x)[0] for x in quoted.groups()) if quoted else (0, 0)
    if low > high or bool(low) != bool(high):
        raise ValueError(f"unexpected odds {low} to {high}")
    return low, high


def parse_jra_wide(html: str, day: str, horses: list[int], scratched: list[int]) -> dict | None:
    """Parse the official ワイド page (馬番順). `t` holds lowest and highest odds in tenths for each pair of `horses`."""
    header = _header(html)
    if not _is_of_day(header, day):
        return None
    pairs: dict[tuple[int, int], tuple[int, int]] = {}
    for first, body in _WIDE_TABLE_RE.findall(html):
        for row in _TR_RE.findall(body):
            th, td = _TH_NUM_RE.search(row), _TD_RE.search(row)
            if not th or not td:
                return None
            pair = (int(first), int(th[1]))
            if pair in pairs or pair[0] >= pair[1]:
                return None
            pairs[pair] = _parse_range(td[2])
    out = set(scratched)
    if {u for pair in pairs for u in pair} - out != set(horses):
        return None
    wanted = [(a, b) for i, a in enumerate(horses) for b in horses[i + 1:]]
    if any(pair not in pairs for pair in wanted) or any(pairs[p][0] for p in pairs if set(p) & out):
        return None
    odds_updated, closed, previous_day = _sale_state(header)
    return {"odds_updated": odds_updated, "closed": closed, "previous_day": previous_day,
            "t": [x for pair in wanted for x in pairs[pair]]}


def parse_jra_win_place(html: str, day: str, horses: list[int], scratched: list[int]) -> dict | None:
    """Parse the official 単勝・複勝 page (馬番順). The odds are in tenths and in the order of `horses`.

    `place` holds the lowest and the highest odds of each horse. `paid` is the number of places that the place
    bet pays: it stays 3 when a late scratch leaves 7 runners, so it cannot be told from the runners.
    """
    header = _header(html)
    table = _WIN_PLACE_TABLE_RE.search(html)
    paid = _PAID_PLACES_RE.search(jra.strip_tags(table[1])) if table else None
    if not paid or not _is_of_day(header, day):
        return None
    runners: dict[int, tuple[int, int, int]] = {}
    out = set()
    for row in _TR_RE.findall(table[1]):
        cells = {m[1]: (attrs, body) for attrs, body in _TD_RE.findall(row) if (m := _CELL_CLASS_RE.search(attrs))}
        if not cells:
            continue  # The heading.
        u = int(jra.strip_tags(cells["num"][1]))
        if u in runners or u in out:
            return None
        win, cancelled = _parse_odds_cell(*cells["odds_tan"])
        if cancelled:
            out.add(u)
        else:
            runners[u] = (win, *_parse_range(cells["odds_fuku"][1]))
    if set(runners) != set(horses) or not out <= set(scratched):
        return None
    odds_updated, closed, previous_day = _sale_state(header)
    return {"odds_updated": odds_updated, "closed": closed, "previous_day": previous_day, "paid": int(paid[1]),
            "win": [runners[u][0] for u in horses], "place": [x for u in horses for x in runners[u][1:]]}


def parse_jra_odds3t(html: str, cname: str | None = None) -> dict | None:
    """Parse official JRA pw158ou 3連単オッズ HTML into structured metadata and odds map."""
    if not html:
        return None

    eff_cname = cname
    if not eff_cname:
        m_xw = _XW15_RE.search(html)
        if m_xw:
            eff_cname = m_xw.group(1).strip()
    parsed_id = cname_to_odds_id(eff_cname or "")
    race_id = parsed_id[0] if parsed_id else None
    race_date = parsed_id[1] if parsed_id else None
    jyo = parsed_id[2] if parsed_id else None
    rno = parsed_id[5] if parsed_id else None

    # Parse race header metadata
    header_scope = _header(html)
    header_text = jra.strip_tags(header_scope)

    m_date = _DATE_RE.search(header_text)
    if m_date:
        page_date = f"{int(m_date.group(1)):04d}-{int(m_date.group(2)):02d}-{int(m_date.group(3)):02d}"
        if race_date and page_date != race_date:
            return None
        race_date = page_date

    m_st = _START_TIME_RE.search(header_text)
    start_time = _norm_clock(f"{int(m_st.group(1)):02d}:{m_st.group(2)}") if m_st else None

    m_dl = _DEADLINE_RE.search(header_text)
    explicit_deadline = _norm_clock(f"{int(m_dl.group(1)):02d}:{m_dl.group(2)}") if m_dl else None

    odds_updated, closed, previous_day = _sale_state(header_scope)

    # Parse horse names and explicit (取消)/(除外) flags from juma1 selector
    names: dict[int, str] = {}
    scratched_set: set[int] = set()
    m_sel = _SELECT_JUMA1_RE.search(html)
    if m_sel:
        for opt in _OPTION_RE.findall(m_sel.group(1)):
            txt = unicodedata.normalize("NFKC", jra.strip_tags(opt))
            mo = re.match(r"^(\d{1,2})\.\s*(.+)$", txt)
            if not mo:
                continue
            u = int(mo.group(1))
            raw_nm = mo.group(2).strip()
            if "(取消)" in raw_nm or "(除外)" in raw_nm:
                scratched_set.add(u)
            names[u] = re.sub(r"\((?:取消|除外)\)$", "", raw_nm).strip()

    # Parse all tan3_unit blocks
    units = _TAN3_UNIT_RE.findall(html)
    if not units:
        return None

    odds_by_triple: dict[tuple[int, int, int], int] = {}
    unit_horses: set[int] = set()
    horse_total_cells: dict[int, int] = {}
    horse_cancel_cells: dict[int, int] = {}

    for u_html in units:
        hm = _H4_NUM_NAME_RE.search(u_html)
        if not hm:
            continue
        u1 = int(hm.group(1))
        unit_horses.add(u1)
        h_name = jra.strip_tags(hm.group(2))
        if u1 not in names and h_name:
            names[u1] = h_name

        for li in _LI_RE.findall(u_html):
            places = _PLACE_NUM_RE.findall(li)
            if len(places) != 2 or places[0][0] != "1" or places[1][0] != "2":
                continue
            a = int(places[0][1])
            b = int(places[1][1])
            if a != u1 or a == b:
                continue
            for tr in _TR_RE.findall(li):
                th = _TH_NUM_RE.search(tr)
                td = _TD_RE.search(tr)
                if not th or not td:
                    continue
                c = int(th.group(1))
                if c == a or c == b:
                    continue
                tenths, is_scr = _parse_odds_cell(td.group(1), td.group(2))
                key = (a, b, c)
                if key in odds_by_triple:
                    return None
                odds_by_triple[key] = tenths
                for h_u in key:
                    horse_total_cells[h_u] = horse_total_cells.get(h_u, 0) + 1
                    if is_scr:
                        horse_cancel_cells[h_u] = horse_cancel_cells.get(h_u, 0) + 1

    if len(unit_horses) < 3:
        return None

    # A horse whose every appearing cell is marked cancel/scratched is scratched.
    for u, total_c in horse_total_cells.items():
        if total_c > 0 and horse_cancel_cells.get(u, 0) == total_c:
            scratched_set.add(u)

    all_horses = sorted(unit_horses)
    active_horses = [u for u in all_horses if u not in scratched_set]
    scratched = sorted(u for u in scratched_set if u in unit_horses or u in names)

    if len(active_horses) < 3:
        return None

    # Verify every active permutation was present in the HTML.
    n = len(active_horses)
    expected_triples = n * (n - 1) * (n - 2)
    packed: list[int] = []
    valid_count = 0
    for i, a in enumerate(active_horses):
        for j, b in enumerate(active_horses):
            if j == i:
                continue
            for k, c in enumerate(active_horses):
                if k == i or k == j:
                    continue
                if (a, b, c) not in odds_by_triple:
                    return None
                val = odds_by_triple[(a, b, c)]
                packed.append(val)
                if val > 0:
                    valid_count += 1

    if len(packed) != expected_triples:
        return None

    return {
        "race_id": race_id,
        "race_date": race_date,
        "jyo": jyo,
        "rno": rno,
        "start_time": start_time,
        "explicit_deadline": explicit_deadline,
        "odds_updated": odds_updated,
        "closed": closed,
        "previous_day": previous_day,
        "names": names,
        "horses": active_horses,
        "scratched": scratched,
        "n": n,
        "valid_count": valid_count,
        "total_count": expected_triples,
        "t": packed,
    }


def lineup_matches(card: dict, parsed: dict) -> bool:
    """Verify race ID, horse numbers, scratches, and horse names match today_races.json."""
    if not card or not parsed:
        return False
    if parsed.get("race_id") and parsed["race_id"] != card.get("rid"):
        return False
    card_active = {int(h["u"]): h for h in (card.get("horses") or [])}
    card_scratched = {int(h["u"]): h for h in (card.get("scratched") or []) if h.get("u")}
    if len(card_active) < 3:
        return False

    parsed_active = set(parsed.get("horses") or [])
    parsed_scratched = set(parsed.get("scratched") or [])
    if len(parsed_active) < 3 or (parsed_active & parsed_scratched):
        return False

    # Every active runner in the odds table must exist in the racecard's active horses.
    if not parsed_active.issubset(card_active.keys()):
        return False
    # Any runner missing from parsed_active must be explicitly scratched on the odds page.
    missing_from_active = set(card_active.keys()) - parsed_active
    if not missing_from_active.issubset(parsed_scratched):
        return False

    names = parsed.get("names") or {}
    compared = 0
    for u in sorted(parsed_active | (missing_from_active & parsed_scratched)):
        card_nm = _norm_name(card_active[u].get("name"))
        html_nm = _norm_name(names.get(u))
        if not card_nm or not html_nm:
            return False
        if card_nm != html_nm:
            return False
        compared += 1

    # Also verify pre-existing scratched horses if both sides have names.
    for u in sorted(parsed_scratched & card_scratched.keys()):
        card_nm = _norm_name(card_scratched[u].get("name"))
        html_nm = _norm_name(names.get(u))
        if card_nm and html_nm and card_nm != html_nm:
            return False

    return compared >= len(parsed_active) and compared >= 3


def due_for_capture(dl: datetime, now: datetime, existing: dict | None, expected_deadline: str) -> bool:
    """Return True when the race is inside its T-3m window and not yet captured for this deadline."""
    lead = (dl - now).total_seconds()
    if not (MIN_LEAD_SEC <= lead <= EARLY_WINDOW_SEC):
        return False
    if not existing:
        return True
    if existing.get("deadline") != expected_deadline:
        return True
    prev_lead = existing.get("lead_sec")
    if prev_lead is None or prev_lead > EARLY_WINDOW_SEC:
        return True
    return False


def build_race_cards(program: dict | None, day: str) -> list[dict]:
    """Build sorted race cards for a target JST date from today_races.json."""
    if not program or not isinstance(program.get("days"), dict):
        return []
    day_map = program["days"].get(day) or {}
    cards = []
    for venue, rows in sorted(day_map.items()):
        for row in rows:
            st = _norm_clock(row.get("time"))
            rid = row.get("rid")
            horses = row.get("horses") or []
            if not st or not rid or len(horses) < 3:
                continue
            eff_dl = effective_deadline(day, st, row.get("deadline"))
            cards.append({
                "rid": rid,
                "venue": venue,
                "number": int(row["rno"]),
                "dcn": row.get("dcn") or "",
                "start_time": st,
                "explicit_deadline": _norm_clock(row.get("deadline")),
                "deadline": eff_dl,
                "horses": horses,
                "scratched": row.get("scratched") or [],
                "result": row.get("result"),
            })
    cards.sort(key=lambda c: (c["deadline"], c["venue"], c["number"]))
    return cards


def sync_shifted_deadlines(day: str, cards: list[dict], feed: dict) -> None:
    """Restore start times and deadlines which an earlier window saw change, delayed or advanced."""
    races = feed.get("races") or {}
    shifts = feed.get("shifted_deadlines") or {}
    for card in cards:
        row, shift = races.get(card["rid"]) or {}, shifts.get(card["rid"]) or {}
        # Of a capture and a noted change, the later one saw the later official page.
        newer = timestamp(shift.get("updated_at")) > timestamp(row.get("fetched_at"))
        noted = shift if newer or not row else row
        start, deadline = _norm_clock(noted.get("start_time")), _norm_clock(noted.get("deadline"))
        if not start or not deadline or (start, deadline) == (card["start_time"], card["deadline"]):
            continue
        # A captured row does not say whether its deadline was announced or derived from the start time.
        derived = deadline == effective_deadline(day, start)
        card["explicit_deadline"] = _norm_clock(noted.get("explicit_deadline")) or (None if derived else deadline)
        card["start_time"] = start
        card["deadline"] = deadline


def load_program(day: str, path: Path = CARDS, *, latest: bool = False) -> dict | None:
    """Read the racecards of this checkout. The `latest` ones, or a day it does not have, come from main."""
    local = json.loads(path.read_bytes()) if path.is_file() else None
    if not latest and local and (local.get("days") or {}).get(day):
        return local
    try:
        raw = subprocess.check_output(
            [
                "gh", "api", "-H", "Accept: application/vnd.github.raw+json",
                "repos/{owner}/{repo}/contents/jra/data/today_races.json?ref=main",
            ],
            timeout=15,
        )
        remote = json.loads(raw)
        if (remote.get("days") or {}).get(day):
            return remote
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return local


def discover_odds3t_cnames(
    day: str,
    cards: list[dict],
    *,
    requester=None,
    pause: float = REQUEST_PAUSE_SEC,
) -> dict[str, str]:
    """Discover official pw158ou cnames for target day's races via pw15oli00/6D -> pw15orl."""
    req = requester or jra.jra_request
    ymd = day.replace("-", "")
    needed_rids = {c["rid"] for c in cards}
    found: dict[str, str] = {}

    idx_html = req(JRA_ODDS_PATH, ODDS_INDEX_CNAME, retries=2, pause=0.0)
    if idx_html:
        orls = []
        seen_orl = set()
        for m in _PW15ORL_RE.finditer(idx_html):
            if m.group(5) == ymd and m.group(0) not in seen_orl:
                seen_orl.add(m.group(0))
                orls.append(m.group(0))
        for orl in orls:
            if pause > 0:
                time.sleep(pause)
            orl_html = req(JRA_ODDS_PATH, orl, retries=2, pause=0.0)
            if not orl_html:
                continue
            for m in _PW158_RE.finditer(orl_html):
                cname = m.group(0)
                pid = cname_to_odds_id(cname)
                if pid and pid[1] == day and pid[0] in needed_rids:
                    found[pid[0]] = cname

    # Fallback: resolve any missing race via its denma card -> pw151ou -> pw158ou.
    for card in cards:
        rid = card["rid"]
        if rid in found or not card.get("dcn"):
            continue
        if pause > 0:
            time.sleep(pause)
        card_html = req(JRA_DENMA_PATH, card["dcn"], retries=2, pause=0.0)
        if not card_html:
            continue
        m1 = _PW151_RE.search(card_html)
        if not m1:
            continue
        if pause > 0:
            time.sleep(pause)
        win_html = req(JRA_ODDS_PATH, m1.group(0), retries=2, pause=0.0)
        if not win_html:
            continue
        for m8 in _PW158_RE.finditer(win_html):
            cname = m8.group(0)
            pid = cname_to_odds_id(cname)
            if pid and pid[1] == day and pid[0] in needed_rids:
                found[pid[0]] = cname
    return found


def fetch_odds3t(
    cname: str,
    *,
    requester=None,
    now_fn=None,
) -> tuple[str | None, datetime]:
    req = requester or jra.jra_request
    clock_now = now_fn or (lambda: datetime.now(jra.JST))
    html = req(JRA_ODDS_PATH, cname, retries=2, pause=0.0)
    return html, clock_now()


def fetch_extra(label: str, link: re.Pattern, parse, html: str, day: str, rid: str, parsed: dict, fetched: datetime,
                *, requester=None, pause: float = 0.0) -> dict | None:
    """Read other official odds linked from the 3連単 page, once. Without them the 3連単 odds are still published."""
    name = next((m[0] for m in link.finditer(html) if f"{m[2]}{m[1]}{m[3]}{m[4]}{m[5]}" == rid), None)
    if not name:
        return None
    try:
        page = (requester or jra.jra_request)(JRA_ODDS_PATH, name, retries=1, pause=pause)
        odds = parse(page or "", day, parsed["horses"], parsed["scratched"])
        if not odds or odds["closed"] or odds["previous_day"] or not odds["odds_updated"]:
            raise ValueError("no current odds on the page")
        age = (fetched - deadline_dt(day, odds["odds_updated"])).total_seconds() / 60
        if age > EXTRA_MAX_AGE_MIN:
            raise ValueError(f"odds of {odds['odds_updated']} are too old")
    except Exception as exc:  # An extra must never cost the 3連単 odds.
        print(f"::warning::No official {label} odds for {rid}: {exc}", flush=True)
        return None
    return {key: value for key, value in odds.items() if key not in ("closed", "previous_day")}


def write_github_output(name: str, value: str) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with Path(out_path).open("a", encoding="utf-8") as fh:
        fh.write(f"{name}={value}\n")


def capture_due_races(
    day: str,
    cards: list[dict],
    cnames: dict[str, str],
    feed: dict,
    race_details: dict[str, dict],
    *,
    now_fn=None,
    requester=None,
    pause: float = REQUEST_PAUSE_SEC,
    failures: dict[str, tuple[int, datetime]] | None = None,
) -> int:
    """Capture T-3m 3連単 odds for all currently due races, handling delays and rejecting post-close."""
    clock_now = now_fn or (lambda: datetime.now(jra.JST))
    updated = 0
    fetched_any = False

    def record_failure(race_id: str, when: datetime, *, terminal: bool = False) -> None:
        if failures is None:
            return
        prev_count = failures.get(race_id, (0, when))[0]
        next_count = MAX_FAILED_ATTEMPTS if terminal else prev_count + 1
        failures[race_id] = (next_count, when)

    for card in cards:
        if card.get("result"):
            continue
        now = clock_now()
        rid = card["rid"]
        if failures is not None and rid in failures:
            fail_count, last_fail = failures[rid]
            if fail_count >= MAX_FAILED_ATTEMPTS:
                continue
            if (now - last_fail).total_seconds() < RETRY_COOLDOWN_SEC:
                continue
        dl = deadline_dt(day, card["deadline"])
        existing = feed["races"].get(rid)
        if not due_for_capture(dl, now, existing, card["deadline"]):
            continue

        cname = cnames.get(rid)
        if not cname:
            # Retry discovery once if odds link wasn't published earlier in the morning.
            discovered = discover_odds3t_cnames(day, [card], requester=requester, pause=pause)
            cnames.update(discovered)
            cname = cnames.get(rid)
            if not cname:
                print(f"::warning::No official 3連単 odds link for {rid}", flush=True)
                record_failure(rid, clock_now())
                continue

        if fetched_any and pause > 0:
            time.sleep(pause)
        fetched_any = True

        html, fetched = fetch_odds3t(cname, requester=requester, now_fn=clock_now)
        if not html:
            record_failure(rid, fetched)
            continue
        parsed = parse_jra_odds3t(html, cname=cname)
        if not parsed:
            print(f"::warning::Failed to parse JRA 3連単 odds for {rid}", flush=True)
            record_failure(rid, fetched)
            continue
        if parsed.get("race_date") and parsed["race_date"] != day:
            print(f"::warning::Date mismatch on odds page for {rid}: {parsed['race_date']} != {day}", flush=True)
            record_failure(rid, fetched)
            continue
        if not lineup_matches(card, parsed):
            print(f"::warning::Lineup mismatch on JRA 3連単 odds for {rid}", flush=True)
            record_failure(rid, fetched)
            continue

        eff_start = parsed["start_time"] or card["start_time"]
        eff_explicit = parsed["explicit_deadline"]
        # The deadline on the racecard belongs to the start time on the racecard.
        if not eff_explicit and eff_start == card["start_time"]:
            eff_explicit = card.get("explicit_deadline")
        eff_deadline = effective_deadline(day, eff_start, eff_explicit)
        eff_dl = deadline_dt(day, eff_deadline)

        # Follow the official start time: a delay is deferred to the new window, an earlier one is not fetched again.
        if eff_dl != dl:
            print(f"{rid}: deadline shifted {card['deadline']} -> {eff_deadline} (start {eff_start})", flush=True)
            card["start_time"] = eff_start
            card["explicit_deadline"] = eff_explicit
            card["deadline"] = eff_deadline
            # The next window starts from the racecard again. Leave it a note until the odds are captured.
            feed.setdefault("shifted_deadlines", {})[rid] = {
                "start_time": eff_start,
                "explicit_deadline": eff_explicit,
                "deadline": eff_deadline,
                "updated_at": fetched.isoformat(timespec="seconds"),
            }
            feed["updated_at"] = fetched.isoformat(timespec="seconds")  # Pages keep this feed over a stale copy.

        lead_sec = round((eff_dl - fetched).total_seconds())
        if lead_sec > EARLY_WINDOW_SEC:
            print(f"{rid}: deferred capture until rescheduled T-3m (lead={lead_sec}s)", flush=True)
            if failures is not None:
                failures.pop(rid, None)
            continue
        if lead_sec < MIN_LEAD_SEC or parsed["closed"]:
            print(f"{rid}: skipped post-close snapshot (lead={lead_sec}s, closed={parsed['closed']})", flush=True)
            record_failure(rid, fetched, terminal=True)
            continue
        if parsed["previous_day"]:
            print(f"::warning::{rid}: the page still shows the odds of the day before", flush=True)
            record_failure(rid, fetched)
            continue
        if parsed["valid_count"] == 0:
            print(f"{rid}: skipped zero-valid odds snapshot", flush=True)
            record_failure(rid, fetched)
            continue

        hid_by_u = {int(h["u"]): h.get("hid") or "" for h in card["horses"]}
        hids = [hid_by_u.get(u, "") for u in parsed["horses"]]
        rel_file = f"odds/{rid}.json"
        fetched_iso = fetched.isoformat(timespec="seconds")

        summary = {
            "venue": card["venue"],
            "number": card["number"],
            "n": parsed["n"],
            "horses": parsed["horses"],
            "scratched": parsed["scratched"],
            "start_time": eff_start,
            "deadline": eff_deadline,
            "odds_updated": parsed["odds_updated"],
            "fetched_at": fetched_iso,
            "lead_sec": lead_sec,
            "valid_count": parsed["valid_count"],
            "total_count": parsed["total_count"],
            "file": rel_file,
        }
        detail = {
            "date": day,
            "rid": rid,
            "venue": card["venue"],
            "number": card["number"],
            "n": parsed["n"],
            "horses": parsed["horses"],
            "hids": hids,
            "scratched": parsed["scratched"],
            "start_time": eff_start,
            "deadline": eff_deadline,
            "odds_updated": parsed["odds_updated"],
            "fetched_at": fetched_iso,
            "lead_sec": lead_sec,
            "scale": 10,
            "t": parsed["t"],
        }
        page = (html, day, rid, parsed, fetched)
        wide = fetch_extra("ワイド", _PW155_RE, parse_jra_wide, *page, requester=requester)
        if wide:
            detail["wide"] = wide
        # A few numbers for each horse, so the index can hold them for every race of the day.
        win_place = fetch_extra("単勝・複勝", _PW151_RE, parse_jra_win_place, *page, requester=requester, pause=pause)
        if win_place:
            summary["win_place"] = win_place

        feed["races"][rid] = summary
        feed["updated_at"] = fetched_iso
        shifts = feed.get("shifted_deadlines") or {}
        shifts.pop(rid, None)
        if not shifts:
            feed.pop("shifted_deadlines", None)
        race_details[rid] = detail
        if failures is not None:
            failures.pop(rid, None)
        updated += 1
        print(
            f"{rid} ({card['venue']} {card['number']}R): captured {parsed['valid_count']}/{parsed['total_count']} "
            f"odds at {fetched.strftime('%H:%M:%S')} JST (start {eff_start}, deadline {eff_deadline}, "
            f"lead {lead_sec}s, official_upd {parsed['odds_updated']}, wide {wide['odds_updated'] if wide else 'none'}, "
            f"win/place {win_place['odds_updated'] if win_place else 'none'})",
            flush=True,
        )
    return updated


def next_wait_seconds(
    day: str,
    cards: list[dict],
    feed: dict,
    now: datetime,
    failures: dict[str, tuple[int, datetime]] | None = None,
) -> float | None:
    """Return seconds to sleep until the next uncaptured race reaches T-3m, or None if all done."""
    waits = []
    for card in cards:
        if card.get("result"):
            continue
        rid = card["rid"]
        retry_wait = 0.0
        if failures is not None and rid in failures:
            fail_count, last_fail = failures[rid]
            if fail_count >= MAX_FAILED_ATTEMPTS:
                continue
            retry_wait = max(0.0, RETRY_COOLDOWN_SEC - (now - last_fail).total_seconds())
        dl = deadline_dt(day, card["deadline"])
        lead = (dl - now).total_seconds()
        if lead < MIN_LEAD_SEC:
            continue
        existing = feed["races"].get(rid)
        if existing and existing.get("deadline") == card["deadline"] and (existing.get("lead_sec") or 9999) <= EARLY_WINDOW_SEC:
            continue
        waits.append(max(0.0, lead - TARGET_LEAD_SEC, retry_wait))
    if not waits:
        return None
    return min(waits)


def _check_gzip_budget(label: str, payload: dict) -> int:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    gz_size = len(gzip.compress(raw, mtime=0))
    if gz_size >= MAX_GZIP_BYTES:
        raise ValueError(f"{label} exceeds 500 KiB gzip budget ({gz_size} bytes)")
    return gz_size


def publish(
    publish_dir: Path,
    feed: dict,
    race_details: dict[str, dict],
    *,
    git_push: bool = True,
    force_push: bool = False,
    status_out: dict | None = None,
) -> dict[str, int]:
    """Write odds.json and odds/{rid}.json after gzip-size verification, pruning stale days."""
    sizes: dict[str, int] = {}
    sizes["odds.json"] = _check_gzip_budget("odds.json", feed)
    for rid, detail in race_details.items():
        sizes[f"odds/{rid}.json"] = _check_gzip_budget(f"odds/{rid}.json", detail)

    index_path = publish_dir / "odds.json"
    odds_dir = publish_dir / "odds"
    odds_dir.mkdir(parents=True, exist_ok=True)

    # Prune stale odds/*.json files not belonging to the active date's index.
    expected_files = {f"{rid}.json" for rid in feed["races"].keys()}
    for old_file in list(odds_dir.glob("*.json")):
        if old_file.name not in expected_files:
            old_file.unlink()

    write_json(index_path, feed)
    for rid, detail in race_details.items():
        write_json(odds_dir / f"{rid}.json", detail)

    if not git_push:
        if status_out is not None:
            status_out["pushed"] = True
        return sizes

    def git(*args, check=True):
        return subprocess.run(["git", "-C", str(publish_dir), *args], check=check)

    message = f"JRA T-3m 3連単 odds {feed['date']} ({len(feed['races'])}R) [skip ci]"
    git("add", "-A", "odds.json", "odds")
    diff = git("diff", "--cached", "--quiet", check=False)
    if diff.returncode != 0:
        git("commit", "-m", message)
    elif not force_push:
        if status_out is not None:
            status_out["pushed"] = True
        return sizes

    if not push_odds(publish_dir, "jra-odds", feed, message):
        print("::warning::Failed to push jra-odds snapshot; will retry on next capture.", flush=True)
        if status_out is not None:
            status_out["pushed"] = False
        return sizes

    if status_out is not None:
        status_out["pushed"] = True
    print(
        f"Published jra-odds: {len(feed['races'])}R (index {sizes['odds.json']:,} B gzip, "
        f"updated {len(race_details)} detail file(s))",
        flush=True,
    )
    return sizes


def smoke_check_race(day: str, card: dict, *, requester=None) -> dict:
    """Fetch and parse one race's official 3連単 odds without publishing."""
    cnames = discover_odds3t_cnames(day, [card], requester=requester, pause=0.4)
    cname = cnames.get(card["rid"])
    if not cname:
        raise RuntimeError(f"Could not discover JRA 3連単 odds link for {card['rid']}")
    html, _ = fetch_odds3t(cname, requester=requester)
    parsed = parse_jra_odds3t(html or "", cname=cname)
    if not parsed or not lineup_matches(card, parsed):
        raise RuntimeError(f"JRA 3連単 odds parser smoke check failed for {card['rid']}")
    return parsed


def start_weight_watch() -> None:
    """Start the weight collector too. Its own schedule can come hours late, and a second start only queues."""
    try:
        subprocess.run(["gh", "workflow", "run", "jra-weights.yml", "--ref", "main", "-f", "watch=true"],
                       check=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"::warning::Could not start the JRA weight watch ({exc}).", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", type=Path, required=True, help="Dedicated jra-odds branch checkout")
    parser.add_argument("--once", action="store_true", help="Capture currently due races once (or exit cleanly on non-race day)")
    parser.add_argument("--smoke-latest", action="store_true", help="Smoke-check parser against latest available race in today_races.json without publishing")
    parser.add_argument("--max-hours", type=float, default=DEFAULT_MAX_HOURS, help="Maximum watch duration in hours")
    parser.add_argument("--no-weight-kick", action="store_true", help="Skip dispatching jra-weights.yml (used on continuation windows)")
    args = parser.parse_args()

    now_start = datetime.now(jra.JST)
    day = now_start.date().isoformat()
    index_path = args.publish / "odds.json"
    feed = json.loads(index_path.read_bytes()) if index_path.is_file() else {}
    if feed.get("date") != day or not isinstance(feed.get("races"), dict):
        feed = {"date": day, "updated_at": None, "target_lead_sec": TARGET_LEAD_SEC, "races": {}}

    program = load_program(day)

    if args.smoke_latest:
        if not program or not program.get("dates"):
            raise RuntimeError("today_races.json has no available dates for smoke check")
        latest_day = program["dates"][-1]
        latest_cards = build_race_cards(program, latest_day)
        if not latest_cards:
            raise RuntimeError(f"No racecards found for {latest_day}")
        probe = next((c for c in latest_cards if len(c["horses"]) >= 16), latest_cards[0])
        parsed = smoke_check_race(latest_day, probe)
        print(
            f"Smoke check OK ({latest_day} {probe['rid']}): n={parsed['n']} "
            f"valid={parsed['valid_count']}/{parsed['total_count']} "
            f"start={parsed['start_time']} updated={parsed['odds_updated']} closed={parsed['closed']}",
            flush=True,
        )
        write_github_output("finished", "true")
        return

    cards = build_race_cards(program, day)
    if not cards:
        print(f"No JRA races scheduled for {day}. Exiting cleanly.", flush=True)
        write_github_output("finished", "true")
        return
    sync_shifted_deadlines(day, cards, feed)

    stop = time.monotonic() + args.max_hours * 3600
    if not args.once:
        wait = next_wait_seconds(day, cards, feed, now_start)
        if wait is None:
            print(f"All JRA races for {day} already finished or captured ({len(feed['races'])}R).", flush=True)
            write_github_output("finished", "true")
            return
        last = max(deadline_dt(day, c["deadline"]) for c in cards)
        if now_start + timedelta(hours=WINDOWS * args.max_hours) < last:
            print(f"Too early to reach the last deadline at {last:%H:%M}; a later start will watch {day}.", flush=True)
            write_github_output("finished", "true")
            return
        # The morning starts can come after the first races, so a start before dawn waits for them.
        early = wait - PREPARE_SEC
        if early > 0:
            print(f"Waiting {early / 60:.0f} minutes for the first race of {day}.", flush=True)
            while early > 0:
                time.sleep(min(early, RELOAD_SEC, max(0, stop - time.monotonic())))
                if time.monotonic() >= stop:
                    write_github_output("finished", "false")
                    return
                # A day can be published in part, and the cards added meanwhile can have earlier races.
                cards = build_race_cards(load_program(day, latest=True), day)
                sync_shifted_deadlines(day, cards, feed)
                early = (next_wait_seconds(day, cards, feed, datetime.now(jra.JST)) or 0) - PREPARE_SEC
            if not args.no_weight_kick:
                start_weight_watch()

    cnames = discover_odds3t_cnames(day, cards)
    print(f"Discovered {len(cnames)}/{len(cards)} JRA 3連単 odds links for {day}.", flush=True)

    if args.once:
        now = datetime.now(jra.JST)
        if any(due_for_capture(deadline_dt(day, c["deadline"]), now, feed["races"].get(c["rid"]), c["deadline"]) for c in cards):
            details: dict[str, dict] = {}
            shifts = dict(feed.get("shifted_deadlines") or {})
            captured = capture_due_races(day, cards, cnames, feed, details)
            if captured or (feed.get("shifted_deadlines") or {}) != shifts:
                publish(args.publish, feed, details)
        else:
            probe = next((c for c in cards if not c.get("result") and deadline_dt(day, c["deadline"]) > now), cards[0])
            parsed = smoke_check_race(day, probe)
            print(
                f"Smoke check OK: {probe['rid']} start={parsed['start_time']} "
                f"updated={parsed['odds_updated']} valid={parsed['valid_count']}/{parsed['total_count']} "
                f"closed={parsed['closed']}",
                flush=True,
            )
        write_github_output("finished", "true")
        return

    failures: dict[str, tuple[int, datetime]] = {}
    pending_push = False
    while time.monotonic() < stop:
        details = {}
        shifts = dict(feed.get("shifted_deadlines") or {})
        captured = capture_due_races(day, cards, cnames, feed, details, failures=failures)
        if captured or pending_push or (feed.get("shifted_deadlines") or {}) != shifts:
            pub_status: dict = {}
            publish(args.publish, feed, details, force_push=pending_push, status_out=pub_status)
            pending_push = not pub_status.get("pushed", True)
        if jra._RATE_BLOCKED:
            print("::warning::Stopping politely due to JRA rate block.", flush=True)
            if pending_push:
                publish(args.publish, feed, {}, force_push=True)
            if next_wait_seconds(day, cards, feed, datetime.now(jra.JST), failures) is not None:
                time.sleep(max(0.0, min(RATE_BLOCK_PAUSE_SEC, stop - time.monotonic())))
            remaining_after_block = next_wait_seconds(day, cards, feed, datetime.now(jra.JST), failures)
            write_github_output("finished", "true" if remaining_after_block is None else "false")
            return
        wait = next_wait_seconds(day, cards, feed, datetime.now(jra.JST), failures)
        if wait is None:
            if pending_push:
                publish(args.publish, feed, {}, force_push=True)
            print(f"All JRA races for {day} finished or captured ({len(feed['races'])}R).", flush=True)
            write_github_output("finished", "true")
            return
        remaining_budget = stop - time.monotonic()
        if remaining_budget <= 1:
            break
        time.sleep(max(1.0, min(wait, MAX_SLEEP_SEC, remaining_budget)))

    if pending_push:
        publish(args.publish, feed, {}, force_push=True)
    done = next_wait_seconds(day, cards, feed, datetime.now(jra.JST), failures) is None
    print(
        f"JRA watch window complete ({len(feed['races'])}R captured, finished={done}).",
        flush=True,
    )
    write_github_output("finished", "true" if done else "false")


if __name__ == "__main__":
    main()
