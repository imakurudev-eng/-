"""Fetch the official current and seasonal course tables for all 24 venues."""
import argparse
import json
from datetime import date
from html.parser import HTMLParser

from fetch_results_and_programs import connect
from official import BOAT, SourceUnavailable, download, parallel, today

VENUES = [f"{i:02}" for i in range(1, 25)]


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = {}
        self.label = None
        self.rows = None
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.rows = []
        elif tag == "tr" and self.rows is not None:
            self.row = []
        elif tag == "td" and self.row is not None:
            self.cell = ""

    def handle_data(self, data):
        if self.cell is not None:
            self.cell += data
        if self.rows is None:
            label = data.strip()
            if label == "コース別入着率＆決まり手":
                self.label = "recent"
            elif label in ("春季", "夏季", "秋季", "冬季"):
                self.label = dict(zip(("春季", "夏季", "秋季", "冬季"),
                                      ("spring", "summer", "autumn", "winter")))[label]

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None:
            self.row.append(self.cell.strip())
            self.cell = None
        if tag == "tr" and self.row is not None:
            if self.row:
                self.rows.append(self.row)
            self.row = None
        if tag == "table" and self.rows is not None:
            if self.label:
                if [r[0] for r in self.rows] != list("123456"):
                    raise ValueError(f"Unexpected venue table: {self.label}")
                self.tables[self.label] = [[float(x) for x in row[1:]] for row in self.rows]
            self.label, self.rows = None, None


def load(jcd):
    parser = Tables()
    parser.feed(download(f"{BOAT}/owpc/pc/data/stadium?jcd={jcd}").decode("utf-8"))
    if set(parser.tables) != {"recent", "spring", "summer", "autumn", "winter"}:
        raise ValueError(f"Missing course tables for jcd={jcd}")
    return jcd, parser.tables


def update(db, day):
    db.execute("CREATE TABLE IF NOT EXISTS stadium (jcd TEXT PRIMARY KEY, payload TEXT)")
    cached = db.execute("SELECT value FROM state WHERE key='stadiums_as_of'").fetchone()
    if cached and (day - date.fromisoformat(cached[0])).days < 7:
        return
    stored = {jcd for (jcd,) in db.execute("SELECT jcd FROM stadium")}

    def attempt(jcd):
        try:
            return load(jcd)
        except (SourceUnavailable, ValueError) as exc:
            # One unreadable page (a long closure, for example) must not stop results and predictions.
            if jcd not in stored:
                raise
            print(f"::warning::Course tables for jcd={jcd} keep their previous values: {exc}", flush=True)

    tables = list(filter(None, parallel(attempt, VENUES)))
    with db:
        db.executemany("INSERT OR REPLACE INTO stadium VALUES (?,?)",
                       [(jcd, json.dumps(table, separators=(",", ":"))) for jcd, table in tables])
        if len(tables) == len(VENUES):  # Otherwise the next evening tries again.
            db.execute("INSERT OR REPLACE INTO state VALUES ('stadiums_as_of',?)", (day.isoformat(),))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--db", default=".work/boatrace_history.sqlite")
    cli.add_argument("--date", type=date.fromisoformat, default=today())
    opts = cli.parse_args()
    update(connect(opts.db), opts.date)
