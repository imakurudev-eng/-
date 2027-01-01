"""The second forecast after the exhibition: with the venue's own times of the exhibition (one lap, turn, straight) on top.

site_forecast() is the reference of boatrace/site-exhibition.mjs. Run by hand to fit boatrace/data/site_exhibition.json:
  python scripts/fit_boat_site.py --db history.sqlite --work DIR --long FORECASTS.npz ... [--output FILE]
--work and --long are those of a run of fit_boat_refine.py with --check. Its check_params.json forecasts the races from that
day on, which it has not seen. Few races have these times, so there are nine weights: one for each time and place.
"""
import argparse
import json
from pathlib import Path
import sqlite3

import numpy as np
from scipy.optimize import minimize
from scipy.special import softmax

from boat_refine import chain, given, split

CUT = 2.5  # a misread time must not decide a race
PULL = 30.0  # towards a weight of zero


def centred(times):
    """Ahead of the mean of the race in seconds: (races, boats, [lap, turn, straight]), all known."""
    return times.mean(1, keepdims=True) - times


def site_forecast(par, tickets, times):
    """(n, 120) forecasts with the three times of the six boats by frame."""
    logs, lift = split(tickets), (centred(times) / par["sd"]).clip(-par["cut"], par["cut"]) @ np.transpose(par["weights"])

    def step(picks):
        k = picks.shape[1]
        base = logs[k][(slice(None), *picks.T)] if k else logs[0][:, None]
        return softmax(base + lift[:, None, :, k], axis=2)

    return chain(step)


def learn(tickets, times, order, sd):
    logs, x, at, weights = split(tickets), (centred(times) / sd).clip(-CUT, CUT), np.arange(len(order)), []
    for k in range(3):
        base = given(logs, list(order[:, :k].T))
        left = np.where(np.isfinite(base)[:, :, None], x, 0)

        def loss(w):
            p = softmax(base + left @ w, axis=1)
            rest = p.copy()
            rest[at, order[:, k]] -= 1
            return -np.log(p[at, order[:, k]]).sum() + PULL / 2 * w @ w, np.einsum("nb,nbk->k", rest, left) + PULL * w

        weights.append(minimize(loss, np.zeros(3), jac=True, method="L-BFGS-B").x)
    return np.round(weights, 4).tolist()


def fit(tickets, times, order):
    sd = [float(f"{v:.4g}") for v in centred(times).std((0, 1))]
    return {"sd": sd, "cut": CUT, "weights": learn(tickets, times, order, sd)}


def load(args):
    """Race, places, own times and the forecast after the exhibition of the races that have all of them."""
    import fit_boat_refine as F
    from boat_refine import ITEMS, exhibit, mix
    work = Path(args.work)
    data, par, published = np.load(work / "races.npz"), json.loads((work / "check_params.json").read_text()), json.loads(Path(args.model).read_text())
    if args.first <= published["data_used_until"]:
        raise SystemExit("The published model has seen these races")
    rows = np.flatnonzero(data["race"][:, 0] >= args.first)
    race, place, lanes, items = (data[k][rows] for k in ("race", "place", "lanes", "items"))
    n = len(F.boat_form.ITEMS)
    items[:, :, :n] = np.round(items[:, :, :n] * F.boat_form.UNIT) / F.boat_form.UNIT
    own = {mode: F.corrected(par[mode], mode, F.T.boat_scores(published, F.features(data, rows), mode), lanes, items[:, :, :len(ITEMS[mode])])
           for mode in F.MODES}
    long = F.long_numbers(args.long, race)
    found = {(day, venue, f"{number:02d}"): json.loads(text) for day, venue, number, text in sqlite3.connect(
        f"file:{args.db}?mode=ro", uri=True).execute("SELECT race_date,jcd,rno,payload FROM archive WHERE kind='O'")}
    times = np.array([[v or [None] * 3 for v in found.get(tuple(r)) or [None] * 6] for r in race.tolist()], float)
    use = np.isfinite(times).all((1, 2)) & np.isfinite(long[:, 0])
    after, card = own["live"][use], own["pre"][use]
    tickets = exhibit(par["long"]["exhibit"], mix(par["long"]["live"], after, long[use]), (after, card), lanes[use], items[use])
    return race[use], place[use], times[use], tickets


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--long", nargs="+", required=True)
    parser.add_argument("--model", default="boatrace/data/model_params.json")
    parser.add_argument("--first", default="2026-12-02", help="first day with the venues' own times")
    parser.add_argument("--output")
    args = parser.parse_args()
    import fit_boat_refine as F
    from official import write_json
    race, place, times, tickets = load(args)
    dates, order, new = race[:, 0], np.argsort(place, 1)[:, :3], np.zeros_like(tickets)
    for day in np.unique(dates):  # every day with the weights of the other days
        here = dates == day
        new[here] = site_forecast(fit(tickets[~here], times[~here], order[~here]), tickets[here], times[here])
    check = F.compare(new, tickets, place, dates)
    print(json.dumps(check, indent=1))
    result = {"version": 1, **fit(tickets, times, order), "check": {k: check[k] for k in ("races", "first", "last", "change_ci95")}}
    print(result)
    if args.output:
        write_json(args.output, result)


if __name__ == "__main__":
    main()
