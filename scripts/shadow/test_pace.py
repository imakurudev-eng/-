import io
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import checkpoint
import pace
from pace import JST, SHIFT


class Day:
    """A simulated day: the clock, the published program and the dispatches of a chain of shifts."""

    def __init__(self, start, deadline="22:50", published=None, handover=40):
        self.at = datetime.fromisoformat(start).replace(tzinfo=JST)
        self.deadline, self.handover = deadline, handover
        self.published = published or (lambda day: True)
        self.sent = {}  # workflow -> times
        self.odds = []  # start of the odds watch in each shift
        self.shifts = 0

    def now(self):
        return self.at.astimezone(UTC)

    def sleep(self, seconds):
        assert seconds >= 0
        self.at += timedelta(seconds=seconds)

    def dispatch(self, name, *args):
        self.sent.setdefault(name, []).append(self.at)
        self.sleep(2)

    def times(self, name):
        return [t.strftime("%H:%M") for t in self.sent.get(name, [])]

    def last_deadline(self):
        return datetime.fromisoformat(f"{self.at.date()}T{self.deadline}:00+09:00") if self.published(self) else None

    def captured_since(self, t):
        return any(at >= t for at in self.sent.get("race-shadow.yml", []))

    def run(self):
        """Follow the shifts of the day. Each job ends with its odds watch, and the next one takes a while to start."""
        while True:
            self.shifts += 1
            stop = self.at + SHIFT
            with redirect_stdout(io.StringIO()):  # Its warnings would be shown as real ones on the run.
                left = pace.pace(self.now, self.sleep, self.dispatch, self.last_deadline, self.captured_since,
                                 lambda: self.odds.append(self.at), stop)
            if not left:
                return self
            self.at = max(self.at, stop) + timedelta(seconds=self.handover)


ALL_DAY = [f"{h:02d}:{m}" for h in range(8, 23) for m in (12, 32, 52)][:44]


class PaceTest(unittest.TestCase):
    def test_every_capture_is_started_once_from_any_start(self):
        """Also when a shift ends right before a capture time and the next one starts after it."""
        times = pace.capture_times(datetime(2026, 12, 24, tzinfo=JST))
        self.assertEqual([t.strftime("%H:%M") for t in times], ALL_DAY)
        late = 0
        for minute in range(0, 480, 7):
            for second, handover in ((0, 40), (15, 90), (30, 20), (50, 90)):
                start = f"2026-12-24T{minute // 60:02d}:{minute % 60:02d}:{second:02d}"
                day = Day(start, handover=handover).run()
                self.assertEqual(list(day.sent), ["race-shadow.yml"])
                self.assertEqual(len(day.odds), day.shifts)
                sent = day.sent["race-shadow.yml"]
                self.assertEqual([max(t for t in times if t <= at) for at in sent], times, start)
                delays = [(at - t).total_seconds() for at, t in zip(sent, times)]
                self.assertLessEqual(max(delays), handover + 5)
                late += max(delays) > 5
        self.assertGreater(late, 0)  # Some of them did fall between two shifts.

    def test_captures_go_on_after_an_outage(self):
        self.assertEqual(Day("2026-12-24T14:35:00").run().times("race-shadow.yml")[:2], ["14:35", "14:52"])

    def test_captures_end_when_no_forecast_can_be_recorded(self):
        for deadline, last in (("20:40", "20:32"), ("20:53", "20:32"), ("20:55", "20:52"), ("22:50", "22:32")):
            day = Day("2026-12-24T08:00:00", deadline).run()
            self.assertEqual(day.times("race-shadow.yml"), ALL_DAY[:ALL_DAY.index(last) + 1])
        self.assertEqual(Day("2026-12-24T20:44:00", "20:45").run().sent, {})

    def test_only_the_odds_watch_runs_after_hours_and_outside_the_window(self):
        def unused(*args):
            raise AssertionError("no lookup is needed")

        for start in ("2026-12-21T09:00:00", "2027-01-21T00:44:00", "2027-01-21T09:00:00"):
            day = Day(start, published=unused)
            day.captured_since = unused
            self.assertEqual((day.run().sent, len(day.odds), day.shifts), ({}, 1, 1))
        day = Day("2026-12-24T22:40:00", published=unused)
        day.sent["race-shadow.yml"] = [datetime(2026, 12, 24, 22, 32, 1, tzinfo=JST)]
        self.assertEqual((len(day.run().sent["race-shadow.yml"]), len(day.odds)), (1, 1))
        self.assertEqual(len(Day("2027-01-20T08:00:00").run().sent["race-shadow.yml"]), 44)

    def test_missing_program_is_requested_and_its_followers_are_started_once(self):
        def after_request(day):
            return day.times("daily-pipeline.yml") and day.at.strftime("%H:%M") >= "05:12"

        for start in ("05:08", "02:50"):
            day = Day(f"2026-12-24T{start}:00", published=after_request).run()
            self.assertEqual(day.times("daily-pipeline.yml"), [start])
            self.assertEqual(day.times("race-shadow.yml"), ALL_DAY)
            self.assertEqual(len(day.sent["race-records.yml"]), 1)
            self.assertLessEqual(day.odds[0].strftime("%H:%M"), "05:18")
        # The day is over: the next pipeline run starts the watch again.
        self.assertEqual(Day("2026-12-24T23:59:00", published=after_request).run().sent, {})

    def test_program_that_never_comes_is_requested_again_without_empty_captures(self):
        day = Day("2026-12-24T21:55:00", published=lambda day: False).run()
        self.assertEqual(day.times("daily-pipeline.yml"), ["21:55", "22:12"])
        self.assertEqual(list(day.sent), ["daily-pipeline.yml"])
        night = Day("2026-12-24T00:03:00", published=lambda day: day.at.hour >= 9).run()
        self.assertEqual(night.times("daily-pipeline.yml"), ["00:03", "05:15", "08:12", "08:32", "08:52"])
        self.assertEqual(night.times("race-shadow.yml")[0], "09:12")


