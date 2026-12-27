"""Fetch free, zero-registration pre-race enrichment archives (beforeinfo, extended program, tide).

All stored records contain strictly pre-race observations (never post-race results):
- kind='P': Boatrace Open API v1 pre-race extended program + beforeinfo
  (flying/late counts, avg ST, 3-ren rates, weight, age, subtitle, tilt, preview course,
   preview ST, weight adj, parts/propeller, pre-race wind speed/direction, wave, water temp)
- kind='T': Open-Meteo Marine hourly sea_level_height_msl for the 12 tidal venues.
"""
import argparse
import json
import math
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from datetime import date, timedelta

from race_snapshots import job_summary, record_snapshots
from fetch_results_and_programs import connect, jst_deadline_utc, utc_now_iso
from official import today as jst_today

OPENAPI_V1 = "https://boatraceopenapi.github.io/api/v1"
OPEN_METEO_MARINE = "https://marine-api.open-meteo.com/v1/marine"

# 12 tidal venues (exact coordinates matching boatrace/live-race.mjs)
TIDAL_VENUES = {
    "03": (35.63, 139.88),
    "04": (35.58, 139.77),
    "06": (34.67, 137.60),
    "14": (34.18, 134.63),
    "15": (34.31, 133.79),
    "16": (34.44, 133.80),
    "17": (34.31, 132.32),
    "18": (33.99, 131.83),
    "19": (34.00, 131.02),
    "20": (33.92, 130.80),
    "22": (33.61, 130.39),
    "24": (32.89, 129.93),
}

HHMM_RE = re.compile(r"(\d{1,2}:\d{2})")


def _num(v):
    return round(float(v), 4) if type(v) in (int, float) and math.isfinite(v) else None


def _int(v):
    return int(v) if type(v) in (int, float) and math.isfinite(v) and v == int(v) else None


def _fetch_json_with_meta(url, timeout=15, retries=3):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "BOATRATE-Archive/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ver = resp.headers.get("Last-Modified") or resp.headers.get("ETag") or ""
                return json.loads(resp.read()), ver
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                return None, ""
            if attempt == retries - 1:
                print(f"::warning::Enrichment fetch failed ({exc.code}): {url}", flush=True)
                return None, ""
            time.sleep(0.5 * (2 ** attempt))
        except Exception as exc:
            if attempt == retries - 1:
                print(f"::warning::Enrichment fetch failed ({type(exc).__name__}: {exc}): {url}", flush=True)
                return None, ""
            time.sleep(0.5 * (2 ** attempt))
    return None, ""


def _fetch_json(url, timeout=15, retries=3):
    data, _ = _fetch_json_with_meta(url, timeout=timeout, retries=retries)
    return data


def _parse_hhmm(val):
    if not val:
        return None
    m = HHMM_RE.search(str(val))
    return m.group(1).zfill(5) if m else None


