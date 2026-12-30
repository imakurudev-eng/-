"""Fit the correction of the BOATRATE v6 forecast (boat_refine.py) and write boatrace/data/refine_params.json.

Run by hand when the forecast model or the items change; it is not part of the nightly job.
  python scripts/fit_boat_refine.py --db history.sqlite --work DIR --long FORECASTS.npz ... [--check DATE] [--output FILE]
1. race features of v6, the items and the form before every race
2. forecasts of v6 models that never saw the race they forecast (BLOCKS)
3. the correction, fitted on the races before --check and measured once on the races from that day on,
   against the published model; the published numbers are then fitted on all races
4. the weights of the mix with the long-run forecast (--long, from fit_boat_long.py predict), learned on the races from
   WEIGH on, where neither the long-run model nor the correction used for it has seen a race
"""
import argparse
from collections import defaultdict
from datetime import date, timedelta
from functools import cache
import json
from multiprocessing import Pool
from pathlib import Path
import sqlite3
import warnings

import numpy as np
from scipy.optimize import minimize, minimize_scalar
from scipy.special import logsumexp, softmax

import boat_form
from boat_long import EXHIBITION, read_model
from boat_refine import (ITEMS, LEAF, LONG_UNIT, card_items, centre, chain, exhibit, exhibition, exhibition_inputs, given, linear, mix, refine,
                         split, tree_inputs)
from official import write_json
import rank_model as rank
import train_models as T

# (races used for training, races forecast by that model). The first model looks back in time.
BLOCKS = ((("2025-10-01", "2026-08-01"), ("2025-02-15", "2025-10-01")),
          (("2024-12-26", "2025-10-01"), ("2025-10-01", "2026-02-01")),
          (("2024-12-26", "2026-02-01"), ("2026-02-01", "2026-06-01")),
          (("2024-12-26", "2026-06-01"), ("2026-06-01", "2026-09-24")),
          (("2024-12-26", "2026-11-07"), ("2026-09-24", "9999-12-31")))
FIRST = "2025-04-01"  # the form needs a few months to settle
WEIGH = "2025-12-01"
TREES = {"max_depth": 4, "num_leaves": 12, "learning_rate": .05, "min_child_samples": 1000, "reg_lambda": 200.0,
         "colsample_bytree": .5, "subsample": .7, "subsample_freq": 1, "seed": 1, "verbose": -1}
# The trees of boat_refine.exhibit(). They learn the probabilities of large models, not single results, so few races suffice.
EXHIBIT = {"max_depth": 4, "num_leaves": 10, "learning_rate": .15, "min_child_samples": 1500, "reg_lambda": 50.0,
           "colsample_bytree": .7, "subsample": .8, "subsample_freq": 1, "seed": 1, "verbose": -1}
EXHIBIT_ROUNDS = 20
MODES = ("pre", "live")


def collect(task):
    """Features and items of the races of every `parts`-th day, each from what was known before the race."""
    path, part, parts = task
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    fan, tides, history = T.FanHistory(db), T.load_tides(db), T.History()
    counters, rows, seen = defaultdict(int), defaultdict(list), [0]

    def visit(form, day, races):
        iso, own = day.isoformat(), seen[0] % parts == part
        seen[0] += 1
        previews = {(v, n): json.loads(p) for v, n, p in db.execute(
            "SELECT jcd,rno,payload FROM archive WHERE kind='P' AND race_date=?", (iso,))} if own else {}
        for venue, number, program, result in races:
            joined = T.joined_race(program, result, counters) if own else None
            if not joined or sum(b[4] is not None for b in joined[1].values()) < 2:
                continue
            entries, finish = joined
            preview = previews.get((venue, number))
            grade = T.meet_grade(program["title"], [fan.racer(e[1], e[0], iso)[2] for e in entries],
                                 grade_number=preview.get("g") if preview else None)
            ext, seen_before, meta = T.unpack_enrichment(
                entries, preview, rno=number, t_arr=tides.get((iso, venue)), grade=grade,
                age_lookup=lambda reg: fan.age_at(reg, iso))
            slots = [[e[0], e[0], e[5], finish[e[1]][4], e[7], e[9], e[10], e[11], e[12], e[8], ext[i], seen_before[i]]
                     for i, e in enumerate(entries)]
            contexts = [history.context(fan, day, venue, e[1], grade, e[0], e[0], meta) for e in entries]
            features = np.asarray(T.race_features(slots, contexts), dtype=np.float32)
            rows["x"].append(features[:, 0])
            rows["xt"].append(features[:, 1:][:, :, list(T.TARGET_VARYING_COLS)])
            rows["items"].append(np.concatenate(
                [[form.values(venue, boat_form.epoch(day), e) for e in entries], card_items(slots, contexts)], 1))
            rows["lanes"].append(T.effective_live_courses(slots))
            rows["place"].append([finish[e[1]][2] if isinstance(finish[e[1]][2], int) else 7 for e in entries])
            rows["race"].append((iso, venue, f"{number:02d}"))
        for venue, _, _, result in races:
            history.add(fan, day, venue, result)

    boat_form.replay(db, visit)
    return {k: np.array(v) for k, v in rows.items()}


