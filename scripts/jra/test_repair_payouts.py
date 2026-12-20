import hashlib
import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import repair_payouts as payouts


DAY = "2026-12-12"
RACES = ("202606050301", "202606050302")
TICKETS = [{"c": "3-1-2", "p": 12300, "pop": None}]


def page(number, combo="3-1-2", amount="12,300"):
    rows = "".join(
        f'<tr><td class="place">{rank}</td><td class="num">{horse}</td>'
        f'<td class="time">1:09.{rank}</td></tr>' for rank, horse in enumerate((3, 1, 2), 1)
    )
    html = f"""<div class="race_header">2026年12月12日 5回中山3日
    <img src="race_num_{number}.png"><div class="cell course">芝1,200メートル</div></div>
    <table>{rows}</table><section><div class="refund_area">
    <dl><dt>単勝</dt><dd><div class="line"><div class="num">3</div><div class="yen">200円</div></div></dd></dl>
    <dl><dt>3連単</dt><dd><div class="line"><div class="num">{combo}</div>
    <div class="yen">{amount}円</div></div></dd></dl></div></section>"""
    response = io.BytesIO(html.encode("cp932"))
    response.url = payouts.RESULT_URL
    return response


class HistoryRepairTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE races (race_id TEXT PRIMARY KEY, race_date, payload);
            CREATE TABLE entries (race_id, finish, umaban);
            INSERT INTO races VALUES ('other','2026-12-19','{}');
        """)
        for rid in RACES:
            payload = {"result_cname": f"pw01sde100620260503{rid[-2:]}20261212/D2", "laps": [10.1],
                       "payouts": {"単勝": [{"c": "3", "p": 300}]}}
            self.db.execute("INSERT INTO races VALUES (?,?,?)", (rid, DAY, json.dumps(payload)))
            self.db.executemany("INSERT INTO entries VALUES (?,?,?)", [(rid, 1, 3), (rid, 2, 1), (rid, 3, 2)])
        self.db.commit()
        data = json.dumps([[DAY, rid, TICKETS] for rid in RACES], sort_keys=True, separators=(",", ":"))
        self.args = SimpleNamespace(cards=None, date=[DAY], race_id=None, apply=True, pause=0, limit=2,
                                    expected_trifectas_sha256=hashlib.sha256(data.encode()).hexdigest())

    def run_repair(self, *responses):
        with patch.object(payouts, "urlopen", side_effect=responses), redirect_stdout(io.StringIO()):
            return payouts.repair(self.args, self.db)

    def test_repeat_does_not_fetch_or_write(self):
        self.assertEqual(self.run_repair(page(1), page(2)), 2)
        count = self.db.total_changes
        self.assertEqual(self.run_repair(), 0)
        self.assertEqual(self.db.total_changes, count)
        for rid, raw in self.db.execute("SELECT race_id,payload FROM races"):
            if rid == "other":
                self.assertEqual(raw, "{}")
            else:
                result = json.loads(raw)
                self.assertEqual(result["laps"], [10.1])
                self.assertEqual(result["payouts"], {"3連単": TICKETS, "単勝": [{"c": "3", "p": 300}]})

    def test_incomplete_source_or_changed_amount_rolls_back_all_rows(self):
        before = list(self.db.iterdump())
        for bad in (OSError("offline"), page(1), page(2, "1-3-2"), page(2, amount="12,400")):
            with self.subTest(response=bad):
                with self.assertRaises(RuntimeError):
                    self.run_repair(page(1), bad)
                self.assertEqual(list(self.db.iterdump()), before)

    def test_limit_and_missing_races(self):
        self.args.limit = 1
        with self.assertRaisesRegex(RuntimeError, "limit"):
            self.run_repair()
        with self.db:
            self.db.execute("DELETE FROM races WHERE race_id=?", (RACES[1],))
        before = list(self.db.iterdump())
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            self.run_repair(page(1))
        self.assertEqual(list(self.db.iterdump()), before)

    def test_already_filled_payouts_are_also_verified(self):
        self.run_repair(page(1), page(2))
        with self.db:
            self.db.execute("UPDATE races SET payload=replace(payload, '12300', '12301')")
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            self.run_repair()
