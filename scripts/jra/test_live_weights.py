import subprocess
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from live_weights import check_card_publication, recovery_needed, current_start, due, needs_record, observation, publish, scheduled, watch_from


DAY = "2026-12-20"
CARD = {
    "rid": "202606050611", "time": "15:20", "dcn": "pw01dde0106202605061120261220/00",
    "horses": [{"u": 1, "hid": "one"}, {"u": 2, "hid": "two"}, {"u": 3, "hid": "three"}],
}
HEADER = {
    "race_id": CARD["rid"], "race_date": DAY, "start_time": CARD["time"],
    "denma_cname": CARD["dcn"],
}
FIELD = [
    {"umaban": h["u"], "horse_id": h["hid"], "horse_weight": 480, "weight_diff": None,
     "odds": 5, "pop": 2} for h in CARD["horses"]
]
AT = "2026-12-20T05:27:00Z"


class TestWeightFeed(unittest.TestCase):
    def test_first_start_and_explicit_scratch(self):
        header = dict(HEADER, scratched=[{"u": 3, "reason": "取消"}])
        row = observation(DAY, CARD, (header, FIELD[:2], []), AT, "digest")
        self.assertEqual(row["runners"], [[1, "one", 480, None], [2, "two", 480, None]])
        self.assertEqual(row["scratched"], [[3, "取消"]])
        self.assertEqual(row["market"], [[5, 2], [5, 2]], "win odds and popularity in the order of the runners")
        self.assertEqual(row["fetched_at"], AT)

    def test_reject_incomplete_or_mismatched_card(self):
        for field in (FIELD[:2], FIELD[:2] + [FIELD[0]], FIELD[:2] + [dict(FIELD[2], horse_id="wrong")]):
            self.assertIsNone(observation(DAY, CARD, (HEADER, field, []), AT, "digest"))
        header = dict(HEADER, race_date="2026-12-19")
        self.assertIsNone(observation(DAY, CARD, (header, FIELD, []), AT, "digest"))

    def test_poll_boundaries(self):
        start = scheduled(DAY, CARD)
        self.assertFalse(due(start, start - timedelta(minutes=76), None))
        self.assertTrue(due(start, start - timedelta(minutes=75), None))
        self.assertFalse(due(start, start, None))
        row = observation(DAY, CARD, (HEADER, FIELD, []), AT, "digest")
        self.assertFalse(due(start, start - timedelta(minutes=35), row))
        self.assertTrue(due(start, start - timedelta(minutes=25), row))
        row["runners"][0][2] = None
        self.assertTrue(due(start, datetime.fromisoformat(AT) + timedelta(minutes=5), row))

    def test_first_morning_job_covers_racing_start(self):
        first = dict(CARD, time="09:40")
        self.assertLessEqual(watch_from(DAY, [first]), datetime.fromisoformat(DAY + "T07:23+09:00"))
        self.assertTrue(due(scheduled(DAY, first), datetime.fromisoformat(DAY + "T08:25+09:00"), None))

    def test_revised_start_and_last_check(self):
        header = dict(HEADER, start_time="15:25")
        row = observation(DAY, CARD, (header, FIELD, []), AT, "digest")
        self.assertEqual(row["previous_time"], "15:20")
        start = current_start(DAY, CARD, {"races": {CARD["rid"]: row}})
        self.assertEqual(start, datetime.fromisoformat(DAY + "T15:25+09:00"))
        row["fetched_at"] = (start - timedelta(minutes=6)).isoformat()
        self.assertFalse(due(start, start - timedelta(minutes=4), row))
        self.assertTrue(due(start, start - timedelta(minutes=3), row))
        self.assertFalse(due(start, start, row))