def _extract_day_previews(iso, payload, *, require_date=False, previews=True):
    """Extract strictly pre-race enrichment records from an Open API v1 day JSON.

    previews=False keeps the race card alone, even when the exhibition is already published.
    """
    stadiums = (payload or {}).get("programs", {}).get("stadiums")
    if not isinstance(stadiums, dict):
        return []
    rows = []
    for st_key, st_obj in stadiums.items():
        if not str(st_key).isdigit():
            continue
        jcd = f"{int(st_key):02d}"
        races = (st_obj or {}).get("races")
        if not isinstance(races, dict):
            continue
        for r_key, r in races.items():
            if not isinstance(r, dict) or (r.get("date") or (None if require_date else iso)) != iso:
                continue
            rno = _int(r.get("race_number")) or (int(r_key) if str(r_key).isdigit() else None)
            if not rno or not (1 <= rno <= 12):
                continue
            racers = r.get("racers") or {}
            pv = r.get("preview") if previews and isinstance(r.get("preview"), dict) else None
            pv_racers = (pv.get("racers") or {}) if pv else {}
            boats = []
            for frame in range(1, 7):
                b = racers.get(str(frame))
                registration = _int(b.get("number")) if isinstance(b, dict) else None
                if registration is None or registration <= 0:
                    break
                pb = pv_racers.get(str(frame)) if isinstance(pv_racers, dict) else None
                pb = pb if isinstance(pb, dict) and (
                    pb.get("number") is None or _int(pb["number"]) == registration
                ) else {}
                parts = pb.get("parts")
                n_parts = len(parts) if isinstance(parts, list) else 0
                prop = pb.get("propeller")
                has_prop = 1 if (isinstance(prop, str) and prop.strip()) else 0
                pv_course = _int(pb.get("course_number"))
                if pv_course not in (1, 2, 3, 4, 5, 6):
                    pv_course = None
                pv_exh = _num(pb.get("exhibition_time"))
                if pv_exh is not None and not (5.0 <= pv_exh <= 9.0):
                    pv_exh = None
                boats.append([
                    frame,
                    registration,
                    _int(b.get("age")),
                    _num(pb.get("weight")) if _num(pb.get("weight")) is not None else _num(b.get("weight")),
                    _int(b.get("flying_count")),
                    _int(b.get("late_count")),
                    _num(b.get("average_start_timing")),
                    _num(b.get("national_top_3_percent")),
                    _num(b.get("local_top_3_percent")),
                    _num(b.get("motor_top_3_percent")),
                    _num(b.get("boat_top_3_percent")),
                    pv_course,
                    _num(pb.get("start_timing")),
                    pv_exh,
                    _num(pb.get("tilt_adjustment")),
                    _num(pb.get("weight_adjustment")),
                    has_prop,
                    n_parts,
                ])
            if len(boats) != 6 or len({b[1] for b in boats}) != 6:
                continue
            pv_env = None
            if pv:
                ws = _num(pv.get("wind_speed"))
                wd = _int(pv.get("wind_direction_number"))
                wv = _num(pv.get("wave_height"))
                wt = _int(pv.get("weather_number"))
                at = _num(pv.get("air_temperature"))
                wat = _num(pv.get("water_temperature"))
                if any(v is not None for v in (ws, wd, wv, wt, at, wat)):
                    pv_env = [ws, wd, wv, wt, at, wat]
            record = {
                "g": _int(r.get("grade_number")),
                "sub": (r.get("subtitle") or "")[:24],
                "cl": _parse_hhmm(r.get("closed_at")),
                "pv": pv_env,
                "b": boats,
            }
            rows.append(("P", iso, jcd, rno, json.dumps(record, ensure_ascii=False, separators=(",", ":"))))
    return rows


def _fetch_one_day_preview(iso):
    ymd = iso.replace("-", "")
    url = f"{OPENAPI_V1}/{ymd[:4]}/{ymd}.json"
    data, ver = _fetch_json_with_meta(url, timeout=15)
    fetched_at = utc_now_iso()
    if not data:
        return iso, None, ver, fetched_at
    return iso, _extract_day_previews(iso, data), ver, fetched_at


def _snapshot_rows_from_p(rows, fetched_at, ver):
    snaps = []
    for _, iso, jcd, rno, raw_json in rows:
        rec = json.loads(raw_json)
        dl = jst_deadline_utc(iso, rec.get("cl"))
        snaps.append(("boat_P", iso, jcd, rno, fetched_at, dl, ver, rec))
    return snaps


def ingest_previews(db, max_days=None, refresh_recent=2, workers=8):
    """Ingest missing pre-race Open API v1 enrichment for all K-ingested dates."""
    k_dates = [r[0] for r in db.execute("SELECT race_date FROM ingested WHERE kind='K' ORDER BY race_date")]
    if not k_dates:
        return 0
    have_p = {r[0] for r in db.execute("SELECT race_date FROM ingested WHERE kind='P'")}
    cutoff_refresh = (date.fromisoformat(k_dates[-1]) - timedelta(days=refresh_recent)).isoformat()
    todo = [d for d in k_dates if d not in have_p or d >= cutoff_refresh]
    if max_days is not None and len(todo) > max_days:
        # Prioritize most recent missing dates first if capped
        todo = todo[-max_days:]
    if not todo:
        print("Enrichment P: up to date.", flush=True)
        return 0
    cutoff_empty_mark = (date.fromisoformat(k_dates[-1]) - timedelta(days=7)).isoformat()
    t0 = time.time()
    total_races = 0
    done_days = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_fetch_one_day_preview, iso): iso for iso in todo}
        batch = []
        for fut in as_completed(futures):
            iso, rows, ver, fetched_at = fut.result()
            done_days += 1
            if rows is not None:
                batch.append((iso, rows, ver, fetched_at))
                total_races += len(rows)
            if len(batch) >= 25:
                snap_rows = []
                with db:
                    for d_iso, d_rows, d_ver, d_at in batch:
                        if d_rows:
                            db.executemany("INSERT OR REPLACE INTO archive VALUES (?,?,?,?,?)", d_rows)
                            if d_iso >= cutoff_refresh:
                                snap_rows.extend(_snapshot_rows_from_p(d_rows, d_at, d_ver))
                            db.execute("INSERT OR REPLACE INTO ingested VALUES ('P',?,(SELECT COUNT(*) FROM archive WHERE kind='P' AND race_date=?))", (d_iso, d_iso))
                        elif d_iso < cutoff_empty_mark:
                            db.execute("INSERT OR REPLACE INTO ingested VALUES ('P',?,(SELECT COUNT(*) FROM archive WHERE kind='P' AND race_date=?))", (d_iso, d_iso))
                record_snapshots(db, snap_rows)
                batch.clear()
            if done_days % 100 == 0 or done_days == len(todo):
                print(f"Enrichment P: {done_days}/{len(todo)} days ({total_races:,} races) in {time.time()-t0:.1f}s", flush=True)
        if batch:
            snap_rows = []
            with db:
                for d_iso, d_rows, d_ver, d_at in batch:
                    if d_rows:
                        db.executemany("INSERT OR REPLACE INTO archive VALUES (?,?,?,?,?)", d_rows)
                        if d_iso >= cutoff_refresh:
                            snap_rows.extend(_snapshot_rows_from_p(d_rows, d_at, d_ver))
                        db.execute("INSERT OR REPLACE INTO ingested VALUES ('P',?,(SELECT COUNT(*) FROM archive WHERE kind='P' AND race_date=?))", (d_iso, d_iso))
                    elif d_iso < cutoff_empty_mark:
                        db.execute("INSERT OR REPLACE INTO ingested VALUES ('P',?,(SELECT COUNT(*) FROM archive WHERE kind='P' AND race_date=?))", (d_iso, d_iso))
            record_snapshots(db, snap_rows)
    return total_races


