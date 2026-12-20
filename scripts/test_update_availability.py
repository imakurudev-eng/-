import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import fetch_results_and_programs as boat
import official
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
