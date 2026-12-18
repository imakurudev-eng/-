import math
import unittest

from export_board import ORDERS, summarize


class TestProgram(unittest.TestCase):
    def test_aggregate_all_finishes_before_truncating(self):
        probabilities = [x / 7260 for x in range(1, 121)]
        wins, top = summarize(probabilities)
        self.assertEqual(len(top), 15)
        self.assertAlmostEqual(sum(wins), 1)
        for i, win in enumerate(wins):
            self.assertAlmostEqual(win, sum(probabilities[20*i:20*(i+1)]))
        self.assertEqual(top[0], ["6-5-4", probabilities[-1]])
        self.assertEqual(top[-1], ["-".join(map(str, ORDERS[-15])), probabilities[-15]])

    def test_reject_bad_distributions(self):
        for p in ([.01] * 100, [0.] * 120, [math.nan] * 120, [-1., 2.] + [0.] * 118):
            with self.assertRaises(ValueError):
                summarize(p)
