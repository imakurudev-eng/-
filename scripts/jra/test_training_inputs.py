import sqlite3
import unittest

from training_inputs import history_digest


class TrainingInputsTest(unittest.TestCase):
    def test_changed_values_and_observation_dates(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE races (race_id, race_date);
            CREATE TABLE entries (race_id, umaban, finish, horse_id);
            CREATE TABLE horses (horse_id, sire_name, damsire_name);
            CREATE TABLE trainers (trainer_id, stable);
            CREATE TABLE pre_race_snapshot_observations
               (source, race_date, venue, rno, payload_sha, fetched_at, deadline_at);
            CREATE TABLE pre_race_snapshots (source, race_date, venue, rno, payload_sha);
            INSERT INTO races VALUES ('1','2026-12-19');
            INSERT INTO entries VALUES ('1',1,3,'1');
            INSERT INTO horses VALUES ('1','a','b');
            INSERT INTO trainers VALUES ('1','栗東');
        """)
        before = history_digest(db)
        db.execute("VACUUM")
        self.assertEqual(before, history_digest(db))
        for statement in (
            "UPDATE entries SET finish=2",
            "UPDATE horses SET sire_name='corrected'",
            "UPDATE trainers SET stable='美浦'",
        ):
            db.execute(statement)
            after = history_digest(db)
            self.assertNotEqual(before, after)
            before = after
        db.execute("INSERT INTO horses VALUES ('2','a','b')")
        self.assertEqual(before, history_digest(db), "a horse of a future card is not a training input")
        for day in ("2026-12-20", "2026-12-18"):
            db.execute(
                "INSERT INTO pre_race_snapshots VALUES ('jra_denma',?,'01',1,'hash')",
                (day,),
            )
            db.execute(
                "INSERT INTO pre_race_snapshot_observations VALUES ('jra_denma',?,'01',1,'hash','t1','t2')",
                (day,),
            )
            self.assertEqual(before == history_digest(db), day == "2026-12-20")