class TestRecordDispatch(unittest.TestCase):
    def setUp(self):
        self.row = {
            "runners": [[u, f"horse{u}", 480, None] for u in range(1, 6)],
            "scratched": [], "time": "15:20", "deadline": "15:18", "fetched_at": AT,
        }
        self.now = datetime.fromisoformat(AT) + timedelta(seconds=1)

    def test_only_material_changes(self):
        self.assertTrue(needs_record(DAY, None, self.row, self.now))
        refresh = dict(self.row, fetched_at=self.now.isoformat(), body_sha256="new hash")
        self.assertFalse(needs_record(DAY, self.row, refresh, self.now))
        changed = [[1, "horse1", 484, 4], *self.row["runners"][1:]]
        for row in (dict(self.row, runners=changed), dict(self.row, time="15:21"),
                    dict(self.row, deadline=None), dict(self.row, deadline="15:19")):
            self.assertTrue(needs_record(DAY, self.row, row, self.now))

    def test_only_eligible_fields_before_cutoff(self):
        runners = self.row["runners"]
        for row in (dict(self.row, scratched=[[6, "除外"]]), dict(self.row, runners=runners[:4]),
                    dict(self.row, runners=[[u, str(u), 480, 2] for u in range(1, 20)]),
                    dict(self.row, runners=[[1, "horse1", None, None], *runners[1:]]),
                    dict(self.row, deadline="15:05")):
            self.assertFalse(needs_record(DAY, None, row, self.now))
        cutoff = scheduled(DAY, self.row) - timedelta(minutes=15)
        self.assertTrue(needs_record(DAY, None, self.row, cutoff - timedelta(seconds=1)))
        self.assertFalse(needs_record(DAY, None, self.row, cutoff))
        self.assertFalse(needs_record(DAY, None, self.row, cutoff + timedelta(seconds=1)))

    def publish_mock(self, run, notify=True):
        feed = {"date": DAY, "races": {"one": self.row, "two": self.row}}
        with patch("live_weights.datetime", wraps=datetime) as clock, patch("live_weights.write_json"):
            clock.now.return_value = self.now
            pushed = publish(Path("unused/weights.json"), feed, {}, notify)
        return pushed, [call.args[0] for call in run.call_args_list]

    @staticmethod
    def _proc(rc=0):
        return subprocess.CompletedProcess(["git"], rc, b"", b"")

    @patch("live_weights.subprocess.run")
    def test_dispatch_once_after_successful_push_only(self, run):
        run.side_effect = [self._proc(0), self._proc(1), self._proc(0), self._proc(0), self._proc(0)]
        with patch("builtins.print"):
            pushed, commands = self.publish_mock(run)
        self.assertTrue(pushed)
        self.assertEqual([cmd[3] for cmd in commands[:-1]], ["add", "diff", "commit", "push"])
        self.assertEqual(commands[-1], ["gh", "workflow", "run", "race-records.yml", "--ref", "main",
                                        "-f", "trigger=weights"])
        run.reset_mock()
        run.side_effect = [self._proc(0), self._proc(1), self._proc(0), self._proc(0)]
        pushed, commands = self.publish_mock(run, notify=False)
        self.assertTrue(pushed)
        self.assertEqual(len(commands), 4)
        run.reset_mock()
        # Refused push + fetch failure: returns False and never dispatches race-records.
        run.side_effect = [self._proc(0), self._proc(1), self._proc(0), self._proc(1), self._proc(1)]
        with patch("time.sleep"), patch("builtins.print"):
            pushed, commands = self.publish_mock(run)
        self.assertFalse(pushed)
        self.assertTrue(all(cmd[0] == "git" for cmd in commands))

    @patch("live_weights.subprocess.run")
    def test_one_refused_push_does_not_stop_collection(self, run):
        # add, diff(1), commit, push(fail), fetch(0), merge-base(0=not moved), push(0), gh workflow run
        run.side_effect = [
            self._proc(0), self._proc(1), self._proc(0), self._proc(1),
            self._proc(0), self._proc(0), self._proc(0), self._proc(0),
        ]
        with patch("time.sleep"), patch("builtins.print"):
            pushed, commands = self.publish_mock(run)
        self.assertTrue(pushed)
        self.assertEqual([cmd[3] for cmd in commands[:-1]], ["add", "diff", "commit", "push", "fetch", "merge-base", "push"])
        self.assertEqual(commands[-1][:3], ["gh", "workflow", "run"])

    @patch("live_weights.subprocess.run")
    def test_dispatch_error_does_not_stop_collection(self, run):
        for exc in (subprocess.CalledProcessError(1, "gh"), FileNotFoundError(), subprocess.TimeoutExpired("gh", 20)):
            run.side_effect = [self._proc(0), self._proc(1), self._proc(0), self._proc(0), exc]
            with patch("builtins.print") as log:
                pushed, _ = self.publish_mock(run)
            self.assertTrue(pushed)
            self.assertIn("::warning::", log.call_args.args[0])

    def test_concurrent_weight_pushes_merge_cleanly(self):
        import json
        import tempfile

        def git(folder, *args):
            return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            remote = root / "remote.git"
            git(root, "init", "-q", "--bare", "-b", "jra-weights", str(remote))
            a, b = root / "a", root / "b"
            for i, folder in enumerate((a, b)):
                git(root, "clone", "-q", str(remote), str(folder))
                for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
                    git(folder, "config", k, v)
                if i == 0:
                    git(folder, "checkout", "-qB", "jra-weights")
                    git(folder, "commit", "-q", "--allow-empty", "-m", "seed")
                    git(folder, "push", "-q", "origin", "jra-weights")
            feed_a = {"date": DAY, "races": {"r1": dict(self.row, fetched_at="2026-12-20T05:27:00Z")}}
            feed_b = {"date": DAY, "races": {"r2": dict(self.row, fetched_at="2026-12-20T05:28:00Z")}}
            with patch("time.sleep"), patch("builtins.print"):
                self.assertTrue(publish(a / "weights.json", feed_a, {}, False))
                self.assertTrue(publish(b / "weights.json", feed_b, {}, False))
            merged = json.loads(git(remote, "show", "jra-weights:weights.json"))
            self.assertEqual(sorted(merged["races"]), ["r1", "r2"])