def merged(parts):
    data = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
    order = np.lexsort(data["race"].T[::-1])
    return {k: v[order] for k, v in data.items()}


def features(data, rows):
    return T.CompactFeatureTensor(data["x"][rows], data["xt"][rows])


def base_model(data, span):
    """A v6 model of the races in span, fitted like train_models.train() without its comparisons."""
    place, dates = data["place"], data["race"][:, 0]
    end = date.fromisoformat(span[1])
    stop, calibrate = (end - timedelta(days=45)).isoformat(), (end - timedelta(days=30)).isoformat()
    train, early, tune = (np.flatnonzero((dates >= a) & (dates < b)) for a, b in
                          ((span[0], stop), (stop, calibrate), (calibrate, span[1])))
    model = {"version": 6, "prior": T.PRIOR, "pre_cols": T.PRE_COLS, "live_cols": T.LIVE_COLS}
    winner, at = np.argmin(place[tune], 1), np.arange(len(tune))
    for mode, weights in (("pre", "pre_race_weights"), ("live", "live_weights")):
        cols = model[f"{mode}_cols"]
        fitted, stopping, tuning = (features(data, rows) for rows in (train, early, tune))
        model[weights] = np.array([[T.fit(fitted.course_target_cols(c, t, cols), place[train][:, c] <= t + 1, c, t)
                                    for t in range(3)] for c in range(6)])
        model[f"{mode}_win_weights"] = T.fit_conditional_logit_win(fitted.win_cols(cols), place[train])
        model[f"{mode}_win_temp"], model[f"{mode}_gbdt"] = 1.0, {"feature_scale": T.GBDT_FEATURE_SCALE}
        z_train, z_early, z_tune = (T.boat_scores(model, x, mode)[1] for x in (fitted, stopping, tuning))
        trees = T.fit_residual_gbdt_softmax(fitted, place[train], z_train, stopping, place[early], z_early, cols,
                                            n_trees=180, max_depth=4, num_leaves=15, lr=.04, l2=25.0, min_child=250)
        extra = T.eval_trees_batch(trees, T.build_gbdt_matrix(tuning, cols, T.GBDT_FEATURE_SCALE)).reshape(-1, 6)
        best = None
        for alpha in np.linspace(0, 2.2, 12):
            s = z_tune + alpha * extra
            fit = minimize_scalar(lambda t: np.mean(logsumexp(t * s, axis=1) - t * s[at, winner]), bounds=(.5, 1.5), method="bounded")
            if best is None or fit.fun < best[0]:
                best = fit.fun, fit.x, alpha
        model[f"{mode}_win_temp"] = best[1]
        model[f"{mode}_gbdt"].update(trees=trees, alpha=best[2])
    return model


def forecast_block(task):
    path, span, period = task
    data = dict(np.load(path))
    model = base_model(data, span)
    rows = np.flatnonzero((data["race"][:, 0] >= period[0]) & (data["race"][:, 0] < period[1]))
    print("forecast", *period, len(rows), flush=True)
    return rows, {mode: T.boat_scores(model, features(data, rows), mode) for mode in MODES}


