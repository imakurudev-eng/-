import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import fetch_kibetsu
import fetch_results_and_programs as boat
import fetch_stadiums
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
        (data / "long_forecast.json").write_text(json.dumps({"date": "2026-12-23"}))
        scripts = self.clone / "scripts"
        (scripts / "shadow").mkdir(parents=True)
        shutil.copy(Path(today_card.__file__).with_name("push_data.sh"), scripts)
        (scripts / "check_web_size.py").write_text("")
        (scripts / "boat_long.py").write_text(
            "import json\nfrom pathlib import Path\nd = Path('boatrace/data')\n"
            "if Path('.work/no_history').exists(): raise SystemExit(1)\n"
            "day = json.loads((d / 'today_races.json').read_bytes())['date']\n"
            "(d / 'long_forecast.json').write_text(json.dumps({'date': day}))\n")
        # The stub counts its calls and stays pending until `ready_at`.
        (scripts / "fetch_results_and_programs.py").write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "n = Path('.work/calls'); n.parent.mkdir(exist_ok=True)\n"
            "k = int(n.read_text()) + 1 if n.exists() else 1; n.write_text(str(k))\n"
            "if k < int(Path('.work/ready_at').read_text()): sys.exit(75)\n"
            "out = Path(sys.argv[3]); out.parent.mkdir(exist_ok=True)\n"
            f"out.write_text(json.dumps({{'date': '{self.DAY}', 'fetched_at': 'x', 'venues': {{'01': [[1]]}}}}))\n")
        (scripts / "shadow/export_board.py").write_text(
            "import hashlib, json, sys\nfrom pathlib import Path\nd = Path(sys.argv[2])\n"
            "card = json.loads((d / 'today_races.json').read_bytes())\n"
            "data = Path('boatrace/data'); model = (data / 'model_params.json').read_bytes()\n"
            "card.update(races=[1], model_sha256=hashlib.sha256(model).hexdigest(),\n"
            "            model_as_of=json.loads(model)['as_of'],\n"
            "            features_as_of=json.loads((data / 'racer_features.json').read_bytes())['as_of'])\n"
            "(d / 'program_scores.json').write_text(json.dumps(card))\n")
        (self.clone / ".gitignore").write_text(".work\n")
        self.git(self.clone, "add", ".")
        self.git(self.clone, "commit", "-qm", "evening")
        self.git(self.clone, "push", "-q", "origin", "HEAD:main")
        (self.clone / ".work").mkdir()
        self.enterContext(patch.object(today_card, "ROOT", self.clone))
        self.pauses = self.enterContext(patch.object(today_card.time, "sleep"))
        self.report = self.enterContext(patch.object(today_card, "print", create=True))

    def configure(self, where):
        self.git(where, "config", "user.name", "t")
        self.git(where, "config", "user.email", "t@example.com")
        self.git(where, "config", "commit.gpgsign", "false")

    def card(self, data, day):
        for name in ("today_races", "program_scores"):
            (data / (name + ".json")).write_text(json.dumps({"date": day, "fetched_at": "x", "venues": {"01": [[1]]}}))

    def published(self):
        return [json.loads(self.git(self.origin, "show", f"main:boatrace/data/{name}.json"))["date"]
                for name in ("today_races", "program_scores", "long_forecast")]

    def test_program_and_scores_are_pushed_together_after_a_short_wait(self):
        (self.clone / ".work/ready_at").write_text("3")
        self.assertTrue(today_card.publish(self.DAY))
        self.assertEqual(self.published(), [self.DAY] * 3)
        self.assertEqual(self.pauses.call_count, 2)

    def test_program_is_published_without_the_long_run_forecast_when_that_fails(self):
        (self.clone / ".work/ready_at").write_text("1")
        (self.clone / ".work/no_history").touch()
        self.assertTrue(today_card.publish(self.DAY))
        self.assertEqual(self.published(), [self.DAY, self.DAY, "2026-12-23"])
        self.assertIn("::warning::", self.report.call_args.args[0])

    def test_pending_program_leaves_the_previous_publication(self):
        (self.clone / ".work/ready_at").write_text("9")
        before = self.git(self.origin, "rev-parse", "main")
        self.assertFalse(today_card.publish(self.DAY))
        self.assertEqual(self.git(self.origin, "rev-parse", "main"), before)
        self.assertEqual((self.clone / ".work/calls").read_text(), "4")
        self.assertIn("::warning::", self.report.call_args.args[0])

    def morning(self, features):
        """Another run publishes the day's program, scored with the results up to `features`."""
        other = self.clone.with_name("other")
        self.git(other.parent, "clone", "-q", str(self.origin), str(other))
        self.configure(other)
        data = other / "boatrace/data"
        self.card(data, self.DAY)
        latest = (data / "racer_features.json").read_bytes()
        (data / "racer_features.json").write_text(json.dumps({"as_of": features}))
        subprocess.run([sys.executable, "scripts/shadow/export_board.py", "--directory", str(data)], cwd=other, check=True)
        (data / "racer_features.json").write_bytes(latest)
        self.git(other, "commit", "-qam", "morning")
        self.git(other, "push", "-q", "origin", "HEAD:main")

    def test_program_published_meanwhile_is_left_alone(self):
        self.morning("2026-12-23")
        head = self.git(self.origin, "rev-parse", "main")
        self.assertFalse(today_card.publish(self.DAY))
        self.assertEqual(self.git(self.origin, "rev-parse", "main"), head)
        self.assertFalse((self.clone / ".work/calls").exists())

    def test_program_published_before_the_evening_results_is_scored_again(self):
        self.morning("2026-12-22")
        program = self.git(self.origin, "show", "main:boatrace/data/today_races.json")
        self.assertTrue(today_card.publish(self.DAY))
        scores = json.loads(self.git(self.origin, "show", "main:boatrace/data/program_scores.json"))
        self.assertEqual((scores["date"], scores["features_as_of"]), (self.DAY, "2026-12-23"))
        self.assertEqual(self.git(self.origin, "show", "main:boatrace/data/today_races.json"), program)
        self.assertFalse((self.clone / ".work/calls").exists())
        self.assertFalse(today_card.publish(self.DAY))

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

    def test_a_called_off_venue_does_not_withhold_the_results_of_the_others(self):
        # Its notice stays in the file for good, as for Amagasaki on 2026-05-16.
        called_off = ["13KBGN", "", "ボートレース尼　崎", "データは、この場の全レース終了後に登録されます。", "", "13KEND"]
        raced = ["10KBGN", "   1R       予　　選　　                 H1800m  晴　  風  南西　 5m  波　  5cm",
                 *(f"  0{n}  {n} 400{n} 白　井　　弘　文 52   33  6.87   {n}    0.11     1.51.0" for n in range(1, 7)), "", "10KEND"]

        def results(clock, *venues):
            text = "\r\n".join(["STARTK", *sum(venues, []), "FINALK"]).encode("cp932")
            with patch.object(boat, "download", return_value=b"archive"), patch.object(boat, "unpack", return_value=text), \
                 patch.object(boat, "datetime", wraps=datetime) as now:
                now.now.return_value = datetime(2026, 5, *clock, tzinfo=boat.JST)
                return boat.load(("K", date(2026, 5, 16)))[2]

        self.assertIsNone(results((16, 23, 59), called_off, raced))  # It could still be racing.
        others = results((17, 6), called_off, raced)
        self.assertEqual([(key, len(race["boats"])) for key, race in others.items()], [(("10", 1), 6)])
        self.assertEqual(others, results((16, 23, 59), raced))
        self.assertIsNone(results((17, 6), called_off))  # Nobody raced.