class KeepTest(unittest.TestCase):
    def test_failed_task_starts_again_until_the_shift_ends(self):
        def keep(*results):
            """Let each start of the task take some minutes, then return the result or raise it."""
            clock = [datetime(2026, 12, 24, 9, tzinfo=UTC)]
            stop, starts, results = clock[0] + timedelta(hours=1), [], iter(results)

            def sleep(seconds):
                clock[0] += timedelta(seconds=seconds)

            def task():
                starts.append(round((stop - clock[0]).total_seconds() / 60))
                minutes, result = next(results)
                sleep(minutes * 60)
                if isinstance(result, Exception):
                    raise result
                return result

            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                return pace.keep(task, lambda: clock[0], sleep, stop), starts

        self.assertEqual(keep((60, False)), (False, [60]))
        self.assertEqual(keep((10, OSError()), (5, subprocess.TimeoutExpired("odds", 1)), (9, True)), (True, [60, 49, 43]))
        self.assertEqual(keep((57, OSError()), (3, OSError())), (None, [60, 2]))
        self.assertEqual(keep((59.5, OSError())), (None, [60]))

    def test_each_start_uses_the_published_odds_and_returns_the_result(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = root / pace.ODDS

        def git(where, *args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                            "-C", str(where), *args], check=True, capture_output=True)

        git(root, "init", "-q", "-b", "boat-odds", "origin")
        (root / "origin/odds.json").write_text("published")
        git(root / "origin", "add", ".")
        git(root / "origin", "commit", "-qm", "odds")
        git(root, "clone", "-q", str(root / "origin"), str(folder))
        (folder / "odds.json").write_text("damaged")
        (folder / ".git/index.lock").touch()
        (root / "scripts").mkdir()
        (root / "scripts/boat_live_odds.py").write_text(
            "import os, sys\nfrom pathlib import Path\n"
            "assert sys.argv[1:] == ['--publish', '.work/boat-odds', '--max-hours', '1.2500'], sys.argv\n"
            "assert Path('.work/boat-odds/odds.json').read_text() == 'published'\n"
            "open(os.environ['GITHUB_OUTPUT'], 'a').write(Path('result').read_text())\n"
            "sys.exit(int(Path('code').read_text()))\n")
        self.enterContext(patch.object(pace, "ROOT", root))
        for code, result in (("0", "finished=true\n"), ("0", "finished=false\n"), ("3", "finished=true\n")):
            (root / "code").write_text(code)
            (root / "result").write_text(result)
            if code == "0":
                self.assertIs(pace.run_odds(1.25), "true" in result)
            else:
                self.assertRaises(subprocess.CalledProcessError, pace.run_odds, 1.25)