def conditional_logit(x, offset, chosen, l2=1e-4):
    """Weights of the columns of x (race, boat, column) for the chosen boat; offset -inf = not available."""
    n, k, f = x.shape
    spread = x.reshape(-1, f).std(0) + 1e-9
    flat, at = (x.reshape(-1, f) / spread).astype(np.float32), np.arange(n)

    def objective(w):
        z = (flat @ w.astype(np.float32)).reshape(n, k).astype(float) + offset
        total = logsumexp(z, axis=1)
        p = np.exp(z - total[:, None])
        loss = np.mean(total - z[at, chosen])
        p[at, chosen] -= 1
        return loss + l2 / 2 * (w @ w), (flat.T @ p.astype(np.float32).ravel()).astype(float) / n + l2 * w

    return minimize(objective, np.zeros(f), jac=True, method="L-BFGS-B", options={"maxiter": 300, "ftol": 1e-10}).x / spread


def boost(inputs, start, chosen, early):
    """Trees on top of the logits `start`; the number of trees comes from the races marked `early`."""
    import lightgbm as lgb
    left, k = np.isfinite(start), int(np.isfinite(start[0]).sum())
    label = np.arange(6)[None] == chosen[:, None]

    def dataset(rows, reference=None):
        keep = left[rows]
        return lgb.Dataset(inputs[rows][keep], label=label[rows][keep].astype(float), init_score=start[rows][keep], reference=reference)

    def objective(z, data):
        p = softmax(z.reshape(-1, k), axis=1)
        return (p - data.get_label().reshape(-1, k)).ravel(), np.maximum(1e-4, p * (1 - p)).ravel()

    def loss(z, data):
        z = z.reshape(-1, k)
        return "loss", float(np.mean(logsumexp(z, axis=1) - (z * data.get_label().reshape(-1, k)).sum(1))), False

    params = {**TREES, "objective": objective}
    train = dataset(np.flatnonzero(~early))
    rounds = lgb.train(params, train, 600, valid_sets=[dataset(np.flatnonzero(early), train)], feval=loss,
                       callbacks=[lgb.early_stopping(40, verbose=False)]).best_iteration
    model = lgb.train(params, dataset(np.arange(len(start))), rounds)
    model.best_iteration = rounds
    return [nested(tree) for tree in T.export_trees(model) if tree[0]]


def nested(tree, node=0):
    """The form read by boat_refine.tree_sum(). The inputs are whole numbers, so the thresholds can be whole numbers too."""
    feature, threshold, low, high, leaves = tree
    if node < 0:
        return round(leaves[-node - 1] * LEAF)
    return [feature[node], int(np.floor(threshold[node])), nested(tree, low[node]), nested(tree, high[node])]


def fit(mode, scores, lanes, items, place, dates):
    z, wl = scores
    win, order = softmax(wl, axis=1), np.argsort(place, 1)[:, :3]
    courses = lanes if mode == "live" else np.tile(np.arange(6), (len(z), 1))
    spread = centre(items, np.ones(items.shape[2])).reshape(-1, items.shape[2]).std(0)
    par = {"sd": [float(f"{v:.5g}") for v in spread]}
    x = centre(items, par["sd"])
    heads = []
    for stage, name in ((1, "second"), (2, "third")):
        base, left = rank.design_v5(z, wl, win, order[:, :stage].T, courses=courses if mode == "live" else None)
        w = conditional_logit(np.concatenate([base, x], 2), np.where(left, 0.0, -np.inf), order[:, stage])
        heads.append(w[:base.shape[2]].round(8).tolist())
        par[name] = w[base.shape[2]:].round(6).tolist()
    par["heads"] = heads
    logs = split(rank.distribution_v5(z, wl, win, heads, courses=courses if mode == "live" else None))
    own = np.eye(6)[courses]
    first = np.concatenate([np.ones((*win.shape, 1)), logs[0][:, :, None], x], 2)
    w = conditional_logit((own[:, :, :, None] * first[:, :, None, :]).reshape(len(z), 6, -1), logs[0], order[:, 0])
    par["win"] = w.reshape(6, -1).round(6).tolist()
    early = dates >= (date.fromisoformat(max(dates)) - timedelta(days=60)).isoformat()
    par["trees"] = []
    for stage in range(3):
        picks = list(order[:, :stage].T)
        par["trees"].append(boost(tree_inputs(logs, courses, x, items, picks), linear(par, logs, courses, x, picks), order[:, stage], early))
    return par


