"""Parse and store the B/K schedules and results from the official archive."""
import argparse
import json
import math
import re
import sqlite3
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from functools import partial

from official import JST, MBRACE, SourceUnavailable, days, download, months_ago, parallel, today, unpack, write_json
from race_snapshots import OBSERVATIONS, job_summary

SCHEMA = """
CREATE TABLE IF NOT EXISTS archive (
  kind TEXT, race_date TEXT, jcd TEXT, rno INTEGER, payload TEXT,
  PRIMARY KEY(kind,race_date,jcd,rno)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ingested (
  kind TEXT, race_date TEXT, race_count INTEGER NOT NULL,
  PRIMARY KEY(kind,race_date)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;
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
K_PARSER_VERSION = "2"
FINISH = re.compile(rb"^\s*([0-9A-Z]{1,2})\s+([1-6])\s+(\d{4})\s")
PROGRAM = re.compile(rb"^([1-6])\s+(\d{4}).{16}([AB][12])")
CONDITIONS = re.compile(r"H\s*\d+\s*m\s*(.*?)\s+風\s*(.*?)\s*(\d+)\s*m\s+波\s*(\d+)\s*cm", re.I)
PAYOUT = re.compile(r"^\s*(単勝|複勝|2連単|2連複|拡連複|3連単|3連複)\s+(.+)$")
NO_RESULTS = "全レース終了後に登録されます".encode("cp932")


def connect(path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA + OBSERVATIONS + ";")
    return db


def utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def jst_deadline_utc(race_date, hhmm):
    if not race_date or not hhmm or ":" not in str(hhmm):
        return None
    try:
        h, m = map(int, str(hhmm).strip().split(":")[:2])
        dt = datetime.fromisoformat(f"{race_date}T{h:02d}:{m:02d}:00").replace(tzinfo=JST)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except ValueError:
        return None


def program_boat(line, match):
    frame, reg, grade = match.groups()
    name = line[6:14].decode("cp932").strip()
    motor, hull = number(line[46:49]), number(line[55:58])
    return [int(frame), int(reg), name, grade.decode(), int(motor) if motor is not None else None, number(line[49:55]),
            int(hull) if hull is not None else None, number(line[58:64]), line[65:77].decode("cp932").strip(),
            number(line[24:29]), number(line[29:35]), number(line[35:40]), number(line[40:46]),
            number(line[14:16]), number(line[20:22])]


def number(value):
    try:
        normalized = unicodedata.normalize("NFKC", value.decode("cp932")).strip()
        result = float(normalized)
        return result if math.isfinite(result) else None
    except (ValueError, UnicodeDecodeError):
        return None


def result_boat(line, match):
    finish, frame, reg = match.groups()
    # The name occupies 16 bytes after the separating space. The equipment and
    # timing columns are fixed-width, including marks for scratches/fouls.
    value = line[match.end() + 16:]
    exhibition = number(value[9:14].strip())
    course = number(value[14:18].strip())
    st = number(value[18:26].strip())
    return [int(frame), int(reg), int(finish) if finish.isdigit() else finish.decode(),
            int(course) if course in range(1, 7) else None,
            exhibition if exhibition and 5 <= exhibition <= 9 else None, st]


def parse(raw, kind, *, closed=False):
    """Races by venue and number. None: the results are not complete yet.

    The K file names every venue of the day. One without results has only a notice: during the day it is still racing,
    and once the day is closed all its races were called off.
    """
    archive_lines = raw.strip().split(b"\n")
    if not archive_lines or archive_lines[0].strip() != f"START{kind}".encode() or archive_lines[-1].strip() != f"FINAL{kind}".encode():
        raise ValueError(f"{kind}: incomplete archive markers")
    waiting = kind == "K" and NO_RESULTS in raw
    if waiting and not closed:
        return None
    races = {}
    venue = race = None
    title = ""
    venues = set()
    for line in archive_lines:
        line = line.rstrip(b"\r")
        marker = re.fullmatch(rb"(\d\d)" + kind.encode() + rb"BGN", line.strip())
        if marker:
            venue = marker[1].decode()
            if not 1 <= int(venue) <= 24:
                raise ValueError(f"Unknown venue {venue}")
            venues.add(venue)
            race, title = None, ""
            continue
        if re.fullmatch(rb"\d\d" + kind.encode() + rb"END", line.strip()):
            venue = race = None
        if venue is None:
            continue
        if race is not None:
            candidate = line
            if kind == "K" and not FINISH.match(candidate):
                # Normalize only the status prefix, preserving fixed-width result fields.
                prefix = re.match(rb"^(\s*)(\S+)(\s+[1-6]\s+\d{4}\s)", line)
                if prefix:
                    status = unicodedata.normalize("NFKC", prefix[2].decode("cp932"))
                    if re.fullmatch(r"[0-9A-Z]{1,2}", status):
                        candidate = prefix[1] + status.encode("ascii") + line[prefix.end(2):]
            match = (PROGRAM if kind == "B" else FINISH).match(candidate)
            if match:
                race["boats"].append(program_boat(candidate, match) if kind == "B" else result_boat(candidate, match))
                continue
        native = line.decode("cp932")
        text = unicodedata.normalize("NFKC", native).strip()
        if not text and race is None:
            continue
        if race is None and re.match(rb"^ {10}[^ ]", line) and text and not text.startswith("*"):
            if not re.match(r"\d+R\s", text):
                title = text
        head = re.match(r"^(\d{1,2})R\s+(.*)$", text)
        if head and (re.search(r"H\s*\d+\s*m", head[2], re.I) or
                     any(mark in head[2] for mark in ("中止", "不成立"))):
            rno = int(head[1])
            if not 1 <= rno <= 12:
                raise ValueError(f"Invalid race number: {text}")
            if kind == "K" and re.match(r"^\s{9,}\d", native) and "H" not in text:
                continue  # payout summary, above the detailed results
            race = races[venue, rno] = {"boats": [], "title": title, "header": head[2]}
            if kind == "B":
                deadline = re.search(r"締切予定\s*(\d{1,2}:\d\d)", text)
                race["deadline"] = deadline[1].zfill(5) if deadline else None
            else:
                race["conditions"] = list(CONDITIONS.search(text).groups()) if CONDITIONS.search(text) else None
                race["payouts"] = {}
            continue
        if kind == "K" and race is not None:
            decision = re.search(r"(逃げ|差し|まくり差し|まくり|抜き|恵まれ)\s*$", text)
            if "スタートタイミ" in text and decision:
                race["method"] = decision[1]
            payment = PAYOUT.match(text)
            if payment:
                race["payouts"].setdefault(payment[1], []).extend(payment[2].split())
    if waiting and not races:
        return None  # no venue raced
    empty_or_cancelled = kind == "K" and all(
        any(status in race["header"] for status in ("中止", "不成立")) for race in races.values()
    )
    if not venues or not races or (not any(r["boats"] for r in races.values()) and not empty_or_cancelled):
        raise ValueError(f"{kind}: no parseable racing records")
    for key, item in races.items():
        frames = [boat[0] for boat in item["boats"]]
        if len(frames) != len(set(frames)):
            raise ValueError(f"{kind}: duplicate frames at {key}")
    return races


def load(item, *, defer_unavailable=False):
    kind, day = item
    file = f"{kind.lower()}{day:%y%m%d}"
    url = f"{MBRACE}/od2/{kind}/{day:%Y%m}/{file}.lzh"
    try:
        payload = download(url, missing=True)
    except SourceUnavailable as exc:
        if not defer_unavailable:
            raise
        print(f"::warning::Official archive deferred for a later run: {exc}", flush=True)
        payload = None
    # The K file of a day is complete before midnight. Leave some hours for a late one.
    closed = datetime.now(JST) >= datetime.combine(day + timedelta(days=1), time(6), JST)
    return kind, day.isoformat(), parse(unpack(payload, f"{file}.txt"), kind, closed=closed) if payload else None


def ingest(db, batch, refresh=False, *, defer_unavailable=False):
    present = set(db.execute("SELECT kind,race_date FROM ingested"))
    work = [(kind, day) for kind, day in batch if refresh or (kind, day.isoformat()) not in present]
    statuses = {}
    for kind, iso, races in parallel(partial(load, defer_unavailable=defer_unavailable), work):
        statuses[kind, iso] = races is not None
        if races is None:
            print(f"{kind} {iso}: official archive unavailable", flush=True)
            continue
        with db:
            db.execute("DELETE FROM archive WHERE kind=? AND race_date=?", (kind, iso))
            db.executemany("INSERT INTO archive VALUES (?,?,?,?,?)",
                           ((kind, iso, jcd, rno, json.dumps(race, ensure_ascii=False, separators=(",", ":")))
                            for (jcd, rno), race in races.items()))
            db.execute("INSERT OR REPLACE INTO ingested VALUES (?,?,?)", (kind, iso, len(races)))
    return statuses


def export_today(day, path):
    _, iso, races = load(("B", day))
    if races is None:
        raise SourceUnavailable(f"Official program unavailable for {iso}")
    venues = {}
    for (jcd, rno), race in sorted(races.items()):
        boats = sorted(race["boats"])
        if [b[0] for b in boats] != list(range(1, 7)) or len({b[1] for b in boats}) != 6:
            continue
        header = race["header"].split("H", 1)[0].strip()
        venues.setdefault(jcd, []).append([rno, race["deadline"], race["title"], boats, header])
    if not venues:
        raise RuntimeError(f"No six-boat programs for {iso}")
    write_json(path, {"date": iso, "fetched_at": utc_now_iso(), "venues": venues})


def daily_archive_end(target, now):
    # A delayed or manually triggered evening job can run while today's K file is still partial.
    latest = now.date() - timedelta(days=int(now.hour < 22))
    return min(target, latest)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["backfill", "daily", "morning"])
    parser.add_argument("--db", default=".work/boatrace_history.sqlite")
    parser.add_argument("--date", type=date.fromisoformat, default=today())
    parser.add_argument("--months", type=int, choices=range(12, 25), default=24)
    parser.add_argument("--chunk-days", type=int, choices=range(1, 91), default=30)
    parser.add_argument("--segment", type=int, choices=range(4))
    parser.add_argument("--output", default="boatrace/data/today_races.json")
    args = parser.parse_args()
    if args.mode == "morning":
        try:
            export_today(args.date, args.output)
        except SourceUnavailable as exc:
            print(f"Official daily program pending: {exc}", flush=True)
            raise SystemExit(75)
        return
    db = connect(args.db)
    if args.mode == "backfill":
        end = args.date - timedelta(days=1)
        timeline = list(days(months_ago(args.date, args.months), end))
        segment = timeline
        if args.segment is not None:
            width = (len(timeline) + 3) // 4
            segment = timeline[args.segment * width:(args.segment + 1) * width]
        for offset in range(0, len(segment), args.chunk_days):
            chunk = segment[offset:offset + args.chunk_days]
            print(f"Backfill {chunk[0]} to {chunk[-1]}", flush=True)
            ingest(db, [(kind, day) for day in chunk for kind in ("B", "K")])
    else:
        end = daily_archive_end(args.date, datetime.now(JST))
        if not db.execute("SELECT 1 FROM ingested WHERE kind='K' LIMIT 1").fetchone():
            raise RuntimeError("Run backfill-history first")
        latest = date.fromisoformat(db.execute("SELECT MAX(race_date) FROM ingested WHERE kind='K'").fetchone()[0])
        start = max(months_ago(end, 24), min(latest + timedelta(days=1), end - timedelta(days=6)))
        for offset in range(0, (end - start).days + 1, args.chunk_days):
            chunk = list(days(start + timedelta(days=offset), min(end, start + timedelta(days=offset + args.chunk_days - 1))))
            ingest(db, [(kind, day) for day in chunk for kind in ("B", "K")], defer_unavailable=True)
        # Self-heal any unpaired B/K days from the past 30 days caused by earlier transient 403/503 archive gaps.
        heal_floor = max(months_ago(end, 24), end - timedelta(days=30)).isoformat()
        unpaired_k = [
            date.fromisoformat(r[0]) for r in db.execute(
                """SELECT b.race_date FROM ingested b
                   LEFT JOIN ingested k ON k.race_date=b.race_date AND k.kind='K'
                   WHERE b.kind='B' AND k.race_date IS NULL AND b.race_date >= ? AND b.race_date <= ?""",
                (heal_floor, end.isoformat()),
            )
        ]
        unpaired_b = [
            date.fromisoformat(r[0]) for r in db.execute(
                """SELECT k.race_date FROM ingested k
                   LEFT JOIN ingested b ON b.race_date=k.race_date AND b.kind='B'
                   WHERE k.kind='K' AND b.race_date IS NULL AND k.race_date >= ? AND k.race_date <= ?""",
                (heal_floor, end.isoformat()),
            )
        ]
        heal_items = [("K", d) for d in unpaired_k] + [("B", d) for d in unpaired_b]
        if heal_items:
            print(f"Self-healing {len(heal_items)} unpaired B/K archive(s) from {heal_floor}..{end}", flush=True)
            ingest(db, heal_items, defer_unavailable=True)
        latest_pair = db.execute("""SELECT MAX(k.race_date) FROM ingested k JOIN ingested b USING(race_date)
                                    WHERE k.kind='K' AND b.kind='B'""").fetchone()[0]
        job_summary("BOATRATE official archives", f"Latest paired B/K archive: {latest_pair or 'none'}. "
                    + (f"Results through {end} are pending; later runs will retry."
                       if not latest_pair or latest_pair < end.isoformat() else f"Results through {end} are available."))
        row_ver = db.execute("SELECT value FROM state WHERE key='k_parser_version'").fetchone()
        if not row_ver or row_ver[0] != K_PARSER_VERSION:
            mig_start = max(months_ago(end, 24), end - timedelta(days=180))
            mig_end = date.fromisoformat(db.execute("SELECT MAX(race_date) FROM ingested WHERE kind='K'").fetchone()[0])
            print(f"K parser v{K_PARSER_VERSION} migration: refreshing K {mig_start}..{mig_end} for F-code recovery", flush=True)
            for offset in range(0, (mig_end - mig_start).days + 1, args.chunk_days):
                chunk = list(days(mig_start + timedelta(days=offset),
                                  min(mig_end, mig_start + timedelta(days=offset + args.chunk_days - 1))))
                ingest(db, [("K", day) for day in chunk], refresh=True)
            with db:
                db.execute("INSERT OR REPLACE INTO state VALUES ('k_parser_version', ?)", (K_PARSER_VERSION,))
    with db:
        if args.mode == "backfill":
            db.execute("INSERT OR REPLACE INTO state VALUES ('k_parser_version', ?)", (K_PARSER_VERSION,))
        for table in ("archive", "ingested", "pre_race_snapshots", "pre_race_snapshot_observations"):
            db.execute(f"DELETE FROM {table} WHERE race_date < ?", (months_ago(end, 24).isoformat(),))
        paired = db.execute("""SELECT COUNT(*) FROM ingested b JOIN ingested k USING(race_date)
                              WHERE b.kind='B' AND k.kind='K'""").fetchone()[0]
        print(f"{paired} paired archive days", flush=True)
        if args.mode == "backfill" and args.segment in (None, 3):
            range_pairs = db.execute("""SELECT COUNT(*) FROM ingested b JOIN ingested k USING(race_date)
                                        WHERE b.kind='B' AND k.kind='K' AND race_date BETWEEN ? AND ?""",
                                     (str(timeline[0]), str(timeline[-1]))).fetchone()[0]
            if range_pairs < len(timeline) * 0.90:
                raise RuntimeError("Fewer than 90% of requested days have paired official archives")
    db.close()


if __name__ == "__main__":
    main()