def _fetch_venue_tides(jcd, lat, lon, start_iso, end_iso):
    url = (
        f"{OPEN_METEO_MARINE}?latitude={lat}&longitude={lon}"
        f"&hourly=sea_level_height_msl&start_date={start_iso}&end_date={end_iso}"
        f"&timezone=Asia%2FTokyo"
    )
    data, ver = _fetch_json_with_meta(url, timeout=25)
    fetched_at = utc_now_iso()
    hourly = (data or {}).get("hourly") or {}
    times = hourly.get("time") or []
    levels = hourly.get("sea_level_height_msl") or []
    by_day = {}
    for ts, lv in zip(times, levels):
        if not isinstance(ts, str) or len(ts) < 13 or not ts[11:13].isdigit():
            continue
        day_iso = ts[:10]
        hr = int(ts[11:13])
        arr = by_day.setdefault(day_iso, [None] * 24)
        if 0 <= hr < 24 and _num(lv) is not None:
            arr[hr] = round(float(lv), 3)
    return jcd, by_day, ver, fetched_at


def ingest_tides(db):
    """Ingest hourly Open-Meteo Marine sea-level tide data for all 12 tidal venues."""
    dates = [r[0] for r in db.execute("SELECT race_date FROM ingested WHERE kind='K' ORDER BY race_date")]
    recorded = {(day, venue) for day, venue in db.execute("SELECT race_date,jcd FROM archive WHERE kind='T'")}
    missing = {venue: [day for day in dates if (day, venue) not in recorded] for venue in TIDAL_VENUES}
    if not any(missing.values()):
        print("Enrichment T (tide): up to date.", flush=True)
        return 0
    t0 = time.time()
    all_by_day = {}
    snap_rows = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(_fetch_venue_tides, jcd, lat, lon, missing[jcd][0], missing[jcd][-1])
            for jcd, (lat, lon) in TIDAL_VENUES.items() if missing[jcd]
        ]
        for fut in as_completed(futures):
            jcd, by_day, ver, fetched_at = fut.result()
            for day_iso, arr in by_day.items():
                if day_iso in missing[jcd] and any(v is not None for v in arr):
                    all_by_day.setdefault(day_iso, {})[jcd] = arr
                    snap_rows.append(("boat_T", day_iso, jcd, 0, fetched_at, jst_deadline_utc(day_iso, "08:00"), ver, arr))
    if not all_by_day:
        print("Enrichment T (tide): Open-Meteo unavailable; continuing without update.", flush=True)
        return 0
    inserted = 0
    with db:
        for day_iso, venue_map in sorted(all_by_day.items()):
            rows = [
                ("T", day_iso, jcd, 0, json.dumps(arr, separators=(",", ":")))
                for jcd, arr in venue_map.items()
            ]
            db.executemany("INSERT INTO archive VALUES (?,?,?,?,?)", rows)
            count = db.execute("SELECT COUNT(*) FROM archive WHERE kind='T' AND race_date=?", (day_iso,)).fetchone()[0]
            db.execute("INSERT OR REPLACE INTO ingested VALUES ('T',?,?)", (day_iso, count))
            inserted += len(rows)
    record_snapshots(db, snap_rows)
    print(f"Enrichment T (tide): {len(all_by_day)} days ({inserted:,} venue-days) in {time.time()-t0:.1f}s", flush=True)
    return inserted