def corrected(par, mode, scores, lanes, items):
    z, wl = scores
    courses = lanes if mode == "live" else np.tile(np.arange(6), (len(z), 1))
    tickets = rank.distribution_v5(z, wl, softmax(wl, axis=1), par["heads"], courses=courses if mode == "live" else None)
    return np.concatenate([refine(par, tickets[a:a + 2000], courses[a:a + 2000], items[a:a + 2000]) for a in range(0, len(z), 2000)])


def long_numbers(paths, race):
    """The long-run forecast of our races as published (whole numbers), nan where there is none."""
    ids = np.array([int(day.replace("-", "") + venue + number) for day, venue, number in race])
    out = np.full((len(ids), 120), np.nan)
    for path in paths:
        z = np.load(path)
        at = np.minimum(np.searchsorted(ids, z["id"]), len(ids) - 1)
        ours = ids[at] == z["id"]
        if not np.isnan(out[at[ours]]).all():
            raise ValueError("Two long-run forecasts of one race")
        out[at[ours]] = np.rint(-LONG_UNIT * z["L"][ours].astype(float))
    return out


def probabilities(long):
    return np.exp(-long / LONG_UNIT)


def weigh(forecasts, place):
    """Weights of the logs of several forecasts that were made without these races: one row per place."""
    at, order, weights = np.arange(len(place)), np.argsort(place, 1)[:, :3], []
    for k, steps in enumerate(zip(*(split(p) for p in forecasts))):
        steps = [step[(at, *order[:, :k].T)] for step in steps]
        left = np.isfinite(steps[0])
        weights.append(conditional_logit(np.stack([np.where(left, v, 0) for v in steps], 2), np.where(left, 0.0, -np.inf), order[:, k]))
    return np.array(weights).round(4)


def pooled(weights, forecasts):
    """boat_refine.mix() for any number of forecasts, all given as probabilities."""
    logs = [split(p) for p in forecasts]

    def step(picks):
        ahead = [np.tile(p, len(logs[0][0])) for p in picks.T]
        steps = [given([np.repeat(v, len(picks), 0) for v in part], ahead) for part in logs]
        z = np.full(steps[0].shape, -np.inf)
        left = np.isfinite(steps[0])
        z[left] = sum(w * v[left] for w, v in zip(weights[picks.shape[1]], steps))
        return softmax(z, axis=1).reshape(-1, len(picks), 6)

    return chain(step)


def learn_exhibition(mixed, aim, own, lanes, items, order):
    """Small trees that turn the mixed forecast into the one that large models with the exhibition times would have given.

    The later places are learned behind the real finishers and behind finishers drawn from that forecast."""
    import lightgbm as lgb
    logs, wanted, own, seen = split(mixed), split(aim), [split(p) for p in own], exhibition(EXHIBITION, items)
    rng, reach = np.random.default_rng(1), np.cumsum(aim, 1) / aim.sum(1, keepdims=True)
    trees = []
    for stage in range(3):
        rows = []
        for drawn in range((1, 3, 4)[stage]):
            ahead = rank.ORDERS[(reach < rng.random(len(mixed))[:, None]).sum(1).clip(0, 119)] if drawn else order
            picks = list(ahead[:, :stage].T)
            start = given(logs, picks)
            left = np.isfinite(start)
            rows.append((exhibition_inputs(logs, own, lanes, seen, items, picks)[left], np.exp(given(wanted, picks))[left], start[left]))
        x, label, start = (np.concatenate(part) for part in zip(*rows))

        def objective(z, data):
            p = softmax(z.reshape(-1, 6 - stage), axis=1)
            return (p - data.get_label().reshape(-1, 6 - stage)).ravel(), np.maximum(1e-4, p * (1 - p)).ravel()

        model = lgb.train({**EXHIBIT, "objective": objective}, lgb.Dataset(x, label=label, init_score=start), EXHIBIT_ROUNDS)
        trees.append([nested(tree) for tree in T.export_trees(model) if tree[0]])
    return {"usual": list(EXHIBITION), "trees": trees}


