"""Politely collect free official stadium original exhibition times (1周・まわり足・直線).

Stores per-race 6-boat `[lap_time, turn_time, straight_time]` arrays under `archive(kind='O')`
in the rolling SQLite database. Completely isolated: any individual venue failure is logged and
skipped without ever interrupting the daily training pipeline.
"""
import argparse
import json
import re
import time
import urllib.request
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

from fetch_results_and_programs import connect, jst_deadline_utc, utc_now_iso
from race_snapshots import record_snapshots

# Official stadium base domains + candidate pre-race original exhibition URL templates.
# Only queried for venues that actually held races on the target date.
STADIUM_TEMPLATES = {
    "01": ("https://www.kiryu-kyotei.com", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2", "/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}")),
    "06": ("https://www.boatrace-hamanako.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2",)),
    "07": ("https://www.gamagori-kyotei.com", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2", "/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}")),
    "08": ("https://www.boatrace-tokoname.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2", "/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}")),
    "10": ("https://www.boatrace-mikuni.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2",)),
    "11": ("https://www.boatrace-biwako.jp", ("/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}",)),
    "12": ("https://www.boatrace-suminoe.jp", ("/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}", "/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2")),
    "13": ("https://www.boatrace-amagasaki.jp", ("/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}", "/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2")),
    "14": ("https://www.n14.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2", "/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}")),
    "15": ("https://www.marugameboat.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2", "/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}")),
    "16": ("https://www.kojimaboat.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2", "/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}")),
    "17": ("https://www.boatrace-miyajima.com", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2", "/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}")),
    "18": ("https://www.boatrace-tokuyama.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2", "/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}")),
    "19": ("https://www.boatrace-shimonoseki.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2",)),
    "20": ("https://www.wmb.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2",)),
    "21": ("https://www.boatrace-ashiya.com", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2",)),
    "22": ("https://www.boatrace-fukuoka.com", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2", "/sp/index.php?page=yosou-cyokuzen&day={ymd}&race={r}")),
    "23": ("https://www.boatrace-karatsu.jp", ("/modules/yosou/group-cyokuzen.php?day={ymd}&race={r}&if=0&kind=2",)),
    "24": ("https://omurakyotei.jp", ("/yosou/sp/index.php?day={ymd}&race={r2}",)),
}
KNOWN = {"06", "08", "10", "11", "14", "19", "20", "21", "23", "24"}  # venues that show the numbers: at most 8 a day from July to December 2026

STRIP_BLOCK_RE = re.compile(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>|<svg[\s\S]*?</svg>", re.I)
TR_RE = re.compile(r"<tr\b[^>]*>([\s\S]*?)</tr>", re.I)
TAG_RE = re.compile(r"<[^>]+>")
# Lap, turn, straight of one boat. A race shortened to two laps, as with the stabilisers, has a dash or 測定不能 for the lap.
TIMES_RE = re.compile(r"(?<![\w.-])([34]\d\.\d{2}|[-−]+(?:\.[-−]+)?|(?:測定|計測)不能)\s+((?:[3-9]|1[0-5])\.\d{2})\s+((?:[4-9]|1[0-5])\.\d{2})(?![\w.])")
FRAME_RE = re.compile(r"^(?:[^\d]*?)([1-6])\b")


def parse_original_exh(html):
    """Extract 6-boat `[lap, turn, straight]` original exhibition times from stadium HTML. An untimed lap is None."""
    body = unicodedata.normalize("NFKC", STRIP_BLOCK_RE.sub(" ", html))
    found = {}
    for tr in TR_RE.findall(body):
        txt = re.sub(r"\s+", " ", TAG_RE.sub(" ", tr)).strip()
        m = TIMES_RE.search(txt)
        if not m:
            continue
        fm = FRAME_RE.match(txt)
        if not fm:
            continue
        frame = int(fm.group(1))
        if frame not in found:
            lap = m.group(1)
            found[frame] = [float(lap) if lap[0].isdigit() else None, float(m.group(2)), float(m.group(3))]
    if len(found) >= 4:
        return [found.get(f) for f in range(1, 7)]
    return None


def _get_html(url, timeout=7):
    req = urllib.request.Request(url, headers={"User-Agent": "BOATRATE-Research/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _collect_venue_day(iso, jcd, rnos):
    spec = STADIUM_TEMPLATES.get(jcd)
    if not spec:
        return [], []
    base, templates = spec
    ymd = iso.replace("-", "")
    rows = []
    snaps = []
    if jcd in KNOWN:
        # Their pages show the numbers. A race without them says nothing of the races after it.
        working_tpl, rest = templates[0], rnos
    else:
        # Probe first race to find working template for this venue; skip venue politely if unavailable
        working_tpl, rest = None, rnos[1:]
        first_r = rnos[0]
        for tpl in templates:
            url = base + tpl.format(ymd=ymd, r=first_r, r2=f"{first_r:02d}")
            try:
                parsed = parse_original_exh(_get_html(url))
                if parsed:
                    working_tpl = tpl
                    fetched_at = utc_now_iso()
                    rows.append(("O", iso, jcd, first_r, json.dumps(parsed, separators=(",", ":"))))
                    snaps.append((jcd, first_r, fetched_at, working_tpl, parsed))
                    break
            except Exception:
                continue
            time.sleep(0.15)
        if not working_tpl:
            return [], []
    for rno in rest:
        time.sleep(0.2)
        url = base + working_tpl.format(ymd=ymd, r=rno, r2=f"{rno:02d}")
        try:
            parsed = parse_original_exh(_get_html(url))
            if parsed:
                fetched_at = utc_now_iso()
                rows.append(("O", iso, jcd, rno, json.dumps(parsed, separators=(",", ":"))))
                snaps.append((jcd, rno, fetched_at, working_tpl, parsed))
        except Exception:
            continue
    return rows, snaps


def ingest_original_exh(db, lookback_days=2):
    """Collect original exhibition times for recent finished dates not yet in archive(kind='O')."""
    k_dates = [r[0] for r in db.execute("SELECT race_date FROM ingested WHERE kind='K' ORDER BY race_date DESC LIMIT ?", (lookback_days,))]
    if not k_dates:
        return 0
    todo = list(reversed(k_dates))
    total = 0
    for iso in todo:
        t0 = time.time()
        by_venue = {}
        deadlines = {}
        for jcd, rno, raw_b in db.execute("SELECT jcd, rno, payload FROM archive WHERE kind='B' AND race_date=?", (iso,)):
            try:
                deadlines[(jcd, rno)] = jst_deadline_utc(iso, json.loads(raw_b).get("deadline"))
            except Exception:
                pass
        needed = set()
        for jcd, rno in db.execute("SELECT jcd, rno FROM archive WHERE kind='K' AND race_date=? ORDER BY jcd, rno", (iso,)):
            if jcd in STADIUM_TEMPLATES:
                needed.add((jcd, rno))
        recorded = set(db.execute("SELECT jcd, rno FROM archive WHERE kind='O' AND race_date=?", (iso,)))
        for jcd, rno in sorted(needed - recorded):
            by_venue.setdefault(jcd, []).append(rno)
        if not by_venue:
            continue
        day_rows = []
        day_snaps = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_collect_venue_day, iso, jcd, rnos) for jcd, rnos in by_venue.items()]
            for fut in as_completed(futs):
                try:
                    v_rows, v_snaps = fut.result()
                    day_rows.extend(v_rows)
                    for jcd, rno, fetched_at, tpl, parsed in v_snaps:
                        day_snaps.append(("boat_O", iso, jcd, rno, fetched_at, deadlines.get((jcd, rno)), tpl, parsed))
                except Exception:
                    pass
        with db:
            if day_rows:
                db.executemany("INSERT OR REPLACE INTO archive VALUES (?,?,?,?,?)", day_rows)
            count = db.execute("SELECT COUNT(*) FROM archive WHERE kind='O' AND race_date=?", (iso,)).fetchone()[0]
            if count >= len(needed):
                db.execute("INSERT OR REPLACE INTO ingested VALUES ('O',?,?)", (iso, count))
        record_snapshots(db, day_snaps)
        total += len(day_rows)
        venues_hit = len({r[2] for r in day_rows})
        print(f"Original exhibition (O) {iso}: {len(day_rows)} races across {venues_hit} venues in {time.time()-t0:.1f}s", flush=True)
    return total


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--db", default=".work/boatrace_history.sqlite")
    cli.add_argument("--lookback-days", type=int, default=2)
    args = cli.parse_args()
    db = connect(args.db)
    ingest_original_exh(db, lookback_days=args.lookback_days)


if __name__ == "__main__":
    main()
