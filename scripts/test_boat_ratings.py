from datetime import date, timedelta
import unittest
from ratings_state import (
    DisentangledRatingTracker,
    EMPTY_MOTOR,
    EMPTY_RACER,
    race_features,
)


class RatingsTest(unittest.TestCase):
    def test_day_boundary_and_motor_reset(self):
        tracker = DisentangledRatingTracker()
        day = date(2026, 12, 20)
        entries = [
            [i, i + 4000, str(i), "A1", i + 20, None, None, None, "234"]
            for i in range(1, 7)
        ]

        def features(when):
            return race_features(
                entries,
                "進入固定 優勝戦",
                lambda r: "F",
                tracker.racer,
                lambda m: tracker.motor("01", m, when),
            )

        a = features(day)
        self.assertEqual(a[0][:8], [*EMPTY_RACER, *EMPTY_MOTOR])
        self.assertEqual(a[0][9:14], [1, 1, 0, 0, 1])
        results = {
            b[1]: [b[0], b[1], 7 - i, i, 6.6 + i / 10] for i, b in enumerate(entries, 1)
        }
        tracker.update("01", day, entries, results)
        b = features(day + timedelta(days=1))
        self.assertGreater(b[-1][0], 0)
        self.assertAlmostEqual(sum(r[8] for r in b), 0.0)
        self.assertEqual(tracker.motor("01", 21, day + timedelta(days=86)), EMPTY_MOTOR)
        self.assertEqual(tracker.motor("02", 21, day + timedelta(days=1)), EMPTY_MOTOR)

    def test_five_day_gap_between_venue_cycles(self):
        tracker = DisentangledRatingTracker(exchanges={})
        first = date(2026, 6, 1)
        old = [[i, 4000 + i, str(i), "A1", 20 + i, 35., None, None, "234"] for i in range(1, 7)]
        results = {e[1]: [e[0], e[1], 7 - e[0], e[0], 6.5 + e[0] / 10] for e in old}
        for venue in ("01", "02"):
            tracker.begin_venue_day(venue, first, old)
            tracker.update(venue, first, old, results)
        self.assertNotEqual(tracker.motor("01", 21, first), EMPTY_MOTOR)
        new = [[*e[:5], 0. if i < 4 else e[5], *e[6:]] for i, e in enumerate(old)]
        replacement = first + timedelta(days=5)
        tracker.begin_venue_day("01", replacement, new)
        self.assertEqual(tracker.venue_resets, [("01", replacement.isoformat())])
        for number in range(21, 27):
            self.assertNotIn(("01", number), tracker.motors)
            self.assertEqual(tracker.motor("01", number, replacement), EMPTY_MOTOR)
        self.assertNotEqual(tracker.motor("02", 21, replacement), EMPTY_MOTOR)
        tracker.update("01", replacement, new, results)
        self.assertEqual(tracker.motors[("01", 21)].first, replacement)
        self.assertEqual(tracker.motors[("01", 21)].count, 1)

    def test_individual_motor_and_calendar_overrides(self):
        first = date(2026, 6, 1)
        override = first + timedelta(days=16)
        tracker = DisentangledRatingTracker(exchanges={"01": (override,)})
        entries = [[i, 4000 + i, str(i), "A1", 20 + i, 35., None, None, "234"] for i in range(1, 7)]
        results = {e[1]: [e[0], e[1], 7 - e[0], e[0], 6.5 + e[0] / 10] for e in entries}
        tracker.begin_venue_day("01", first, entries)
        for _ in range(10):
            tracker.update("01", first, entries, results)
        entries[0][5] = 0.
        tracker.begin_venue_day("01", first + timedelta(days=14), entries)
        self.assertEqual(tracker.motor("01", 21, override), EMPTY_MOTOR)
        self.assertNotEqual(tracker.motor("01", 22, override - timedelta(days=1)), EMPTY_MOTOR)
        tracker.begin_venue_day("01", override, entries)
        self.assertEqual(tracker.motors, {})
