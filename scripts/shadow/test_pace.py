import io
import json
import os
import re
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import checkpoint
from pace import CONFIG, JST, pace


def run_day(start, config=CONFIG):
    """Follow the clock and its hand-overs from `start`; return (captures, hand-overs, end)."""
    clock = [datetime.fromisoformat(start).replace(tzinfo=JST)]
    sent = {"race-shadow.yml": [], "race-shadow-pacer.yml": []}

    def sleep(seconds):
        assert seconds >= 0
        clock[0] += timedelta(seconds=seconds)

    def send(name, *args):
        sent[name].append(clock[0].strftime("%H:%M"))
        clock[0] += timedelta(seconds=5)

    while True:
        before = len(sent["race-shadow-pacer.yml"])
        pace(lambda: clock[0].astimezone(UTC), sleep, send, config)
        if len(sent["race-shadow-pacer.yml"]) == before:
            return sent["race-shadow.yml"], sent["race-shadow-pacer.yml"], clock[0]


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
