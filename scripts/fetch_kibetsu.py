"""Decode the official fan-book format using byte offsets, before CP932 decoding."""
import argparse
import json
import subprocess
from datetime import date, timedelta

from fetch_results_and_programs import connect
from official import BOAT, SourceUnavailable, download, parallel, today, unpack

SCHEMA = """CREATE TABLE IF NOT EXISTS fan (
  period TEXT, reg INTEGER, payload TEXT, PRIMARY KEY(period,reg)
) WITHOUT ROWID;"""


def parse(raw, period):
    def record(row):
        def s(a, b):
            return row[a:b].decode("cp932").strip()

        def n(a, b):
            return int(s(a, b) or 0)

        effective = date(2000 + int(period[:2]) + (period[2:] == "10"), 1 if period[2:] == "10" else 7, 1)
        end = date(int(s(187, 191)), int(s(191, 193)), int(s(193, 195)))
        if end >= effective or end.strftime("%y%m") != period:
            raise ValueError(f"Unexpected effective date in fan{period}: {end}")
        courses = []
        for i in range(6):
            base = 82 + 13 * i
            ranks = 198 + 34 * i
            courses.append([n(base, base + 3), *[n(ranks + 3*j, ranks + 3*j + 3) for j in range(3)],
                            n(base + 7, base + 10) / 100])
        return [n(0, 4), s(4, 20), s(20, 35), s(35, 39), s(39, 41),
                "F" if s(48, 49) == "2" else "M", n(49, 51), n(170, 174) / 100,
                n(58, 62) / 100, n(79, 82) / 100, end.isoformat(), effective.isoformat(), courses]

    rows = [row.rstrip(b"\r") for row in raw.split(b"\n") if row.strip()]
    if len(rows) < 1000 or any(len(row) != 416 for row in rows):
        raise ValueError(f"Unexpected fan{period} layout")
    records = [record(row) for row in rows]
    if len({r[0] for r in records}) != len(records):
        raise ValueError(f"Duplicate registrations in fan{period}")
    return records


def load(period):
    file = f"fan{period}"
    body = download(f"{BOAT}/static_extra/pc_static/download/data/kibetsu/{file}.lzh")
    return period, parse(unpack(body, f"{file}.txt"), period)


def update(db, day):
    """Store every period in effect by tomorrow, because the evening run prepares tomorrow's card."""
    db.execute(SCHEMA)
    periods = [f"{y % 100:02}{month:02}" for y in range(day.year - 5, day.year + 1) for month in (4, 10)
               if date(y + (month == 10), 1 if month == 10 else 7, 1) <= day + timedelta(days=1)]
    available = set(p for (p,) in db.execute("SELECT DISTINCT period FROM fan"))

    def attempt(period):
        try:
            return load(period)
        except (SourceUnavailable, ValueError, subprocess.CalledProcessError) as exc:
            # A late or changed file for the newest period must not stop results and predictions.
            if period != periods[-1] or periods[-2] not in available:
                raise
            print(f"::warning::fan{period} is not usable, so fan{periods[-2]} stays in use: {exc}", flush=True)

    for period, rows in filter(None, parallel(attempt, [p for p in periods if p not in available])):
        with db:
            db.executemany("INSERT INTO fan VALUES (?,?,?)",
                           ((period, row[0], json.dumps(row, ensure_ascii=False, separators=(",", ":"))) for row in rows))
    with db:
        db.execute("DELETE FROM fan WHERE period < ?", (periods[0],))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--db", default=".work/boatrace_history.sqlite")
    cli.add_argument("--date", type=date.fromisoformat, default=today())
    opts = cli.parse_args()
    update(connect(opts.db), opts.date)
