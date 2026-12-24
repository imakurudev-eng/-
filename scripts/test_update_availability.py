import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import fetch_results_and_programs as boat
import official
import today_card
from jra import fetch_jra as jra


class ProgramRecoveryTests(unittest.TestCase):
    def test_only_restore_the_component_that_is_missing(self):
        import hashlib
        from board_recovery import action
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        day = "2026-12-20"
        prev = "2026-12-19"

        def put(name, obj):
            (folder / (name+".json")).write_text(json.dumps(obj))

        for name in ("model_params", "racer_features", "local_course_counts"):
            put(name, {"as_of": prev})
        put("local_affinity", {"_as_of": prev})
        put("boatrace_data", {"meta": {"to": prev}})
        self.assertEqual(action(folder, day), "program")
        card = {"date": day, "fetched_at": "2026-12-19T23:00:00Z", "venues": {"01": [[1]]}}
        put("today_races", card)
        self.assertEqual(action(folder, day), "board")
        put("program_scores", dict(card, races=[1], features_as_of=prev, model_as_of=prev,
                                   model_sha256=hashlib.sha256((folder/"model_params.json").read_bytes()).hexdigest()))
        self.assertEqual(action(folder, day), "current")
        self.assertEqual(action(folder, "2026-12-21"), "program")
        self.assertEqual(action(folder, prev), "blocked")


