from pathlib import Path
import subprocess
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from live_results import valid_result, collect, due, publish

DAY = "2026-12-20"
CARD = {"rid": "202609050607", "rno": 7, "time": "13:20",
        "horses": [{"u": n, "hid": str(n)} for n in range(1, 6)]}
RESULT = {"result_cname": "pw01sde0109202605060720261220/00", "time": "13:20",
          "starters": [[n, str(n)] for n in range(1, 6)],
          "podium": [{"u": n, "fin": n} for n in range(1, 4)],
          "payouts": {"3連単": [{"c": "1-2-3", "p": 1200}]}}
NOW = datetime.fromisoformat(DAY + "T13:30:00+09:00")


class ResultTest(unittest.TestCase):
    @patch("live_results.subprocess.run")
    def test_one_refused_push_does_not_stop_collection(self, run):
        run.side_effect = [None, None, subprocess.CalledProcessError(1, "git push"), None]
        with patch("time.sleep"), patch("builtins.print"), patch("live_results.write_json"):
            publish(Path("unused/results.json"), {"date": DAY, "races": {}})
        self.assertEqual([call.args[0][3] for call in run.call_args_list], ["add", "commit", "push", "push"])

    def test_require_official_identity(self):
        self.assertTrue(valid_result(DAY, "09", CARD, RESULT))
        self.assertFalse(valid_result(DAY, "06", CARD, RESULT))
        self.assertFalse(valid_result("2026-12-19", "09", CARD, RESULT))
        self.assertFalse(valid_result(DAY, "09", CARD, dict(RESULT, starters=[[1, "x"]])))
        self.assertFalse(valid_result(DAY, "09", CARD, dict(RESULT, podium=RESULT["podium"][:2])))
        self.assertFalse(valid_result(DAY, "09", CARD, dict(RESULT, podium=[{"u": 1, "fin": 1}]*3)))

    def test_wait_then_recheck_once(self):
        self.assertFalse(due(DAY, CARD, None, NOW - timedelta(minutes=7)))
        self.assertTrue(due(DAY, CARD, None, NOW - timedelta(minutes=6)))
        row = {"fetched_at": NOW.isoformat(), "result": RESULT}
        self.assertFalse(due(DAY, CARD, row, NOW))
        later = NOW + timedelta(minutes=30)
        self.assertTrue(due(DAY, CARD, row, later))
        self.assertFalse(due(DAY, CARD, dict(row, fetched_at=later.isoformat()), later))

    @patch("live_results.jra.result_links", return_value={})
    def test_outage_keeps_existing_result(self, links):
        row = {"fetched_at": NOW.isoformat(), "result": RESULT}
        feed = {"date": DAY, "races": {CARD["rid"]: row}}
        self.assertFalse(collect(DAY, {"09": [CARD]}, feed, NOW + timedelta(minutes=30)))
        self.assertEqual(feed["races"][CARD["rid"]], row)
