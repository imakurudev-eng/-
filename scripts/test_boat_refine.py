"""The correction of the BOATRATE forecast: daily form, published numbers, and agreement with the browser."""
from datetime import date, timedelta
import json
from pathlib import Path
import random
import subprocess
import tempfile
import unittest

import numpy as np

import boat_form
import boat_refine
import fit_boat_site
import rank_model as rank
from train_models import DEFAULT_RECENT, DEFAULT_TACTICAL, GBDT_FEATURE_SCALE, race_prediction

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "boatrace/data"
DAY = date(2026, 3, 1)


def node(code, payload):
    with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
        json.dump(payload, file)
        file.flush()
        script = f'import fs from "node:fs"; const input = JSON.parse(fs.readFileSync({json.dumps(file.name)}, "utf8")); {code}'
        out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, check=True, capture_output=True, text=True)
    return json.loads(out.stdout)


def meeting(rng, venue, racers, *, fresh=False):
    """Three races of a venue day: programs and results in the shape of the archive."""
    rows = []
    for number in range(1, 4):
        entries, boats = [], []
        for frame, reg in enumerate(rng.sample(racers, 6), 1):
            motor = 10 + reg % 40
            entries.append([frame, reg, "選手", rng.choice(["A1", "A2", "B1", "B2"]), motor, 0 if fresh else 20 + motor / 3,
                            50 + reg % 30, 30.0, "", rng.choice([0, 4.2, 5.5, 7.1]), 30.0, 5.0, 30.0])
            boats.append([frame, reg, frame, frame, round(6.6 + rng.random() / 2, 2), .15])
        places = rng.sample(range(1, 7), 6)
        for boat, place in zip(boats, places):
            boat[2] = place
        if number == 2:  # one boat disqualified after the start, one without an exhibition time
            boats[places.index(6)][2] = "S1"
            boats[0][4] = None
        rows.append((venue, number, {"boats": entries}, {"boats": boats}))
    return rows


class FormTest(unittest.TestCase):
    def season(self):
        """Twelve days at two venues. Venue 02 rests for four days and then starts with new motors."""
        rng = random.Random(7)
        days = []
        for n in range(12):
            races = meeting(rng, "01", list(range(4000, 4018)))
            if n < 5 or n > 8:
                races += meeting(rng, "02", list(range(4100, 4118)), fresh=n > 8)
            days.append((DAY + timedelta(n), races))
        return days

    def test_the_browser_reads_the_same_values_as_the_training(self):
        form, cases, expected = boat_form.Form(), [], []
        for day, races in self.season():
            before = form.export(day - timedelta(1))
            n = boat_form.epoch(day)
            for venue in ("01", "02"):
                card = [e for v, _, program, _ in races if v == venue for e in program["boats"]]
                if not card:
                    continue
                form.begin(venue, n, card)
                card += [[1, 9999, "新人", "B2", 99, 0, 99, 0, "", 0, 0, 0, 0]]
                cases.append([before, before["as_of"], venue, day.isoformat(), [[e[1], e[4], e[6]] for e in card], card[:-1]])
                expected.append([form.values(venue, n, e) for e in card])
            form.end(n, races)
        actual = node('import { formRows } from "./boatrace/refine.mjs"; '
                      'process.stdout.write(JSON.stringify(input.map(x => formRows(...x))));', cases)
        seen = np.zeros(len(boat_form.ITEMS))
        for a, b in zip(actual, expected, strict=True):
            self.assertLessEqual(np.abs(np.array(a) - np.array(b)).max(), .5 / boat_form.UNIT + 1e-12)
            self.assertFalse(np.any(b[-1]))  # a racer, motor and hull never seen before
            seen += np.abs(b).sum(0)
        self.assertTrue((seen > 0).all())

    def test_new_motors_start_from_zero_and_racers_keep_their_form(self):
        form = boat_form.Form()
        for day, races in self.season():
            n = boat_form.epoch(day)
            for venue in ("01", "02"):
                card = [e for v, _, program, _ in races if v == venue for e in program["boats"]]
                known = {k for k in form.motors if k[0] == venue}
                if card:
                    form.begin(venue, n, card)
                self.assertEqual({k for k in form.motors if k[0] == venue}, set() if venue == "02" and day == DAY + timedelta(9) else known)
            form.end(n, races)
        self.assertEqual(len(form.racers), 36)

    def test_the_state_must_end_with_the_published_results_before_the_race_day(self):
        state = json.loads((DATA / "form_state.json").read_bytes())
        last = date.fromisoformat(state["as_of"])
        before, own, after = ((last + timedelta(n)).isoformat() for n in (-1, 0, 1))
        boats = [[4000 + i, 10 + i, 10 + i] for i in range(6)]
        cases = [[state, own, "01", after, boats], [state, own, "01", own, boats], [state, own, "01", before, boats],
                 [state, before, "01", after, boats], [{**state, "version": 2}, own, "01", after, boats],
                 [None, own, "01", after, boats], [{}, own, "01", after, boats]]
        rows = node('import { formRows } from "./boatrace/refine.mjs"; '
                    'process.stdout.write(JSON.stringify(input.map(x => formRows(...x))));', cases)
        self.assertEqual(np.shape(rows[0]), (6, len(boat_form.ITEMS)))
        self.assertEqual(rows[1:], [None] * 6)


class RefineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = json.loads((DATA / "model_params.json").read_bytes())
        # Models trained before the scale was introduced branch on the last bit when a win rate equals the mean of its race.
        for mode in ("pre", "live"):
            cls.model[f"{mode}_gbdt"].setdefault("feature_scale", GBDT_FEATURE_SCALE)
        cls.params = json.loads((DATA / "refine_params.json").read_bytes())

    def whole_numbers(self, stages, columns, more):
        """The trees of every place have only the inputs there are, and whole numbers: both languages take the same branch."""
        for stage, trees in enumerate(stages):
            self.assertTrue(trees)
            nodes = list(trees)
            for node in nodes:
                if isinstance(node, list):
                    self.assertLess(node[0], columns + more * stage)
                    self.assertIsInstance(node[1], int)
                    nodes += node[2:]
                    self.assertEqual(len(node), 4)
                else:
                    self.assertIsInstance(node, int)

    def test_published_numbers_fit_the_code(self):
        self.assertEqual(self.params["items"], list(boat_refine.ITEMS["live"]))
        self.assertEqual(self.params["version"], 2)
        long, extra = self.params["long"], self.params["long"]["exhibit"]
        self.assertEqual({key: len(long[key]) for key in long.keys() - {"model", "exhibit"}}, {"pre": 6, "live": 6})
        self.assertEqual({key: len(value) for key, value in extra.items()}, {"usual": 6, "trees": 3})
        self.whole_numbers(extra["trees"], 19, 6)
        for mode, items in boat_refine.ITEMS.items():
            par, columns = self.params[mode], len(items) + 8
            self.assertEqual([len(par[k]) for k in ("sd", "second", "third")], [len(items)] * 3)
            self.assertEqual(np.shape(par["win"]), (6, len(items) + 2))
            self.assertEqual([len(w) for w in par["heads"]], [len(w) for w in self.model["rank_heads"][mode]])
            self.whole_numbers(par["trees"], columns, 5)
        for mode in ("pre", "live"):  # what the site says about it
            check = self.params["check"][mode]
            self.assertLess(check["change_ci95"]["log_loss"][1], 0)
            self.assertGreater(check["after"]["top15"], check["before"]["top15"])

    def test_forecasts_are_complete_and_agree_with_the_browser(self):
        """Random cards with unknown values, changed courses and 0 to 6 exhibition times."""
        rng = np.random.default_rng(3)
        maybe = lambda value, chance=.15: None if rng.random() < chance else round(float(value), 2)
        races = []
        for case in range(28):
            times, courses = case % 7, rng.permutation(6) + 1
            slots, contexts = [], []
            for i in range(6):
                ext = [0, 0, maybe(rng.uniform(.1, .2)), maybe(rng.uniform(20, 70)), maybe(40), maybe(rng.uniform(20, 60)), maybe(30),
                       maybe(rng.uniform(46, 60)), maybe(rng.integers(18, 60)), float(rng.choice([-1, -.33, .33, 1]))]
                seen = [int(courses[i]) if case % 2 else None, maybe(rng.uniform(-.1, .3)), maybe(rng.choice([-.5, 0, 1])), 0, 0, 0]
                slots.append([i + 1, i + 1, maybe(rng.uniform(20, 50)), round(rng.uniform(6.6, 7.1), 2) if i < times else None,
                              maybe(rng.uniform(20, 50)), maybe(rng.uniform(3, 8)), 40.0, maybe(rng.uniform(3, 8)), 40.0,
                              "".join(rng.choice(list("123456F "), 6)), ext if case % 5 else None, seen if times else None])
                contexts.append([[[[0, 0, 0, 0, .17]] * 3, round(rng.uniform(3, 8), 2), 0], [100, 20, 35, 50], [30, 5, 10, 15], [0, 0, 0], 0, False,
                                 "general", 3, 3, [*DEFAULT_RECENT[:3], round(rng.uniform(.1, .2), 3), *DEFAULT_RECENT[4:]], DEFAULT_TACTICAL, [0] * 4,
                                 [0, None, None, None, None, 0, 0, 0, 1, -1, 0]])
            form = rng.normal(0, .3, (6, len(boat_form.ITEMS))).round(4).tolist()
            long = rng.integers(250, 1400, 120).tolist() if case % 3 else None
            races.append([slots, contexts, form, long])
        expected = boat_refine.forecast(self.model, self.params, races)
        self.assertEqual(expected.shape, (len(races), 120))
        self.assertGreater(expected.min(), 0)
        self.assertLess(np.abs(expected.sum(1) - 1).max(), 1e-12)
        without = boat_refine.forecast(self.model, self.params, [race[:3] for race in races])
        for (slots, contexts, _, long), wanted, alone in zip(races, expected, without):
            self.assertGreater(np.abs(wanted - race_prediction(self.model, slots, contexts)).max(), 1e-4)
            self.assertEqual(np.array_equal(wanted, alone), long is None)
        actual = node('import { refinedRace } from "./boatrace/refine.mjs"; '
                      'process.stdout.write(JSON.stringify(input.races.map(race => { '
                      'const r = refinedRace(input.model, input.params, ...race); '
                      'return [r.trifecta.toSorted(([a], [b]) => a.localeCompare(b)).map(([, p]) => p), r.probabilities]; })));',
                      {"races": races, "model": self.model, "params": self.params})
        for (tickets, marginals), wanted in zip(actual, expected, strict=True):
            self.assertLess(np.abs(np.array(tickets) - wanted).max(), 1e-9)
            self.assertLess(np.abs(np.array(marginals) - rank.marginal(wanted[None])[0]).max(), 1e-9)

    def test_too_few_exhibition_times_change_nothing(self):
        """Below four times no speed is known. One more second for everybody changes nothing either."""
        rng, usual, at = np.random.default_rng(5), self.params["long"]["exhibit"]["usual"], boat_refine.AT["exhibition"]
        items, times = rng.normal(0, .3, (40, 6, len(boat_refine.AT))), rng.uniform(6.6, 7.1, (40, 6)).round(2)
        for known in range(7):
            items[:, :, at] = np.where(np.argsort(rng.random((40, 6)), 1) < known, times, np.nan)
            seen = np.array(boat_refine.exhibition(usual, items))
            self.assertTrue(np.isfinite(seen).all())
            self.assertEqual(np.any(seen), known >= 4)
            self.assertFalse(np.any(seen[:2, np.isnan(items[:, :, at])]))
            items[:, :, at] += 1
            np.testing.assert_allclose(boat_refine.exhibition(usual, items), seen, atol=1e-9)

    def test_the_long_run_forecast_must_be_made_for_this_very_race(self):
        ids = [4001, 4002, 4003, 4004, 4005, 4006]
        file = {"version": 1, "model": "m", "date": "2026-12-30", "as_of": "2026-12-29", "venues": {"02": {"7": {"ids": ids, "logs": [1, 2]}}}}
        params, race = {"long": {"model": "m"}}, ["2026-12-29", "02", "2026-12-30", 7, ids]
        cases = [[file, params, *race], [None, params, *race], [{}, params, *race]]
        cases += [[{**file, key: value}, params, *race] for key, value in
                  (("version", 2), ("model", "n"), ("date", "2026-12-31"), ("as_of", "2026-12-28"), ("venues", {}))]
        for at, value in ((0, "2026-12-28"), (1, "03"), (2, "2026-12-31"), (3, 8), (3, None), (4, ids[::-1])):
            cases.append([file, params, *race[:at], value, *race[at + 1:]])
        self.assertEqual(node('import { longLogs } from "./boatrace/refine.mjs"; '
                              'process.stdout.write(JSON.stringify(input.map(x => longLogs(...x))));', cases),
                         [[1, 2]] + [None] * (len(cases) - 1))

    def test_the_second_forecast_takes_the_venue_times(self):
        """Same numbers in the browser. A faster boat gains. Races without a difference, or one more second for all, change nothing."""
        rng, par = np.random.default_rng(9), json.loads((DATA / "site_exhibition.json").read_bytes())
        tickets, times = rng.dirichlet(np.full(120, .3), 40), np.array([37.2, 5.6, 7.2]) + rng.normal(0, 1, (40, 6, 3)) * par["sd"]
        times[:4] += rng.normal(0, 9, (4, 6, 3))  # misread times reach the limit
        times[8] = times[8, :1]
        wanted = fit_boat_site.site_forecast(par, tickets, times)
        self.assertLess(np.abs(wanted.sum(1) - 1).max(), 1e-12)
        self.assertGreater(np.abs(wanted - tickets).max(1)[9:].min(), 1e-4)
        np.testing.assert_allclose(wanted[8], tickets[8], atol=1e-12)
        np.testing.assert_allclose(fit_boat_site.site_forecast(par, tickets, times + 1), wanted, atol=1e-9)
        faster = times.copy()
        faster[:, 2] -= par["sd"]
        gain = rank.marginal(fit_boat_site.site_forecast(par, tickets, faster))[:, 2] - rank.marginal(wanted)[:, 2]
        self.assertGreater(gain[9:].min(), 0)
        actual = node('import { summarizeRace } from "./boatrace/race-model.mjs"; import { siteRace } from "./boatrace/site-exhibition.mjs"; '
                      'process.stdout.write(JSON.stringify(input.races.map(([p, t]) => siteRace(input.par, summarizeRace(p), t).trifecta'
                      '.toSorted(([a], [b]) => a.localeCompare(b)).map(([, p]) => p))));',
                      {"par": par, "races": [[p.tolist(), t.tolist()] for p, t in zip(tickets, times)]})
        self.assertLess(np.abs(np.array(actual) - wanted).max(), 1e-9)

    def test_only_matching_numbers_are_used(self):
        params = {k: self.params[k] for k in ("version", "base_version", "items")}
        cases = [[params, {"version": 6}], [params, {"version": 7}], [params, None], [None, {"version": 6}], [None, None],
                 [{**params, "version": 1}, {"version": 6}], [{**params, "items": params["items"][1:]}, {"version": 6}]]
        self.assertEqual(node('import { usableRefinement } from "./boatrace/refine.mjs"; '
                              'process.stdout.write(JSON.stringify(input.map(x => Boolean(usableRefinement(...x)))));', cases),
                         [True] + [False] * 6)

    def test_rough_water_schema_gating_physics_and_browser_parity(self):
        rough = json.loads((DATA / "rough_water.json").read_bytes())
        self.assertTrue(boat_refine.usable_rough_water(rough, self.params, self.model))
        self.assertEqual(rough["check"]["months_improved"], [10, 10])
        self.assertLess(rough["check"]["all_ci95"][1], 0)
        self.assertLess(rough["check"]["rough_ci95"][1], 0)

        # Gating rejects mismatched version, model, long_model, curve, features
        gate_cases = [
            [rough, self.params, self.model],
            [{**rough, "version": 2}, self.params, self.model],
            [{**rough, "base_version": 7}, self.params, self.model],
            [{**rough, "long_model": "other"}, self.params, self.model],
            [{**rough, "curve": "linear"}, self.params, self.model],
            [{**rough, "features": rough["features"][1:]}, self.params, self.model],
            [None, self.params, self.model],
        ]
        self.assertEqual(node('import { usableRoughWater } from "./boatrace/refine.mjs"; '
                              'process.stdout.write(JSON.stringify(input.map(x => usableRoughWater(...x))));', gate_cases),
                         [True] + [False] * 6)

        # Parity across calm, windy, headwind, tailwind, high-wave, extreme gusts, missing weather, partial exh, and no-long
        rng = np.random.default_rng(17)
        weathers = [
            (None, None, None), (2.0, 4, 1.0), (3.0, 13, 3.0),  # calm / missing -> exact identity
            (4.0, 17, 2.0), (6.0, 5, 4.0), (7.0, 13, 6.0), (9.0, 4, 8.0), (15.0, 12, 20.0), (2.0, 17, 7.0),
        ]
        races = []
        for idx in range(36):
            times = (0, 2, 4, 6)[idx % 4]
            wind, wdir, wave = weathers[idx % len(weathers)]
            courses = rng.permutation(6) + 1
            meta = [0, wind, wdir, wave, 18.0, 0, 0, 0, 1, 0, 0]
            slots, contexts = [], []
            for i in range(6):
                ext = [0, 0, 0.15, 45.0, 40.0, 45.0, 35.0, 52.0, 35, 0.33]
                seen = [int(courses[i]) if idx % 3 == 0 else None, 0.12, 0.0, 0, 0, 0]
                slots.append([i + 1, i + 1, 38.0, round(6.70 + 0.04 * i, 2) if i < times else None,
                              35.0, 5.8, 40.0, 5.5, 38.0, "123", ext, seen if times else None])
                contexts.append([[[[0, 0, 0, 0, .17]] * 3, 5.8, 0], [100, 20, 35, 50], [30, 5, 10, 15], [0, 0, 0], 0, False,
                                 "general", 3, 3, [*DEFAULT_RECENT[:3], 0.16, *DEFAULT_RECENT[4:]], DEFAULT_TACTICAL, [0] * 4, meta])
            form = rng.normal(0, .2, (6, len(boat_form.ITEMS))).round(4).tolist()
            long = rng.integers(250, 1200, 120).tolist() if idx % 5 != 0 else None
            races.append([slots, contexts, form, long])

        with_rough = boat_refine.forecast(self.model, self.params, races, rough=rough)
        without_rough = boat_refine.forecast(self.model, self.params, races, rough=None)
        self.assertLess(np.abs(with_rough.sum(1) - 1).max(), 1e-12)
        for idx, (slots, contexts, _, long) in enumerate(races):
            wind, _, wave = contexts[0][12][1:4]
            active = long is not None and sum(s[3] is not None for s in slots) >= 3 and ((wind or 0) > 3 or (wave or 0) > 3)
            if not active:
                np.testing.assert_array_equal(with_rough[idx], without_rough[idx])
            else:
                self.assertGreater(np.abs(with_rough[idx] - without_rough[idx]).max(), 1e-5)

        actual = node('import { refinedRace, roughWaterActive } from "./boatrace/refine.mjs"; '
                      'process.stdout.write(JSON.stringify(input.races.map(race => { '
                      'const r = refinedRace(input.model, input.params, ...race, input.rough); '
                      'const on = roughWaterActive(input.rough, input.params, input.model, race[3], race[0], race[1]); '
                      'return [r.trifecta.toSorted(([a], [b]) => a.localeCompare(b)).map(([, p]) => p), r.probabilities, on]; })));',
                      {"races": races, "model": self.model, "params": self.params, "rough": rough})
        for idx, ((tickets, marginals, js_on), wanted) in enumerate(zip(actual, with_rough, strict=True)):
            self.assertLess(np.abs(np.array(tickets) - wanted).max(), 1e-9)
            self.assertLess(np.abs(np.array(marginals) - rank.marginal(wanted[None])[0]).max(), 1e-9)
            wind, _, wave = races[idx][1][0][12][1:4]
            py_on = races[idx][3] is not None and sum(s[3] is not None for s in races[idx][0]) >= 3 and ((wind or 0) > 3 or (wave or 0) > 3)
            self.assertEqual(js_on, py_on)

        # Physics monotonicity: tailwind boosts 2C win prob vs headwind; strong wind reduces 1C win prob
        base_tickets = np.full((3, 120), 1.0 / 120.0)
        lanes = np.tile(np.arange(6), (3, 1))
        metas = np.array([[2.0, 17.0, 1.0], [7.0, 5.0, 5.0], [7.0, 13.0, 5.0]])  # calm, tailwind 7m, headwind 7m
        adj = rank.marginal(boat_refine.rough_water(rough, base_tickets, lanes, metas))
        self.assertLess(adj[1, 0, 0], adj[0, 0, 0])  # strong wind lowers 1C win prob
        self.assertGreater(adj[1, 1, 0], adj[2, 1, 0])  # tailwind raises 2C win prob vs headwind


if __name__ == "__main__":
    unittest.main()