class ShiftTest(unittest.TestCase):
    """The captures and the odds watch run side by side. A failure of one does not stop the other."""

    def shift(self, captures, odds, hours=5.2):
        """Run a shift. Return its output, its exit code and its dispatches."""
        self.enterContext(patch.object(pace, "SHIFT", timedelta(hours=hours)))
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                patch.dict(os.environ, GITHUB_OUTPUT=folder + "/out"), patch.object(pace.time, "sleep"), \
                patch.object(pace, "pace", captures), patch.object(pace, "run_odds", odds), \
                patch.object(pace, "dispatch") as dispatch:
            code = 0
            try:
                pace.main()
            except SystemExit as exc:
                code = exc.code
            return Path(folder, "out").read_text(), code, [call.args for call in dispatch.call_args_list]

    def test_the_day_is_finished_when_both_are(self):
        for left, done, finished in ((False, True, "true"), (True, True, "false"), (False, False, "false")):
            self.assertEqual(self.shift(lambda *args: left, lambda hours: done), (f"finished={finished}\n", 0, []))

    def test_each_half_starts_again_after_its_own_failure(self):
        order, both = [], threading.Barrier(2, timeout=30)

        def captures(now, sleep, dispatch, last_deadline, captured_since, ready, stop):
            order.append("captures")
            if order.count("captures") < 3:
                raise RuntimeError("before the program was seen")
            both.wait()  # The odds watch has started in the meantime.
            return False

        def odds(hours):
            self.assertAlmostEqual(hours, 5.2, 2)
            order.append("odds")
            if order.count("odds") < 2:
                raise RuntimeError("odds")
            both.wait()
            return True

        self.assertEqual(self.shift(captures, odds), ("finished=true\n", 0, []))
        self.assertEqual((order.count("captures"), order.count("odds")), (3, 2))

    def test_failure_that_lasts_is_shown_and_the_next_shift_still_comes(self):
        def broken(*args):
            raise RuntimeError("broken")

        failed = ("finished=false\n", 1, [("boat-odds.yml", "-f", "watch=true")])
        self.assertEqual(self.shift(lambda *args: False, broken, 0.01), failed)
        self.assertEqual(self.shift(broken, lambda hours: True, 0.01), failed)

    def test_shift_without_a_program_is_no_failure(self):
        def captures(now, sleep, dispatch, last_deadline, captured_since, ready, stop):
            while now() < stop:
                pass
            return True

        def odds(hours):
            raise AssertionError("no time is left for it")

        self.assertEqual(self.shift(captures, odds, 0.00001), ("finished=false\n", 0, []))

    def test_odds_wait_for_the_program(self):
        order = []

        def captures(now, sleep, dispatch, last_deadline, captured_since, ready, stop):
            order.append("program")
            ready()
            return True

        def odds(hours):
            order.append("odds")
            return True

        self.assertEqual(self.shift(captures, odds), ("finished=false\n", 0, []))
        self.assertEqual(order, ["program", "odds"])


class LookupTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.program = root / pace.PROGRAM
        self.program.parent.mkdir(parents=True)
        self.enterContext(patch.object(pace, "ROOT", root))
        self.api = self.enterContext(patch.object(pace.subprocess, "check_output"))
        self.today = datetime.now(JST).date().isoformat()
        self.enterContext(redirect_stdout(io.StringIO()))

    def card(self, day, *clocks):
        return json.dumps({"date": day, "venues": {"01": [[1, c] for c in clocks], "02": [[1, "08:35"]]}}).encode()

    def test_program_of_the_checkout_needs_no_lookup(self):
        self.program.write_bytes(self.card(self.today, "20:45", None, "20:15"))
        self.assertEqual(pace.last_deadline().isoformat(), self.today + "T20:45:00+09:00")
        self.api.assert_not_called()

    def test_program_published_later_is_kept_for_the_odds_watch(self):
        old, new = self.card("2026-12-01", "20:45"), self.card(self.today, "22:50")
        self.program.write_bytes(old)
        odd = json.dumps({"date": self.today, "venues": {"01": [[1]]}}).encode()
        for reply in (old, subprocess.TimeoutExpired("gh", 30), b"{}", b"[]", odd):
            self.api.side_effect = [reply]
            self.assertIsNone(pace.last_deadline())
            self.assertEqual(self.program.read_bytes(), old)
        self.api.side_effect = [new]
        self.assertEqual(pace.last_deadline().isoformat(), self.today + "T22:50:00+09:00")
        self.assertEqual(self.program.read_bytes(), new)

    def test_unknown_latest_capture_counts_as_missing(self):
        t = datetime(2026, 12, 24, 12, 12, tzinfo=JST)
        for reply, known in (("2026-12-24T03:12:01Z\n", True), ("2026-12-24T02:52:02Z\n", False), ("null\n", False),
                             (OSError("network"), False)):
            self.api.side_effect = [reply]
            self.assertIs(pace.captured_since(t), known)


class CheckpointListTest(unittest.TestCase):
    def test_busy_period_is_collected_completely_within_the_request_budget(self):
        now = datetime(2027, 1, 1, 16, 31, tzinfo=UTC)
        repo, runs, artifacts = "o/r", [], []

        def add(at, title, name):
            n = len(runs) + 1
            runs.append({"id": n, "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "conclusion": "success",
                         "display_title": f"Prospective race audit {title}", "head_repository": {"full_name": repo}})
            artifacts.append({"id": n * 10, "name": f"{name}-{n}-1", "workflow_run": {"id": n},
                              "created_at": runs[-1]["created_at"]})

        start = datetime(2026, 12, 10, tzinfo=UTC)
        for i in range(1300):
            at = start + timedelta(minutes=24 * i)
            if at >= now:
                break
            add(at, "checkpoint" if i == 450 else "capture", "paired-ledger" if i == 450 else "race-pairs")
        previous = runs[450]
        calls, taken = [], []

        def api(path):
            calls.append(path)
            if path.endswith("/zip"):
                taken.append(int(path.split("/")[-2]))
                raw = io.BytesIO()
                with zipfile.ZipFile(raw, "w") as z:
                    z.writestr("empty.jsonl", b"")
                return raw.getvalue()
            page = int(re.search(r"&page=(\d+)", path)[1])
            if "/workflows/" in path:
                since, until = re.search(r"created=([\d-]+)\.\.([\d-]+)&", path).groups()
                key, items = "workflow_runs", [r for r in runs if since <= r["created_at"][:10] <= until]
            else:
                key, items = "artifacts", artifacts
            return json.dumps({key: items[::-1][:1000 if key == "workflow_runs" else None][(page - 1) * 100:page * 100]})

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp, patch.object(checkpoint, "api", api), \
                patch.object(checkpoint, "datetime", Clock), patch.dict(os.environ, GITHUB_REPOSITORY=repo):
            os.chdir(tmp)
            try:
                checkpoint.main()
                self.assertTrue(Path("paired-ledger.jsonl.gz").exists())
            finally:
                os.chdir(cwd)
        limit = (datetime.fromisoformat(previous["created_at"]) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(sorted(taken), [r["id"] * 10 for r in runs if r["created_at"] >= limit])
        self.assertLess(len(calls) - len(taken), 40)


if __name__ == "__main__":
    unittest.main()
