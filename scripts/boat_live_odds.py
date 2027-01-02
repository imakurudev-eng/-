"""Collect official BOAT RACE 3連単 odds ~3 minutes before each race deadline.

Publishes a compact daily snapshot (odds.json) to a dedicated orphan branch
(boat-odds) without touching main, Pages builds, model parameters, or shadow
validation logs. Odds are strictly post-prediction display inputs for EV
ranking and are never fed back into prediction models.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import gzip
from http.client import HTTPException
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import boat_site_exhibition
from data_branch import push_odds
from official import JST, write_json

CARDS = Path("boatrace/data/today_races.json")
ODDS3T_URL = "https://www.boatrace.jp/owpc/pc/race/odds3t"
ODDS2TF_URL = "https://www.boatrace.jp/owpc/pc/race/odds2tf"
USER_AGENT = "Mozilla/5.0 (compatible; BOATRATE/1.0)"
ORDERS = tuple(itertools.permutations(range(1, 7), 3))
ORDER_INDEX = {order: idx for idx, order in enumerate(ORDERS)}
QUINELLA_ORDERS = tuple(itertools.combinations(range(1, 7), 2))
QUINELLA_INDEX = {pair: idx for idx, pair in enumerate(QUINELLA_ORDERS)}

TARGET_LEAD_SEC = 240   # Capture at T-4 minutes before scheduled deadline.
EARLY_WINDOW_SEC = 270  # Begin capture window at T-4m30s (handles burst overlap).
MIN_LEAD_SEC = 15       # Never publish post-close odds as T-4min snapshot.
REQUEST_PAUSE_SEC = 0.6
RETRY_COOLDOWN_SEC = 45  # Five attempts 45 seconds apart cover T-240s to T-60s.
MAX_FAILED_ATTEMPTS = 5
DEFAULT_MAX_HOURS = 5.2
MAX_SLEEP_SEC = 60

_TABLE_RE = re.compile(
    r"<thead[^>]*>([\s\S]*?)</thead>\s*<tbody[^>]*class=\"[^\"]*is-p3-0[^\"]*\"[^>]*>([\s\S]*?)</tbody>",
    re.I,
)
_TH_RE = re.compile(r"<th[^>]*>([\s\S]*?)</th>", re.I)
_TR_RE = re.compile(r"<tr[^>]*>([\s\S]*?)</tr>", re.I)
_TD_RE = re.compile(r"<td[^>]*>([\s\S]*?)</td>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_DEADLINE_ROW_RE = re.compile(r"締切予定時刻[\s\S]*?</tr>", re.I)
_ACTIVE_CLOCK_RE = re.compile(r'class="[^"]*is-activeColor1[^"]*"[^>]*>\s*(\d{1,2}:\d{2})\s*<', re.I)
_UPDATED_RE = re.compile(r"オッズ更新時間\s*(\d{1,2}:\d{2})")
_CLOCK_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_HEADER_H3_RE = re.compile(r'<h3[^>]*class="[^"]*title16_titleDetail__add2020[^"]*"[^>]*>([\s\S]*?)</h3>', re.I)
_STABILIZER_RE = re.compile(r'<span[^>]*class="[^"]*label2[^"]*"[^>]*>\s*安定板使用\s*</span>', re.I)
_DISTANCE_RE = re.compile(r"(\d{3,4})\s*m", re.I)


def _strip_text(raw: str) -> str:
    return re.sub(r"\s+", "", _TAG_RE.sub("", raw or ""))


def _norm_clock(raw: str | None) -> str | None:
    if not raw:
        return None
    parts = raw.strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return None
    clock = f"{int(parts[0]):02d}:{int(parts[1]):02d}"
    return clock if _CLOCK_RE.match(clock) else None


def _parse_odds_token(token: str) -> tuple[float | None, bool]:
    """Return (odds_value, is_scratched_token) from an oddsPoint cell."""
    text = token.strip().replace(",", "")
    if not text or text in ("-", "—", "―"):
        return None, False
    if "欠場" in text or "中止" in text or "返還" in text:
        return None, True
    try:
        val = float(text)
    except ValueError:
        return None, False
    if val < 1.0:
        return None, False
    return round(val, 1), False


def _extract_thead_names(thead_html: str) -> list[str | None]:
    ths = [_strip_text(th) for th in _TH_RE.findall(thead_html)]
    names: list[str | None] = [None] * 6
    for i in range(len(ths) - 1):
        if ths[i] in ("1", "2", "3", "4", "5", "6") and ths[i + 1] not in ("1", "2", "3", "4", "5", "6"):
            frame = int(ths[i])
            if names[frame - 1] is None:
                names[frame - 1] = ths[i + 1]
    return names


def parse_odds3t(html: str) -> dict | None:
    """Parse official boatrace.jp odds3t HTML into canonical 120-element trifecta odds."""
    match = _TABLE_RE.search(html or "")
    if not match:
        return None
    thead_html, tbody_html = match.group(1), match.group(2)
    names = _extract_thead_names(thead_html)

    rows = _TR_RE.findall(tbody_html)
    if len(rows) != 20:
        return None

    trifecta: list[float | None] = [None] * 120
    seen = set()
    cur_second = [None] * 6
    frame_scratch_hits = [0] * 6

    for ri, row in enumerate(rows):
        tds = [_strip_text(td) for td in _TD_RE.findall(row)]
        if ri % 4 == 0:
            if len(tds) != 18:
                return None
            for col in range(6):
                first = col + 1
                if not tds[col * 3].isdigit() or not tds[col * 3 + 1].isdigit():
                    return None
                second = int(tds[col * 3])
                third = int(tds[col * 3 + 1])
                token = tds[col * 3 + 2]
                cur_second[col] = second
                key = (first, second, third)
                idx = ORDER_INDEX.get(key)
                if idx is None or key in seen:
                    return None
                seen.add(key)
                val, is_scr = _parse_odds_token(token)
                trifecta[idx] = val
                if is_scr:
                    for f in key:
                        frame_scratch_hits[f - 1] += 1
        else:
            if len(tds) != 12:
                return None
            for col in range(6):
                first = col + 1
                second = cur_second[col]
                if second is None or not tds[col * 2].isdigit():
                    return None
                third = int(tds[col * 2])
                token = tds[col * 2 + 1]
                key = (first, second, third)
                idx = ORDER_INDEX.get(key)
                if idx is None or key in seen:
                    return None
                seen.add(key)
                val, is_scr = _parse_odds_token(token)
                trifecta[idx] = val
                if is_scr:
                    for f in key:
                        frame_scratch_hits[f - 1] += 1

    if len(seen) != 120:
        return None

    # A scratched frame appears in 60 of the 120 trifecta permutations.
    scratched = [f for f in range(1, 7) if frame_scratch_hits[f - 1] >= 60]

    dl_row = _DEADLINE_ROW_RE.search(html)
    deadline = None
    if dl_row:
        active = _ACTIVE_CLOCK_RE.search(dl_row.group(0))
        if active:
            deadline = _norm_clock(active.group(1))
    upd = _UPDATED_RE.search(html)
    odds_updated = _norm_clock(upd.group(1)) if upd else None
    closed = "締切時オッズ" in html and odds_updated is None
    stabilizer = bool(_STABILIZER_RE.search(html))
    distance = None
    hdr_m = _HEADER_H3_RE.search(html)
    if hdr_m:
        dist_m = _DISTANCE_RE.search(_strip_text(hdr_m.group(1)))
        if dist_m:
            dist_val = int(dist_m.group(1))
            if 1000 <= dist_val <= 3000:
                distance = dist_val

    return {
        "names": names,
        "deadline": deadline,
        "odds_updated": odds_updated,
        "closed": closed,
        "scratched": scratched,
        "stabilizer": stabilizer,
        "distance": distance,
        "trifecta": trifecta,
    }


def parse_odds2f(html: str) -> dict | None:
    """Parse official boatrace.jp odds2tf HTML into canonical 15-element 2連複 (quinella) odds."""
    matches = list(_TABLE_RE.finditer(html or ""))
    if len(matches) < 2:
        return None
    thead_html, tbody_html = matches[1].group(1), matches[1].group(2)
    names = _extract_thead_names(thead_html)

    rows = _TR_RE.findall(tbody_html)
    if len(rows) != 5:
        return None

    quinella: list[float | None] = [None] * 15
    seen = set()
    frame_scratch_hits = [0] * 6

    for ri, row in enumerate(rows):
        tds = [_strip_text(td) for td in _TD_RE.findall(row)]
        if len(tds) != 12:
            return None
        expected_second = ri + 2
        for col in range(ri + 1):
            first = col + 1
            sec_tok = tds[col * 2]
            odds_tok = tds[col * 2 + 1]
            if not sec_tok.isdigit() or int(sec_tok) != expected_second:
                return None
            key = (first, expected_second)
            idx = QUINELLA_INDEX.get(key)
            if idx is None or key in seen:
                return None
            seen.add(key)
            val, is_scr = _parse_odds_token(odds_tok)
            quinella[idx] = val
            if is_scr:
                frame_scratch_hits[first - 1] += 1
                frame_scratch_hits[expected_second - 1] += 1

    if len(seen) != 15:
        return None

    # A scratched frame appears in 5 of the 15 quinella pairs.
    scratched = [f for f in range(1, 7) if frame_scratch_hits[f - 1] >= 5]
    upd = _UPDATED_RE.search(html or "")
    odds_updated = _norm_clock(upd.group(1)) if upd else None
    closed = "締切時オッズ" in (html or "") and odds_updated is None

    return {
        "names": names,
        "odds_updated": odds_updated,
        "closed": closed,
        "scratched": scratched,
        "quinella": quinella,
    }


def names_match(card_boats: list, html_names: list[str | None], scratched: list[int] | None = None) -> bool:
    """Verify official odds3t boat names match the B-card lineup (allowing B-card 4-char truncation)."""
    if len(card_boats) != 6 or len(html_names) != 6:
        return False
    scr = set(scratched or ())
    matched = 0
    compared = 0
    for idx, boat in enumerate(card_boats):
        frame = boat[0]
        if frame in scr:
            continue
        b_name = _strip_text(str(boat[2] or ""))
        h_name = _strip_text(str(html_names[idx] or ""))
        if not b_name or not h_name:
            continue
        compared += 1
        prefix = min(len(b_name), len(h_name), 3)
        if prefix >= 2 and (h_name.startswith(b_name[:prefix]) or b_name.startswith(h_name[:prefix])):
            matched += 1
    return compared >= 4 and matched == compared


def deadline_dt(day: str, clock: str) -> datetime:
    return datetime.fromisoformat(f"{day}T{clock}:00+09:00")


def race_key(venue: str, number: int) -> str:
    return f"{venue}-{int(number)}"


def due_for_capture(dl: datetime, now: datetime, existing: dict | None, expected_deadline: str) -> bool:
    """Return True when the race is inside its T-3min capture window and not yet captured for this deadline."""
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


def _fetch_page(url: str, label: str, *, fetcher=None, now_fn=None) -> tuple[str | None, datetime]:
    clock_now = now_fn or (lambda: datetime.now(JST))
    if fetcher is not None:
        return fetcher(url), clock_now()
    for attempt in range(2):
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT})
            with urlopen(req, timeout=15) as res:
                return res.read().decode("utf-8", errors="ignore"), clock_now()
        except HTTPError as exc:
            if exc.code not in (500, 502, 503, 504) or attempt == 1:
                print(f"::warning::{label} HTTP {exc.code}", flush=True)
                return None, clock_now()
            time.sleep(1.0)
        except (OSError, HTTPException) as exc:  # HTTPException: the reply was cut short.
            if attempt == 1:
                print(f"::warning::{label} fetch failed: {exc}", flush=True)
                return None, clock_now()
            time.sleep(1.0)
    return None, clock_now()


def fetch_odds3t(day: str, venue: str, number: int, *, fetcher=None, now_fn=None) -> tuple[str | None, datetime]:
    ymd = day.replace("-", "")
    url = f"{ODDS3T_URL}?rno={int(number)}&jcd={venue}&hd={ymd}"
    return _fetch_page(url, f"odds3t {venue}-{number}", fetcher=fetcher, now_fn=now_fn)


def fetch_odds2tf(day: str, venue: str, number: int, *, fetcher=None, now_fn=None) -> tuple[str | None, datetime]:
    ymd = day.replace("-", "")
    url = f"{ODDS2TF_URL}?rno={int(number)}&jcd={venue}&hd={ymd}"
    return _fetch_page(url, f"odds2tf {venue}-{number}", fetcher=fetcher, now_fn=now_fn)


def build_race_cards(program: dict, day: str) -> list[dict]:
    if not program or program.get("date") != day:
        return []
    cards = []
    for venue, rows in sorted((program.get("venues") or {}).items()):
        for row in rows:
            number, clock, _title, boats = row[0], row[1], row[2], row[3]
            clock = _norm_clock(clock)
            if not clock or len(boats) != 6 or [b[0] for b in boats] != [1, 2, 3, 4, 5, 6]:
                continue
            ids = [int(b[1]) for b in boats]
            if len(set(ids)) != 6:
                continue
            cards.append({
                "key": race_key(venue, number),
                "venue": venue,
                "number": int(number),
                "deadline": clock,
                "ids": ids,
                "boats": boats,
            })
    cards.sort(key=lambda c: (c["deadline"], c["venue"], c["number"]))
    return cards


def sync_shifted_deadlines(day: str, cards: list[dict], feed: dict) -> None:
    """Restore any delayed or advanced race deadlines already recorded in feed across window handoffs."""
    races = feed.get("races") if isinstance(feed, dict) else None
    if not isinstance(races, dict):
        return
    for card in cards:
        prev = races.get(card["key"])
        prev_dl = _norm_clock(prev.get("deadline")) if isinstance(prev, dict) else None
        if prev_dl and deadline_dt(day, prev_dl) != deadline_dt(day, card["deadline"]):
            card["deadline"] = prev_dl


def load_program(day: str, path: Path = CARDS) -> dict | None:
    local = json.loads(path.read_bytes()) if path.is_file() else None
    if local and local.get("date") == day:
        return local
    # Multi-hour early-morning watcher may start before morning card commits to main.
    try:
        raw = subprocess.check_output(
            ["gh", "api", "-H", "Accept: application/vnd.github.raw+json",
             "repos/{owner}/{repo}/contents/boatrace/data/today_races.json?ref=main"],
            timeout=15,
        )
        remote = json.loads(raw)
        if remote.get("date") == day:
            return remote
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return local


def write_github_output(name: str, value: str) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with Path(out_path).open("a", encoding="utf-8") as fh:
        fh.write(f"{name}={value}\n")


def capture_due_races(
    day: str,
    cards: list[dict],
    feed: dict,
    *,
    now_fn=None,
    fetcher=None,
    pause: float = REQUEST_PAUSE_SEC,
    failures: dict[str, tuple[int, datetime]] | None = None,
) -> int:
    """Capture T-4min 3連単 & 2連複 odds for all currently due races, updating shifted deadlines."""
    clock_now = now_fn or (lambda: datetime.now(JST))
    updated = 0
    fetched_any = False

    def record_failure(race_key_str: str, when: datetime, *, terminal: bool = False) -> None:
        if failures is None:
            return
        prev_count = failures.get(race_key_str, (0, when))[0]
        next_count = MAX_FAILED_ATTEMPTS if terminal else prev_count + 1
        failures[race_key_str] = (next_count, when)

    for card in cards:
        now = clock_now()
        key = card["key"]
        if failures is not None and key in failures:
            fail_count, last_fail = failures[key]
            if fail_count >= MAX_FAILED_ATTEMPTS:
                continue
            if (now - last_fail).total_seconds() < RETRY_COOLDOWN_SEC:
                continue
        dl = deadline_dt(day, card["deadline"])
        existing = feed["races"].get(key)
        if not due_for_capture(dl, now, existing, card["deadline"]):
            continue
        if fetched_any and pause > 0:
            time.sleep(pause)
        fetched_any = True
        html, fetched = fetch_odds3t(day, card["venue"], card["number"], fetcher=fetcher, now_fn=clock_now)
        if not html:
            record_failure(key, fetched)
            continue
        parsed = parse_odds3t(html)
        if not parsed:
            print(f"::warning::Failed to parse odds3t for {key}", flush=True)
            record_failure(key, fetched)
            continue
        if not names_match(card["boats"], parsed["names"], parsed["scratched"]):
            print(f"::warning::Lineup mismatch on odds3t for {key}", flush=True)
            record_failure(key, fetched)
            continue

        eff_deadline = parsed["deadline"] or card["deadline"]
        eff_dl = deadline_dt(day, eff_deadline)
        # Follow the official deadline: a delay is re-captured at the new T-4min, an earlier one is not fetched again.
        if eff_dl != dl:
            card["deadline"] = eff_deadline
            print(f"{key}: deadline shifted {dl.strftime('%H:%M')} -> {eff_deadline}", flush=True)
        lead_sec = round((eff_dl - fetched).total_seconds())
        if lead_sec < MIN_LEAD_SEC or parsed["closed"]:
            print(f"{key}: skipped post-close snapshot (lead={lead_sec}s)", flush=True)
            # A race that is put back shows its last odds as final for a while. Only a deadline that has passed ends it.
            record_failure(key, fetched, terminal=lead_sec < MIN_LEAD_SEC)
            continue
        valid_count = sum(v is not None for v in parsed["trifecta"])
        if valid_count == 0:
            print(f"{key}: skipped zero-valid odds snapshot", flush=True)
            record_failure(key, fetched)
            continue

        # Also capture official 2連複 (quinella, 15 combinations) without blocking 3連単 on transient glitch.
        quinella = None
        if pause > 0:
            time.sleep(max(0.2, pause * 0.5))
        html2f, _ = fetch_odds2tf(day, card["venue"], card["number"], fetcher=fetcher, now_fn=clock_now)
        if html2f:
            parsed2f = parse_odds2f(html2f)
            if (
                parsed2f
                and not parsed2f["closed"]
                and names_match(card["boats"], parsed2f["names"], parsed2f["scratched"])
                and any(v is not None for v in parsed2f["quinella"])
            ):
                quinella = parsed2f["quinella"]

        row = {
            "venue": card["venue"],
            "number": card["number"],
            "ids": card["ids"],
            "deadline": eff_deadline,
            "odds_updated": parsed["odds_updated"],
            "fetched_at": fetched.isoformat(timespec="seconds"),
            "lead_sec": lead_sec,
            "scratched": parsed["scratched"],
            "trifecta": parsed["trifecta"],
        }
        if quinella is not None:
            row["quinella"] = quinella
        if parsed.get("stabilizer"):
            row["stabilizer"] = True
        if parsed.get("distance") is not None and parsed["distance"] != 1800:
            row["distance"] = parsed["distance"]
        feed["races"][key] = row
        feed["updated_at"] = row["fetched_at"]
        feed["target_lead_sec"] = TARGET_LEAD_SEC
        if failures is not None:
            failures.pop(key, None)
        updated += 1
        q_valid = sum(v is not None for v in quinella) if quinella is not None else 0
        q_note = f", quinella {q_valid}/15" if quinella is not None else ""
        c_bits = []
        if row.get("stabilizer"):
            c_bits.append("stabilizer")
        if "distance" in row:
            c_bits.append(f"{row['distance']}m")
        c_note = f", {' '.join(c_bits)}" if c_bits else ""
        print(
            f"{key}: captured {valid_count}/120 odds{q_note}{c_note} at {fetched.strftime('%H:%M:%S')} JST "
            f"(deadline {eff_deadline}, lead {lead_sec}s, official_upd {parsed['odds_updated']})",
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
    """Return seconds to sleep until the next uncaptured race reaches T-4min, or None if all done."""
    waits = []
    for card in cards:
        key = card["key"]
        retry_wait = 0.0
        if failures is not None and key in failures:
            fail_count, last_fail = failures[key]
            if fail_count >= MAX_FAILED_ATTEMPTS:
                continue
            retry_wait = max(0.0, RETRY_COOLDOWN_SEC - (now - last_fail).total_seconds())
        dl = deadline_dt(day, card["deadline"])
        lead = (dl - now).total_seconds()
        if lead < MIN_LEAD_SEC:
            continue
        existing = feed["races"].get(key)
        if existing and existing.get("deadline") == card["deadline"] and (existing.get("lead_sec") or 9999) <= EARLY_WINDOW_SEC:
            continue
        waits.append(max(0.0, lead - TARGET_LEAD_SEC, retry_wait))
    if not waits:
        return None
    return min(waits)


def publish(path: Path, feed: dict, trial=None) -> bool:
    if trial:
        trial.attach(feed)
    raw = json.dumps(feed, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    gz_size = len(gzip.compress(raw, mtime=0))
    if gz_size >= 500 * 1024:
        raise ValueError(f"odds.json exceeds 500 KiB gzip budget ({gz_size} bytes)")
    write_json(path, feed)

    def git(*args, check=True):
        return subprocess.run(["git", "-C", str(path.parent), *args], check=check)

    message = f"BOAT RACE T-4m odds {feed['date']} ({len(feed['races'])}R) [skip ci]"
    git("add", path.name)
    if trial and (found := trial.text()):
        (path.parent / boat_site_exhibition.FILE).write_text(found + "\n", encoding="utf-8")
        git("add", boat_site_exhibition.FILE)
    diff = git("diff", "--cached", "--quiet", check=False)
    if diff.returncode != 0:
        git("commit", "-m", message)
    if not push_odds(path.parent, "boat-odds", feed, message):
        print("::warning::Failed to push boat-odds snapshot; will retry on next capture.", flush=True)
        return False
    print(f"Published {path.name}: {len(feed['races'])} races ({gz_size:,} B gzip)", flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", type=Path, required=True, help="Dedicated boat-odds branch checkout")
    parser.add_argument("--once", action="store_true", help="Capture currently due races once (or smoke-test parser)")
    parser.add_argument("--max-hours", type=float, default=DEFAULT_MAX_HOURS, help="Maximum watch duration in hours")
    args = parser.parse_args()

    now_start = datetime.now(JST)
    day = now_start.date().isoformat()
    path = args.publish / "odds.json"
    feed = json.loads(path.read_bytes()) if path.is_file() else {}
    if feed.get("date") != day or not isinstance(feed.get("races"), dict):
        feed = {"date": day, "updated_at": None, "target_lead_sec": TARGET_LEAD_SEC, "races": {}}
    else:
        feed["target_lead_sec"] = TARGET_LEAD_SEC

    program = load_program(day)
    cards = build_race_cards(program, day)
    if not cards:
        print(f"No official BOAT RACE program for {day} yet.", flush=True)
        if args.once or now_start.hour < 7:
            write_github_output("finished", "true")
            return
        # Wait briefly in case the morning program commits shortly after startup.
        wait_deadline = time.monotonic() + 20 * 60
        while time.monotonic() < wait_deadline and not cards:
            time.sleep(60)
            program = load_program(day)
            cards = build_race_cards(program, day)
        if not cards:
            write_github_output("finished", "true")
            return

    sync_shifted_deadlines(day, cards, feed)

    if args.once:
        now = datetime.now(JST)
        if any(due_for_capture(deadline_dt(day, c["deadline"]), now, feed["races"].get(c["key"]), c["deadline"]) for c in cards):
            if capture_due_races(day, cards, feed):
                publish(path, feed)
        else:
            # Smoke-check both odds3t and odds2tf parsers against first upcoming race without publishing.
            probe = next((c for c in cards if deadline_dt(day, c["deadline"]) > now), cards[0])
            html, _ = fetch_odds3t(day, probe["venue"], probe["number"])
            parsed = parse_odds3t(html or "")
            if not parsed or not names_match(probe["boats"], parsed["names"], parsed["scratched"]):
                raise RuntimeError(f"BOAT RACE odds3t parser smoke check failed for {probe['key']}")
            valid = sum(v is not None for v in parsed["trifecta"])
            html2f, _ = fetch_odds2tf(day, probe["venue"], probe["number"])
            parsed2f = parse_odds2f(html2f or "")
            if not parsed2f or not names_match(probe["boats"], parsed2f["names"], parsed2f["scratched"]):
                raise RuntimeError(f"BOAT RACE odds2tf parser smoke check failed for {probe['key']}")
            q_valid = sum(v is not None for v in parsed2f["quinella"])
            print(
                f"Smoke check OK: {probe['key']} deadline={parsed['deadline']} "
                f"updated={parsed['odds_updated']} 3t={valid}/120 2f={q_valid}/15",
                flush=True,
            )
        write_github_output("finished", "true")
        return

    failures: dict[str, tuple[int, datetime]] = {}
    trial = boat_site_exhibition.start(day, args.publish, cards)
    pending_push = False
    stop = time.monotonic() + args.max_hours * 3600
    while time.monotonic() < stop:
        captured = capture_due_races(day, cards, feed, failures=failures)
        if captured or pending_push:
            pending_push = not publish(path, feed, trial)
        wait = next_wait_seconds(day, cards, feed, datetime.now(JST), failures)
        if wait is None:
            if pending_push:
                publish(path, feed, trial)
            print(f"All races for {day} finished or captured ({len(feed['races'])}R).", flush=True)
            write_github_output("finished", "true")
            return
        remaining_budget = stop - time.monotonic()
        if remaining_budget <= 1:
            break
        # Sleep until T-4min (capped so morning shift / long idle stays responsive).
        time.sleep(max(1.0, min(wait, MAX_SLEEP_SEC, remaining_budget)))

    if pending_push:
        publish(path, feed, trial)
    done = next_wait_seconds(day, cards, feed, datetime.now(JST), failures) is None
    print(
        f"Window complete ({len(feed['races'])}R captured, finished={done}).",
        flush=True,
    )
    write_github_output("finished", "true" if done else "false")


if __name__ == "__main__":
    main()
