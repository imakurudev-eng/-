import io
import json
import os
import re
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import checkpoint
from pace import CONFIG, JST, pace


def follow(start, card_day=None, config=CONFIG):
    """Follow the clock and its hand-overs from `start`; return the dispatches and the end."""
    clock = [datetime.fromisoformat(start).replace(tzinfo=JST)]
    sent = {name + ".yml": [] for name in
            ("race-shadow", "race-shadow-pacer", "daily-pipeline", "boat-odds", "race-records")}
    card_day = card_day or (lambda at, sent: at.date().isoformat())

    def sleep(seconds):
        assert seconds >= 0
        clock[0] += timedelta(seconds=seconds)

    def send(name, *args):
        sent[name].append(clock[0].strftime("%H:%M"))
        clock[0] += timedelta(seconds=5)

    while True:
        before = len(sent["race-shadow-pacer.yml"])
        with redirect_stdout(io.StringIO()):  # Its warnings would be shown as real ones on the run.
            pace(lambda: clock[0].astimezone(UTC), sleep, send, lambda: card_day(clock[0], sent), config)
        if len(sent["race-shadow-pacer.yml"]) == before:
            return sent, clock[0]


def run_day(start, config=CONFIG):
    sent, end = follow(start, config=config)
    assert not sent["daily-pipeline.yml"] and not sent["boat-odds.yml"] and not sent["race-records.yml"]
    return sent["race-shadow.yml"], sent["race-shadow-pacer.yml"], end


class PaceTest(unittest.TestCase):
    def test_every_tick_is_sent_once_from_any_start(self):
        day = [f"{h:02d}:{m}" for h in range(8, 23) for m in (12, 32, 52)][:44]
        for start in ("00:44:00", "03:59:30", "07:17:05"):
            ticks, handed, end = run_day("2026-12-24T" + start)
            self.assertEqual(ticks, day)
            self.assertLessEqual(len(handed), 5)
            self.assertEqual(end.strftime("%d %H:%M"), "24 22:32")
        self.assertEqual(run_day("2026-12-24T14:35:00")[0][0], "14:52")

    def test_clock_stops_after_hours_and_outside_the_window(self):
        for start in ("2026-12-24T22:40:00", "2026-12-21T09:00:00", "2027-01-21T09:00:00"):
            self.assertEqual(run_day(start)[:2], ([], []))
        self.assertEqual(len(run_day("2027-01-20T08:00:00")[0]), 44)


    def test_missing_program_is_requested_and_its_followers_are_started_once(self):
        def after_request(at, sent):
            asked = sent["daily-pipeline.yml"]
            return at.date().isoformat() if asked and at.strftime("%H:%M") >= "05:12" else "2026-12-23"

        for start in ("2026-12-24T05:08:00", "2026-12-24T02:50:00"):  # the second hands over before 08:12
            sent, _ = follow(start, after_request)
            self.assertEqual(sent["daily-pipeline.yml"], [start[11:16]])
            self.assertEqual(len(sent["boat-odds.yml"]), 1)
            self.assertLessEqual(sent["boat-odds.yml"][0], "08:12")
            self.assertEqual(len(sent["race-records.yml"]), 1)
            self.assertEqual(len(sent["race-shadow.yml"]), 44)

    def test_program_that_never_comes_is_requested_again_without_empty_captures(self):
        sent, _ = follow("2026-12-24T21:55:00", lambda at, sent: "2026-12-23")
        self.assertEqual(sent["daily-pipeline.yml"], ["21:55", "22:12"])
        self.assertEqual((sent["race-shadow.yml"], sent["boat-odds.yml"]), ([], []))

    def test_failed_lookup_neither_stops_captures_nor_hides_a_missing_program(self):
        def first_fails(at, sent):
            return None if at.strftime("%H:%M") < "21:20" else "2026-12-23"

        sent, _ = follow("2026-12-24T21:00:00", first_fails)
        self.assertEqual(sent["race-shadow.yml"], ["21:12"])
        self.assertEqual(sent["daily-pipeline.yml"][0], "21:32")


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
