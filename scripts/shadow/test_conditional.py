import unittest
from datetime import UTC, datetime, timedelta

import numpy as np
from capture import conditional_records, stamp
from evaluate import conditional_prediction, summary, values
from trifecta.model import correct
from trifecta.verify import parameters, verify


def forecast(n):
    a = np.random.default_rng(n).exponential(size=n * (n - 1) * (n - 2))
    return (a / a.sum()).tolist()


class TestConditional(unittest.TestCase):
    def test_distribution_and_parity(self):
        batch = []
        for name, n in [("B4", 6)] + [("J4", v) for v in range(5, 19)]:
            p = forecast(n)
            for mode in ("pre", "live"):
                batch.append([name, n, mode, p])
                q = correct(p, n, mode, name, parameters()[name])
                np.testing.assert_allclose(
                    q.reshape(n, -1).sum(1),
                    np.array(p).reshape(n, -1).sum(1),
                    atol=1e-12,
                    rtol=0,
                )
                if mode == "live":
                    np.testing.assert_array_equal(p, q)
                else:
                    self.assertGreater(max(abs(p - q)), 1e-8)
        self.assertEqual(len(verify(batch)), len(batch))

    def test_seal_and_time_gate(self):
        t = datetime.now(UTC)
        r = {
            "ids": list(range(6)),
            "fetched": stamp(t - timedelta(minutes=5)),
            "deadline": stamp(t + timedelta(minutes=15)),
            "cutoff": stamp(t + timedelta(minutes=5)),
        }
        earlier = {**r, "cutoff": stamp(t - timedelta(minutes=2))}
        p = {"pre": forecast(6), "mode": "pre"}
        proof, expired, empty = conditional_records(
            "boatrace", [r, earlier, r], [p, p, None]
        )
        self.assertIsNone(expired)
        self.assertIsNone(empty)
        row = {"app": "boatrace", "race": r, "pair": p, "predicted": stamp(t)}
        self.assertIsNone(conditional_prediction(row))
        self.assertAlmostEqual(
            conditional_prediction(dict(row, conditional=proof)).sum(), 1
        )
        for change in [
            {"top15": []},
            {"p_sha": "changed"},
            {"params_sha": ""},
            {"at": r["deadline"]},
            {"at": r["fetched"]},
            {"max_abs": 1e-9},
        ]:
            with self.assertRaises(ValueError):
                conditional_prediction(dict(row, conditional={**proof, **change}))

    def test_bad_probabilities(self):
        for p in ([0] * 120, [float("nan")] * 120, [0.5] * 120, [0.01] * 100):
            with self.assertRaises(ValueError):
                correct(p, 6, "pre", "B4", parameters()["B4"])

    def test_multiple_comparisons(self):
        p = forecast(6)
        v = values(p, [0, 1, 2], 6)
        days = {i: np.stack([v, v]) for i in range(60)}
        ok, result = summary(days, conditional=True)
        self.assertFalse(ok)
        self.assertEqual(result["TOP15"]["lo975"], 0)
        self.assertNotIn("lo975", summary(days)[1]["TOP15"])
