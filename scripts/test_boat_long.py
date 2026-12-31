"""The long-run forecast of BOATRATE: sums over the history, no look ahead, and the published numbers."""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random
import sqlite3
import unittest

import numpy as np

import boat_long as L

DATA = Path(__file__).resolve().parents[1] / "boatrace/data"
DAY = date(2026, 9, 1)


def race(rng, racers, meet_day):
    """One race: program and result in the shape of the archive."""
    entries = [[i, reg, "選手", rng.choice(L.GRADES), 10 + reg % 40, 20 + reg % 40 / 2, 50 + reg % 30, 30.0,
                "".join(rng.choices("123456", k=2 * meet_day)), rng.choice([0, 4.2, 5.5, 7.1]), 30.0, 5.0, 30.0, 20 + reg % 40, 50 + reg % 9]
               for i, reg in enumerate(rng.sample(racers, 6), 1)]
    courses = rng.choice([[1, 2, 3, 4, 5, 6], [2, 1, 3, 4, 5, 6], [1, 2, 3, 5, 6, 4]])
    places = rng.sample(range(1, 7), 6)
    boats = [[e[0], e[1], place, course, round(6.6 + rng.random() / 2, 2), round(rng.random() / 4, 2)]
             for e, place, course in zip(entries, places, courses)]
    if rng.random() < .2:
        boats[places.index(6)][2] = rng.choice(["S1", "F"])
    return ({"boats": entries, "title": rng.choice(["一般競走", "G1周年記念"]), "header": rng.choice(["予選", "進入固定 特選", "優勝戦"]), "deadline": "15:20"},
            {"boats": boats, "method": rng.choice(["逃げ", "まくり", "差し"]), "conditions": ["晴", "北", rng.randint(0, 8), rng.randint(0, 9)]})


def history(changed=lambda day, result: result, days=40):
    """A database like the site's with two venues, and the card of the day after."""
    rng, db = random.Random(5), sqlite3.connect(":memory:")
    db.execute("CREATE TABLE archive (kind, race_date, jcd, rno, payload)")
    db.execute("CREATE TABLE fan (period, reg, payload)")
    venues, card = {"01": list(range(4000, 4018)), "12": list(range(4100, 4118))}, {}
    for n in range(days + 1):
        day = (DAY + timedelta(n)).isoformat()
        for venue, racers in venues.items():
            for number in (1, 2, 11):
                program, result = race(rng, racers, n % 5)
                if n == days:
                    card.setdefault(venue, []).append([number, program["deadline"], program["title"], program["boats"], program["header"]])
                    continue
                result = changed(day, result)
                db.execute("INSERT INTO archive VALUES ('B', ?, ?, ?, ?)", (day, venue, number, json.dumps(program)))
                if result:
                    db.execute("INSERT INTO archive VALUES ('K', ?, ?, ?, ?)", (day, venue, number, json.dumps(result)))
    for reg in (*venues["01"], *venues["12"][:9]):  # the others have no official record
        courses = [[20 + c, 3, 4, 5, .15 + c / 100, 3.5] for c in range(6)]
        db.execute("INSERT INTO fan VALUES ('2604', ?, ?)", (reg, json.dumps(
            [reg, "選手", "", "東京", "A1", rng.choice("FM"), 30, 52, 5.5, .16, 0, 0, courses, 0, 0])))
    return db, {"date": (DAY + timedelta(days)).isoformat(), "venues": card}


class HistoryTest(unittest.TestCase):
    def test_sums_equal_a_plain_loop_over_the_window(self):
        db, card = history()
        r = L.Races(L.site_races(db, card), window=20)
        rng = np.random.default_rng(1)
        use, value = rng.random((r.n, 6)) < .8, rng.normal(size=(r.n, 6))
        rows = np.arange(r.n - 30, r.n)
        found = r.before(r.sums(r.reg, use, .9, value), r.reg[rows], rows)
        for k, i in enumerate(rows):
            for b in range(6):
                seen = [value[j, c] for j in range(r.n) for c in range(6)
                        if use[j, c] and r.reg[j, c] == r.reg[i, b] and r.day[i] - 20 <= r.day[j] < r.day[i]]
                weights = .9 ** np.arange(len(seen))[::-1]
                np.testing.assert_allclose(found[k, b], [weights @ np.array(seen), weights.sum()], atol=1e-9)

    def test_every_input_comes_from_earlier_days(self):
        saved = L.read_model()
        entry = L.Forecast(saved).entry
        last = (DAY + timedelta(39)).isoformat()

        def upside_down(day, result):
            if day != last:
                return result
            places = [b[2] for b in result["boats"]][::-1]
            return {**result, "method": "まくり", "boats": [[*b[:2], p, *b[3:]] for b, p in zip(result["boats"], places)]}

        values = []
        for change in (lambda day, result: result, upside_down, lambda day, result: result if day < last else None):
            r = L.Races(L.site_races(history(change)[0]))
            rows = np.flatnonzero(r.day == r.day.max())
            values.append(L.inputs(r, rows, entry))
        for x, lanes, chance in values[1:]:
            np.testing.assert_array_equal(lanes, values[0][1])
            np.testing.assert_array_equal(chance, values[0][2])
            for name in values[0][0]:
                np.testing.assert_array_equal(x[name], values[0][0][name], name)
        self.assertEqual(set(saved["inputs"]), set(values[0][0]))


