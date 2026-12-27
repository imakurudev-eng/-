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
    @staticmethod
    def _proc(rc=0):
        return subprocess.CompletedProcess(["git"], rc, b"", b"")

    @patch("live_results.subprocess.run")
    def test_one_refused_push_does_not_stop_collection(self, run):
        # add, diff(1), commit, push(fail), fetch(0), merge-base(0), push(0)
        run.side_effect = [
            self._proc(0), self._proc(1), self._proc(0), self._proc(1),
            self._proc(0), self._proc(0), self._proc(0),
        ]
        with patch("time.sleep"), patch("builtins.print"), patch("live_results.write_json"):
            pushed = publish(Path("unused/results.json"), {"date": DAY, "races": {}})
        self.assertTrue(pushed)
        self.assertEqual([call.args[0][3] for call in run.call_args_list],
                         ["add", "diff", "commit", "push", "fetch", "merge-base", "push"])

    def test_concurrent_result_pushes_merge_cleanly(self):
        import json
        import tempfile

        def git(folder, *args):
            return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            remote = root / "remote.git"
            git(root, "init", "-q", "--bare", "-b", "jra-results", str(remote))
            a, b = root / "a", root / "b"
            for i, folder in enumerate((a, b)):
                git(root, "clone", "-q", str(remote), str(folder))
                for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
                    git(folder, "config", k, v)
                if i == 0:
                    git(folder, "checkout", "-qB", "jra-results")
                    git(folder, "commit", "-q", "--allow-empty", "-m", "seed")
                    git(folder, "push", "-q", "origin", "jra-results")
            row_a = {"result": RESULT, "fetched_at": NOW.isoformat(), "first_fetched_at": NOW.isoformat()}
            row_b = {"result": RESULT, "fetched_at": (NOW + timedelta(minutes=2)).isoformat(),
                     "first_fetched_at": (NOW + timedelta(minutes=2)).isoformat()}
            with patch("time.sleep"), patch("builtins.print"):
                self.assertTrue(publish(a / "results.json", {"date": DAY, "races": {"r1": row_a}}))
                self.assertTrue(publish(b / "results.json", {"date": DAY, "races": {"r2": row_b}}))
            merged = json.loads(git(remote, "show", "jra-results:results.json"))
            self.assertEqual(sorted(merged["races"]), ["r1", "r2"])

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

    def test_delayed_race_still_gets_one_payout_recheck(self):
        # Race scheduled 13:20, delayed +45m so first result arrives at 14:05 (> start+35m).
        delayed_first = datetime.fromisoformat(DAY + "T14:05:00+09:00")
        row = {"fetched_at": delayed_first.isoformat(), "first_fetched_at": delayed_first.isoformat(), "result": RESULT}
        self.assertFalse(due(DAY, CARD, row, delayed_first + timedelta(minutes=10)))
        self.assertTrue(due(DAY, CARD, row, delayed_first + timedelta(minutes=25)))
        rechecked = dict(row, fetched_at=(delayed_first + timedelta(minutes=25)).isoformat())
        self.assertFalse(due(DAY, CARD, rechecked, delayed_first + timedelta(minutes=40)))

    @patch("live_results.jra.result_links", return_value={})
    def test_outage_keeps_existing_result(self, links):
        row = {"fetched_at": NOW.isoformat(), "result": RESULT}
        feed = {"date": DAY, "races": {CARD["rid"]: row}}
        self.assertFalse(collect(DAY, {"09": [CARD]}, feed, NOW + timedelta(minutes=30)))
        self.assertEqual(feed["races"][CARD["rid"]], row)