def snapshot_live(db, target_iso=None, include_tide=True, program_path=None):
    """Capture strictly timestamped pre-deadline snapshots of today's OpenAPI P and Open-Meteo T."""
    iso = target_iso or jst_today().isoformat()
    ymd = iso.replace("-", "")
    snap_rows = []
    opening = {}
    if program_path and program_path.is_file():
        program = json.loads(program_path.read_text())
        fetched = program.get("fetched_at")
        if program.get("date") == iso and fetched:
            for venue, races in program["venues"].items():
                for rno, deadline, title, boats, *extra in races:
                    header = extra[0] if extra else program.get("headers", {}).get(venue, {}).get(str(rno))
                    cutoff = jst_deadline_utc(iso, deadline)
                    if rno == 1 and cutoff:
                        opening[venue] = cutoff
                    if cutoff and fetched < cutoff:
                        snap_rows.append(("boat_B", iso, venue, rno, fetched, cutoff, "",
                                          {"title": title, "deadline": deadline, "boats": boats,
                                           **({"header": header} if header else {})}))
    # 1. OpenAPI live P snapshot (prefer today.json when capturing JST today, fallback dated JSON)
    urls = [f"{OPENAPI_V1}/today.json", f"{OPENAPI_V1}/{ymd[:4]}/{ymd}.json"] if iso == jst_today().isoformat() else [f"{OPENAPI_V1}/{ymd[:4]}/{ymd}.json"]
    p_captured = 0
    before_deadline = 0
    exhibition_complete = 0
    for url in urls:
        data, ver = _fetch_json_with_meta(url, timeout=15)
        fetched_at = utc_now_iso()
        if not data:
            continue
        rows = _extract_day_previews(iso, data, require_date=url.endswith("/today.json"))
        if rows:
            p_snaps = _snapshot_rows_from_p(rows, fetched_at, ver)
            snap_rows.extend(p_snaps)
            p_captured = len(p_snaps)
            before = [row for row in p_snaps if row[5] and row[4] < row[5]]
            before_deadline = len(before)
            exhibition_complete = sum(all(boat[13] is not None for boat in row[-1]["b"]) for row in before)
            break
    # 2. Open-Meteo Marine T forecast snapshot for the 12 tidal venues
    t_captured = 0
    if include_tide:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [
                pool.submit(_fetch_venue_tides, jcd, lat, lon, iso, iso)
                for jcd, (lat, lon) in TIDAL_VENUES.items()
            ]
            for fut in as_completed(futs):
                jcd, by_day, ver, fetched_at = fut.result()
                arr = by_day.get(iso)
                cutoff = opening.get(jcd)
                if cutoff and fetched_at < cutoff and arr and any(v is not None for v in arr):
                    snap_rows.append(("boat_T", iso, jcd, 0, fetched_at, cutoff, ver, arr))
                    t_captured += 1
    added = record_snapshots(db, snap_rows)
    job_summary(f"BOATRATE snapshots {iso}", f"P parsed={p_captured}, P before deadline={before_deadline}, "
                f"P complete exhibition before deadline={exhibition_complete}, T venues={t_captured}, "
                f"new observations={added}")
    if not p_captured:
        print("::warning::No racecard returned by the preview provider", flush=True)
    return added


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--db", default=".work/boatrace_history.sqlite")
    cli.add_argument("--max-days", type=int, default=None)
    cli.add_argument("--skip-tide", action="store_true")
    cli.add_argument("--program", type=Path, default=Path("boatrace/data/today_races.json"))
    cli.add_argument("--snapshot-live", action="store_true")
    cli.add_argument("--date", default=None)
    cli.add_argument("--workers", type=int, default=8)
    args = cli.parse_args()
    db = connect(args.db)
    if args.snapshot_live:
        snapshot_live(db, target_iso=args.date, include_tide=not args.skip_tide, program_path=args.program)
        return
    ingest_previews(db, max_days=args.max_days, workers=args.workers)
    if not args.skip_tide:
        ingest_tides(db)


if __name__ == "__main__":
    main()
