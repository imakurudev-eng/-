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