class RacerPeriodTests(unittest.TestCase):
    """Grades and averages change on January 1 and July 1."""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute(fetch_kibetsu.SCHEMA)
        self.report = self.enterContext(patch.object(fetch_kibetsu, "print", create=True))

    def periods(self):
        return [p for (p,) in self.db.execute("SELECT DISTINCT period FROM fan ORDER BY period")]

    def update(self, day, load):
        with patch.object(fetch_kibetsu, "load", side_effect=load) as request:
            fetch_kibetsu.update(self.db, date.fromisoformat(day))
        return [call.args[0] for call in request.call_args_list]

    def store(self, *periods):
        self.db.executemany("INSERT INTO fan VALUES (?,1,'[]')", [(p,) for p in periods])

    def test_the_new_period_is_ready_for_the_first_card_of_the_year(self):
        self.update("2026-12-30", lambda period: (period, [[1]]))
        self.assertEqual(self.periods()[-1], "2604")
        self.assertEqual(self.update("2026-12-31", lambda period: (period, [[1]])), ["2610"])
        self.assertEqual(self.periods()[-1], "2610")
        self.assertEqual(self.update("2027-01-01", lambda period: (period, [[1]])), [])

    def test_a_missing_or_changed_file_keeps_the_previous_period(self):
        self.update("2026-12-30", lambda period: (period, [[1]]))
        for error in (ValueError("HTTP 404"), official.SourceUnavailable("HTTP 503"),
                      subprocess.CalledProcessError(1, "lha")):
            with self.subTest(error=error):
                self.assertEqual(self.update("2027-01-01", error), ["2610"])
                self.assertEqual(self.periods()[-1], "2604")
                self.assertIn("::warning::fan2610", self.report.call_args.args[0])

    def test_an_older_gap_is_still_an_error(self):
        self.store("2510", "2604")
        with self.assertRaises(ValueError):
            self.update("2026-12-24", ValueError("HTTP 404"))


class VenueTableTests(unittest.TestCase):
    def test_an_unreadable_venue_keeps_its_table_and_is_tried_again_the_next_day(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT)")
        report = self.enterContext(patch.object(fetch_stadiums, "print", create=True))

        def tables(version, closed=()):
            def load(jcd):
                if jcd in closed:
                    raise ValueError("could not convert string to float: '-'")
                return jcd, version
            return patch.object(fetch_stadiums, "load", side_effect=load)

        def stored():
            return dict(db.execute("SELECT jcd, payload FROM stadium")), \
                db.execute("SELECT value FROM state WHERE key='stadiums_as_of'").fetchone()

        with tables(1, closed={"04"}), self.assertRaises(ValueError):
            fetch_stadiums.update(db, date(2027, 2, 1))
        with tables(1):
            fetch_stadiums.update(db, date(2027, 2, 1))
        with tables(2) as request:
            fetch_stadiums.update(db, date(2027, 2, 7))
        request.assert_not_called()
        with tables(2, closed={"04"}):
            fetch_stadiums.update(db, date(2027, 2, 8))
        payloads, as_of = stored()
        self.assertEqual((payloads.pop("04"), set(payloads.values()), as_of), ("1", {"2"}, ("2027-02-01",)))
        self.assertIn("jcd=04", report.call_args.args[0])
        with tables(3):
            fetch_stadiums.update(db, date(2027, 2, 9))
        payloads, as_of = stored()
        self.assertEqual((set(payloads.values()), as_of), ({"3"}, ("2027-02-09",)))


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