class TodayCardTests(unittest.TestCase):
    """The evening run publishes the day's program through a real clone and the real push script."""
    DAY = "2026-12-24"

    def git(self, where, *args):
        return subprocess.run(["git", *args], cwd=where, check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.origin, self.clone = folder / "origin.git", folder / "clone"
        self.git(folder, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(folder, "clone", "-q", str(self.origin), str(self.clone))
        self.configure(self.clone)
        data = self.clone / "boatrace/data"
        data.mkdir(parents=True)
        for name in ("model_params", "racer_features", "local_course_counts"):
            (data / (name + ".json")).write_text(json.dumps({"as_of": "2026-12-23"}))
        (data / "local_affinity.json").write_text(json.dumps({"_as_of": "2026-12-23"}))
        (data / "boatrace_data.json").write_text(json.dumps({"meta": {"to": "2026-12-23"}}))
        self.card(data, "2026-12-23")
        scripts = self.clone / "scripts"
        (scripts / "shadow").mkdir(parents=True)
        shutil.copy(Path(today_card.__file__).with_name("push_data.sh"), scripts)
        (scripts / "check_web_size.py").write_text("")
        # The stub counts its calls and stays pending until `ready_at`.
        (scripts / "fetch_results_and_programs.py").write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "n = Path('.work/calls'); n.parent.mkdir(exist_ok=True)\n"
            "k = int(n.read_text()) + 1 if n.exists() else 1; n.write_text(str(k))\n"
            "if k < int(Path('.work/ready_at').read_text()): sys.exit(75)\n"
            "out = Path(sys.argv[3]); out.parent.mkdir(exist_ok=True)\n"
            f"out.write_text(json.dumps({{'date': '{self.DAY}', 'fetched_at': 'x', 'venues': {{'01': [[1]]}}}}))\n")
        (scripts / "shadow/export_board.py").write_text(
            "import sys\nfrom pathlib import Path\nd = Path(sys.argv[2])\n"
            "(d / 'program_scores.json').write_bytes((d / 'today_races.json').read_bytes())\n")
        (self.clone / ".gitignore").write_text(".work\n")
        self.git(self.clone, "add", ".")
        self.git(self.clone, "commit", "-qm", "evening")
        self.git(self.clone, "push", "-q", "origin", "HEAD:main")
        (self.clone / ".work").mkdir()
        self.enterContext(patch.object(today_card, "ROOT", self.clone))
        self.pauses = self.enterContext(patch.object(today_card.time, "sleep"))

    def configure(self, where):
        self.git(where, "config", "user.name", "t")
        self.git(where, "config", "user.email", "t@example.com")
        self.git(where, "config", "commit.gpgsign", "false")

    def card(self, data, day):
        for name in ("today_races", "program_scores"):
            (data / (name + ".json")).write_text(json.dumps({"date": day, "fetched_at": "x", "venues": {"01": [[1]]}}))

    def published(self):
        return [json.loads(self.git(self.origin, "show", f"main:boatrace/data/{name}.json"))["date"]
                for name in ("today_races", "program_scores")]

    def test_program_and_scores_are_pushed_together_after_a_short_wait(self):
        (self.clone / ".work/ready_at").write_text("3")
        self.assertTrue(today_card.publish(self.DAY))
        self.assertEqual(self.published(), [self.DAY, self.DAY])
        self.assertEqual(self.pauses.call_count, 2)

    def test_pending_program_leaves_the_previous_publication(self):
        (self.clone / ".work/ready_at").write_text("9")
        before = self.git(self.origin, "rev-parse", "main")
        self.assertFalse(today_card.publish(self.DAY))
        self.assertEqual(self.git(self.origin, "rev-parse", "main"), before)
        self.assertEqual((self.clone / ".work/calls").read_text(), "4")

    def test_program_published_meanwhile_is_left_alone(self):
        other = self.clone.with_name("other")
        self.git(other.parent, "clone", "-q", str(self.origin), str(other))
        self.configure(other)
        self.card(other / "boatrace/data", self.DAY)
        self.git(other, "commit", "-qam", "morning")
        self.git(other, "push", "-q", "origin", "HEAD:main")
        head = self.git(self.origin, "rev-parse", "main")
        self.assertFalse(today_card.publish(self.DAY))
        self.assertEqual(self.git(self.origin, "rev-parse", "main"), head)
        self.assertFalse((self.clone / ".work/calls").exists())

    def test_only_a_run_near_midnight_waits_for_the_next_day(self):
        at = lambda h, m: datetime(2026, 12, 23, h, m, tzinfo=today_card.JST)
        self.assertEqual([today_card.wait_seconds(at(*t)) for t in ((5, 8), (14, 30), (22, 59))], [0, 0, 0])
        self.assertEqual(today_card.wait_seconds(at(23, 28)), 77 * 60)


class BoatArchiveTests(unittest.TestCase):
    def test_daytime_runs_stop_before_a_potentially_partial_results_archive(self):
        day = date(2026, 12, 17)
        self.assertEqual(boat.daily_archive_end(day, datetime(2026, 12, 17, 15, tzinfo=boat.JST)),
                         date(2026, 12, 16))
        self.assertEqual(boat.daily_archive_end(day, datetime(2026, 12, 17, 23, tzinfo=boat.JST)), day)

    def test_forbidden_archive_is_retryable_on_the_next_run(self):
        connection = MagicMock()
        connection.getresponse.return_value.__enter__.return_value.status = 403
        with patch.object(official, "LOCAL", SimpleNamespace()), patch.object(official, "getproxies", return_value={}), \
             patch.object(official.http.client, "HTTPSConnection", return_value=connection):
            with self.assertRaisesRegex(official.SourceUnavailable, "HTTP 403"):
                official.download(f"{official.MBRACE}/od2/K/202612/k261216.lzh", missing=True)
        connection.close.assert_called_once()

        day = date(2026, 12, 16)
        db = boat.connect(":memory:")
        self.addCleanup(db.close)
        with patch.object(boat, "print") as report, \
             patch.object(boat, "download", side_effect=[official.SourceUnavailable("HTTP 403"), b"archive"]), \
             patch.object(boat, "unpack", return_value=b"text"), patch.object(boat, "parse", return_value={("01", 1): {}}):
            self.assertEqual(boat.ingest(db, [("K", day)], defer_unavailable=True), {("K", str(day)): False})
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ingested").fetchone()[0], 0)
            self.assertEqual(boat.ingest(db, [("K", day)], defer_unavailable=True), {("K", str(day)): True})
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ingested").fetchone()[0], 1)
        self.assertIn("HTTP 403", report.call_args_list[0].args[0])


class JraRacecardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.summary = self.enterContext(patch.object(jra, "job_summary"))
        directory = Path(temp.name)
        self.args = SimpleNamespace(db=directory / "history.sqlite", output=directory / "today.json",
                                    workers=1, pause=0, keep_existing=True)
        existing = {"dates": ["2026-12-13"], "days": {"2026-12-13": {"06": [{"rno": 1}]}}}
        self.published = json.dumps(existing).encode()
        self.args.output.write_bytes(self.published)

    def test_empty_index_keeps_published_racecards(self):
        with patch.object(jra, "jra_request", return_value="<html>出馬表</html>") as request:
            jra.refresh_racecard(self.args)
        request.assert_called_once()
        self.summary.assert_called_once()
        self.assertEqual(self.args.output.read_bytes(), self.published)

    def test_reuse_only_verified_race_links_from_the_same_day(self):
        day = "2026-12-20"
        card = {"rid": "202606050611", "dcn": "pw01dde0106202605061120261220/00", "rno": 11}
        cached = {"days": {day: {"06": [card]}}}
        self.assertEqual(jra.same_day_links(cached, day), [card["dcn"]])
        self.assertEqual(jra.same_day_links(cached, "2026-12-21"), [])
        card["rno"] = 10
        self.assertEqual(jra.same_day_links(cached, day), [])

    def test_missing_racecard_keeps_published_racecards(self):
        with patch.object(jra, "jra_request", side_effect=["pw01drl123/F0", "pw01dde123/F1", "", None]), \
             patch.object(jra, "cname_to_race_id", return_value=("123", "2026-12-17")), \
             patch.object(jra, "fetch_baba_info", return_value={}):
            jra.refresh_racecard(self.args)
        self.summary.assert_called_once()
        self.assertEqual(self.args.output.read_bytes(), self.published)

    def test_unexpected_error_remains_a_failure(self):
        with patch.object(jra, "cmd_racecard", side_effect=ValueError("invalid structure")):
            with self.assertRaisesRegex(ValueError, "invalid structure"):
                jra.refresh_racecard(self.args)


if __name__ == "__main__":
    unittest.main()