class TestCardRecovery(unittest.TestCase):
    now = datetime.fromisoformat("2026-12-20T12:37:00+09:00")

    def test_delayed_refresh_skips_duplicates(self):
        old = "2026-12-20 08:07 JST"
        self.assertTrue(recovery_needed(old, [], self.now))
        self.assertFalse(recovery_needed("2026-12-20 11:08 JST", [], self.now))
        self.assertTrue(recovery_needed("2026-12-20 11:07 JST", [], self.now))
        for status, start in [("in_progress", "01:20"), ("queued", "01:20"), ("completed", "03:20")]:
            job = {"status": status, "createdAt": DAY + "T" + start + ":00Z"}
            self.assertFalse(recovery_needed(old, [job], self.now))
        # A recent no-op success within 90m must NOT re-trigger recovery even if updated_at stayed old.
        recent_ok = {"status": "completed", "conclusion": "success",
                     "createdAt": DAY + "T02:20:00Z", "updatedAt": DAY + "T02:25:00Z"}
        self.assertFalse(recovery_needed(old, [recent_ok], self.now))
        # A failed run > 30m ago SHOULD still trigger recovery.
        recent_fail = {"status": "completed", "conclusion": "failure",
                       "createdAt": DAY + "T02:20:00Z", "updatedAt": DAY + "T02:25:00Z"}
        self.assertTrue(recovery_needed(old, [recent_fail], self.now))

    @patch("live_weights.subprocess.run")
    @patch("live_weights.subprocess.check_output")
    def test_recovery_requests_only_the_card_workflow(self, command, run):
        command.side_effect = ["2026-12-20 08:07 JST", "[]", subprocess.TimeoutExpired("gh", 15)]
        with patch("builtins.print") as log:
            check_card_publication(DAY, self.now)
            check_card_publication(DAY, self.now)
            self.assertIn("warning", log.call_args.args[0])
        run.assert_called_once_with(["gh", "workflow", "run", "jra-pipeline.yml", "--ref", "main",
                                     "-f", "phase=racecard"], check=True, timeout=20)