class PublishedTest(unittest.TestCase):
    def test_the_model_file_is_complete_and_named_by_its_content(self):
        saved = L.read_model()
        name = saved.pop("id")
        self.assertEqual(name, hashlib.sha256(json.dumps(saved, sort_keys=True).encode()).hexdigest()[:16])
        self.assertEqual((saved["version"], saved["window"]), (2, L.WINDOW))
        self.assertEqual(len(saved["spread"]), len(L.LINEAR) + 3)  # and the classes A1, A2 and B2
        self.assertEqual((len(saved["weights"]), len(saved["trees"])), (3, 3))
        self.assertTrue(saved.get("kim_trees"))
        self.assertEqual(len(saved["stage_weights"]), 2)
        self.assertTrue(all(len(stage) == len(saved["stage_weights"]) for stage in saved["trees"]))
        self.assertEqual(json.loads((DATA / "refine_params.json").read_bytes())["long"]["model"], name)

    def test_the_forecast_is_the_mean_of_the_trees_and_the_network(self):
        db, card = history()
        saved = L.read_model()
        model, races = L.Forecast(saved), L.Races(L.site_races(db, card))
        at = np.flatnonzero(races.day == races.day.max())
        values, lanes, chance = L.inputs(races, at, model.entry)
        field = L.Field(model.names, np.stack([values[name] for name in model.names], 2), lanes, chance)
        trees, network, share = model.tree_tickets(field), model.net.tickets(field), saved["net"]["share"]
        self.assertTrue(np.isfinite(network).all())
        np.testing.assert_allclose(np.exp(network).sum(1), 1, atol=1e-9)
        self.assertGreater(np.abs(np.exp(trees) - np.exp(network)).max(), .001)
        both = np.exp((1 - share) * trees + share * network)
        np.testing.assert_allclose(np.exp(model.tickets(field)), both / both.sum(1, keepdims=True), atol=1e-12)
        self.assertEqual((len(saved["net"]["mean"]), len(saved["net"]["sd"])), (len(model.names),) * 2)
        self.assertEqual(model.net.p["in.w"].shape[0], len(model.names) + len(saved["net"]["flags"]))
        alone = L.Forecast({key: value for key, value in saved.items() if key != "net"})
        np.testing.assert_allclose(alone.tickets(field), trees, atol=1e-12)

    def test_a_day_gets_120_probabilities_for_every_race(self):
        db, card = history()
        venues = L.day_forecast(db, card, L.read_model())
        self.assertEqual({v: list(races) for v, races in venues.items()}, {"01": ["1", "2", "11"], "12": ["1", "2", "11"]})
        for venue, races in card["venues"].items():
            for number, _, _, entries, _ in races:
                found = venues[venue][str(number)]
                self.assertEqual(found["ids"], [e[1] for e in entries])
                self.assertEqual(len(found["logs"]), 120)
                self.assertEqual([len(row) for row in found["exh"]], [6] * 4)
                self.assertEqual(sorted(found["exh"][3]), list(range(6)))
                self.assertTrue(all(type(v) is int for row in found["exh"] for v in row))
                self.assertAlmostEqual(np.exp(-np.array(found["logs"]) / L.UNIT).sum(), 1, delta=.01)

    def test_the_published_day_has_the_shape_that_the_page_reads(self):
        file = json.loads((DATA / "long_forecast.json").read_bytes())
        self.assertEqual(set(file), {"version", "model", "date", "as_of", "venues"})
        self.assertLess(file["as_of"], file["date"])
        for races in file["venues"].values():
            for found in races.values():
                self.assertEqual((len(found["ids"]), len(found["logs"])), (6, 120))
                self.assertEqual([len(row) for row in found.get("exh", [[0] * 6] * 4)], [6] * 4)
                self.assertAlmostEqual(np.exp(-np.array(found["logs"]) / L.UNIT).sum(), 1, delta=.01)


if __name__ == "__main__":
    unittest.main()