def compare(new, old, place, dates):
    """Trifecta forecasts of the same races: log loss, hits of the 15 most likely tickets and of the favourite, calibration."""
    out = {"races": len(place), "first": str(min(dates)), "last": str(max(dates))}
    values = {}
    for name, tickets in (("before", old), ("after", new)):
        stats, loss = rank.rank_scores(tickets, place)
        marginals = rank.marginal(tickets)
        actual = np.argsort(place, 1)[:, :3]
        hit = (rank.ORDERS[None] == actual[:, None]).all(2)
        ahead = (tickets > tickets[hit][:, None]).sum(1)
        values[name] = {"log_loss": loss, "top15": ahead < 15, "top10": ahead < 10, "top5": ahead < 5,
                        "winner": marginals[:, :, 0].argmax(1) == actual[:, 0]}
        out[name] = {k: round(float(v.mean()), 5) for k, v in values[name].items()}
        out[name].update(top15_expected=round(stats["top15_mass"], 5), win_ece=T.metrics(marginals[:, :, 0], place, 0)["ece"],
                         top2_ece=T.metrics(marginals[:, :, 1], place, 1)["ece"], top3_ece=T.metrics(marginals[:, :, 2], place, 2)["ece"])
    out["change_ci95"] = {k: rank.loss_interval(values["after"][k].astype(float) - values["before"][k], dates) for k in values["after"]}
    # Hits of the 15 most likely tickets by their total probability: below 50%, 50-60%, 60-70%, 70-80%, from 80%.
    hit, mass = values["after"]["top15"], np.sort(new, 1)[:, -15:].sum(1)
    band = np.digitize(mass, (.5, .6, .7, .8))
    out["top15_by_mass"] = [[int(hit[band == k].sum()), int((band == k).sum())] for k in range(5)]
    out["top15_from_70_ci95"] = rank.loss_interval(hit[band >= 3].astype(float), dates[band >= 3])
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", required=True)
    parser.add_argument("--work", required=True, help="keeps the slow steps 1 and 2 between runs")
    parser.add_argument("--check", help="first day of the untouched races")
    parser.add_argument("--until", default="9999-12-31", help="ignore races from this day on")
    parser.add_argument("--model", default="boatrace/data/model_params.json")
    parser.add_argument("--output")
    parser.add_argument("--long", nargs="+", required=True, help="forecasts of races that the long-run model had not seen")
    parser.add_argument("--long-model", required=True, help="the long-run model that will be published with --output")
    parser.add_argument("--exhibit", nargs="+", required=True, help="the same races after the exhibition, one file per large model")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    warnings.filterwarnings("ignore", message=".*best_iteration.*")
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    if not (work / "races.npz").exists():
        with Pool(args.jobs) as pool:
            np.savez(work / "races.npz", **merged(pool.map(collect, [(args.db, i, args.jobs) for i in range(args.jobs)])))
    data = dict(np.load(work / "races.npz"))
    dates, place = data["race"][:, 0], data["place"]
    form = data["items"][:, :, :len(boat_form.ITEMS)]
    form[:] = np.round(form * boat_form.UNIT) / boat_form.UNIT  # as published
    if not (work / "base.npz").exists():
        found = {f"{mode}_{k}": np.full((len(dates), 6, 3) if k == "z" else (len(dates), 6), np.nan) for mode in MODES for k in ("z", "wl")}
        with Pool(max(1, args.jobs // 2)) as pool:
            for rows, scores in pool.imap_unordered(forecast_block, [(work / "races.npz", *block) for block in BLOCKS]):
                for mode in MODES:
                    found[f"{mode}_z"][rows], found[f"{mode}_wl"][rows] = scores[mode]
        np.savez(work / "base.npz", **found)
    base = dict(np.load(work / "base.npz"))
    published = json.loads(Path(args.model).read_text())
    usable = (dates >= FIRST) & (dates < args.until)
    result = {"version": 2, "base_version": published["version"], "items": ITEMS["live"]}
    long = long_numbers(args.long, data["race"])
    told = ~np.isnan(long[:, 0])
    large = [long_numbers([path], data["race"]) for path in args.exhibit]

    @cache
    def fitted(mode, stop):
        """The correction fitted on the races before that day."""
        rows = np.flatnonzero(usable & (dates < stop))
        return fit(mode, (base[f"{mode}_z"][rows], base[f"{mode}_wl"][rows]), data["lanes"][rows],
                   data["items"][rows][:, :, :len(ITEMS[mode])], place[rows], dates[rows])

    def own(par, mode, rows, scores=None):
        return corrected(par, mode, scores or (base[f"{mode}_z"][rows], base[f"{mode}_wl"][rows]), data["lanes"][rows],
                         data["items"][rows][:, :, :len(ITEMS[mode])])

    def long_part(until):
        """The part `long` of the published numbers, learned on the races before that day."""
        rows = np.flatnonzero(usable & told & (dates >= WEIGH) & (dates < until))
        if any(np.isnan(found[rows]).any() for found in large):
            parser.error("--exhibit must hold the races of --long")
        print("weights of the mix from", len(rows), "races", flush=True)
        alone = {mode: own(fitted(mode, WEIGH), mode, rows) for mode in MODES}
        out = {mode: weigh((alone[mode], probabilities(long[rows])), place[rows]).ravel().tolist() for mode in MODES}
        forecasts = alone["live"], *(probabilities(found[rows]) for found in (long, *large))
        out["exhibit"] = learn_exhibition(mix(out["live"], alone["live"], long[rows]), pooled(weigh(forecasts, place[rows]), forecasts),
                                          (alone["live"], alone["pre"]), data["lanes"][rows], data["items"][rows],
                                          np.argsort(place[rows], 1)[:, :3])
        return out

    if args.check:
        report, checked = {}, {**result, "long": long_part(args.check)}
        print({mode: checked["long"][mode] for mode in MODES}, flush=True)
        rows, alone = np.flatnonzero(usable & (dates >= args.check)), {}
        for mode in MODES:
            par = checked[mode] = fitted(mode, args.check)
            scores = (T.boat_scores(published, features(data, rows), mode) if args.check > published["data_used_until"]
                      else (base[f"{mode}_z"][rows], base[f"{mode}_wl"][rows]))
            old = rank.distribution_v5(*scores, softmax(scores[1], axis=1), published["rank_heads"][mode],
                                       courses=data["lanes"][rows] if mode == "live" else None)
            alone[mode] = own(par, mode, rows, scores)
            new = np.where(told[rows][:, None], mix(checked["long"][mode], alone[mode], np.nan_to_num(long[rows], nan=100)), alone[mode])
            step = compare(new, alone[mode], place[rows], dates[rows])
            print(mode, "what the long-run forecast adds:", json.dumps(step, indent=1), flush=True)
            if mode == "live":
                mixed = new
                new = np.where(told[rows][:, None], exhibit(checked["long"]["exhibit"], mixed, (alone["live"], alone["pre"]),
                                                            data["lanes"][rows], data["items"][rows]), mixed)
                step = compare(new, mixed, place[rows], dates[rows])
                print("what the exhibition adds to that:", json.dumps(step, indent=1), flush=True)
            report[mode] = {**compare(new, old, place[rows], dates[rows]), "trees": [len(t) for t in par["trees"]]}
            print(mode, json.dumps(report[mode], indent=1), flush=True)
        result["check"] = report
        write_json(work / "check_params.json", checked)  # what was measured, for further checks on the same days
    if args.output:
        model = read_model(args.long_model)["id"]
        result.update(fitted_until=str(max(dates[usable])), **{mode: fitted(mode, args.until) for mode in MODES},
                      long={"model": model, **long_part(args.until)})
        write_json(args.output, result)


if __name__ == "__main__":
    main()
