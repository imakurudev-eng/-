import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/jra"), str(ROOT / "scripts")]
from export_jra_json import observed_stables
from fetch_jra import init_db
from race_snapshots import record_snapshots


def card(day, fetched, *trainers):
    entries = [[u, 1, "h", "j", tid, "牡", 3, 56.0, 0, 0, stable, None, None, "", ""]
               for u, (tid, stable) in enumerate(trainers, 1)]
    return "jra_denma", day, "06", 11, fetched, None, "", {"entries": entries}


class ObservedStableTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "jra.sqlite"

    def test_racecards_override_the_uniform_table_and_the_latest_card_wins(self):
        with closing(init_db(self.db)) as con:
            with con:
                con.executemany("INSERT INTO trainers VALUES (?, '', '', '美浦')", [("01151",), ("01126",), ("00399",)])
            record_snapshots(con, [
                card("2026-12-20", "2026-12-19T02:00:00Z", ("01151", "栗東"), ("01126", "美浦"), ("01200", "栗東"), ("", "本会外")),
                card("2026-12-13", "2026-12-12T02:00:00Z", ("01200", "美浦"), ("01126", "")),
            ])
        self.assertEqual(observed_stables(self.db), {"01151": "栗東", "01126": "美浦", "01200": "栗東"})

    def test_history_without_racecards_gives_no_affiliation(self):
        sqlite3.connect(self.db).close()
        self.assertEqual(observed_stables(self.db), {})


if __name__ == "__main__":
    unittest.main()
