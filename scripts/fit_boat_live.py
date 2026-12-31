"""Fit the trees that correct the long-run forecast after the exhibition and write boatrace/data/long_live.json.

Run by hand, never on GitHub Actions. The page applies them (refine.mjs, boat_refine.with_exhibition).
  python scripts/fit_boat_live.py WORK --fit OTHER_HALF.npz --stop EARLIER.npz [--archive ARCHIVE.sqlite] [--output FILE]
WORK holds the inputs of fit_boat_long.py, whose races have the exhibition times (or pass --archive for older inputs).
Both forecasts must come from long-run models that had not seen the races (fit_boat_long.py predict).
The trees learn from --fit. The races of --stop are later, and only decide the number and the size of the trees.
Keep the races for the weights of the mix out of both.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3

import lightgbm as lgb
import numpy as np
from scipy.special import logsumexp, softmax

from boat_long import EXHIBITION, day_number
from boat_refine import LONG_UNIT, given, live_inputs, live_rows, split, usable_times
from fit_boat_refine import nested
from official import write_json
import train_models as T

SIZES = ({"max_depth": 3, "num_leaves": 8, "learning_rate": .08, "min_child_samples": 2000},
         {"max_depth": 5, "num_leaves": 16, "learning_rate": .06, "min_child_samples": 1500})
COMMON = {"verbose": -1, "seed": 1, "deterministic": True, "force_row_wise": True, "reg_lambda": 50.0, "colsample_bytree": .7,
          "subsample": .7, "subsample_freq": 1}
HALFLIFE = 1460.0  # days, as in fit_boat_long.py


def archive_exhibition(archive, year, ids):
    """Fallback when inputs_YYYY.npz was built before `exhibition` was saved in it."""
    out = np.full((len(ids), 6), np.nan)
    db = sqlite3.connect(f"file:{archive}?mode=ro", uri=True)
    span = int(year) * 100000000, (int(year) + 1) * 100000000 - 1
    rows = db.execute(
        "SELECT race_id, boat, exhibition FROM results WHERE race_id BETWEEN ? AND ? AND exhibition IS NOT NULL",
        span,
    ).fetchall()
    db.close()
    if not rows:
        return out
    arr = np.array(rows, float)
    rids = arr[:, 0].astype(np.int64)
    at = np.searchsorted(ids, rids)
    ok = (at < len(ids)) & (ids[np.minimum(at, len(ids) - 1)] == rids)
    boats = arr[ok, 1].astype(int) - 1
    valid = (boats >= 0) & (boats < 6)
    out[at[ok][valid], boats[valid]] = arr[ok, 2][valid] / 100.0
    return out


def races(work, path, archive=None):
    """Forecasts as published, finishing order, date and what the trees know of the races with enough exhibition times."""
    z = np.load(path)
    ids, times = z["id"], np.full((len(z["id"]), 6), np.nan)
    for year in np.unique(ids // 10**8):
        inputs, rows = np.load(work / f"inputs_{year}.npz"), np.flatnonzero(ids // 10**8 == year)
        at = np.searchsorted(inputs["id"], ids[rows])
        if not (inputs["id"][at] == ids[rows]).all():
            raise ValueError(f"The inputs of {year} do not have every race")
        if "exhibition" in inputs.files:
            times[rows] = inputs["exhibition"][at]
        elif archive:
            times[rows] = archive_exhibition(archive, year, ids[rows])
        else:
            raise ValueError(f"inputs_{year}.npz has no `exhibition`; rebuild inputs or pass --archive")
    times, enough = usable_times(times)
    keep = enough & (z["order"] >= 0).all(1)
    logs = split(np.exp(-np.rint(-LONG_UNIT * z["L"][keep].astype(float)) / LONG_UNIT))
    return logs, z["order"][keep], ids[keep] // 10000, live_rows(EXHIBITION, z["exh"][keep], times[keep])


def rows_of(data, stage):
    logs, order, _, boats = data
    picks = list(order[:, :stage].T)
    start = given(logs, picks)
    left = np.isfinite(start)
    chosen = np.arange(6)[None] == order[:, stage][:, None]
    return live_inputs(boats, logs, picks)[left].astype(np.float32), start[left], chosen[left].astype(float)


def grow(fit, stop, weights, size, k, threads):
    train = lgb.Dataset(fit[0], label=fit[2], init_score=fit[1])
    check = lgb.Dataset(stop[0], label=stop[2], init_score=stop[1], reference=train)
    each = np.repeat(weights, k)

    def objective(z, data):
        p = softmax(z.reshape(-1, k), axis=1).ravel()
        return (p - data.get_label()) * each, np.maximum(1e-4, p * (1 - p)) * each

    def loss(z, data):
        z = z.reshape(-1, k)
        return "loss", float(np.mean(logsumexp(z, axis=1) - (z * data.get_label().reshape(-1, k)).sum(1))), False

    model = lgb.train({**COMMON, **size, "num_threads": threads, "objective": objective}, train, 700, valid_sets=[check], feval=loss,
                      callbacks=[lgb.early_stopping(30, verbose=False)])
    return model.best_score["valid_0"]["loss"], loss(stop[1], check)[1], model


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("work", type=Path)
    parser.add_argument("--fit", type=Path, nargs="+", required=True)
    parser.add_argument("--stop", type=Path, required=True)
    parser.add_argument("--archive", help="optional archive sqlite if inputs_YYYY.npz lacks exhibition times")
    parser.add_argument("--output", type=Path, default=Path("boatrace/data/long_live.json"))
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    parts, stop = [races(args.work, path, args.archive) for path in args.fit], races(args.work, args.stop, args.archive)
    fit = ([np.concatenate(v) for v in zip(*(p[0] for p in parts))], *(np.concatenate([p[i] for p in parts]) for i in (1, 2)),
           [np.concatenate(v) for v in zip(*(p[3] for p in parts))])
    if fit[2].max() >= stop[2].min():
        raise SystemExit("The races of --stop must be later than those of --fit")
    days = day_number(fit[2])
    weights = .5 ** ((days.max() - days) / HALFLIFE)
    weights /= weights.mean()
    print(f"{len(days):,} races to fit, {len(stop[2]):,} to stop", flush=True)
    trees = []
    for stage in range(3):
        a, b = rows_of(fit, stage), rows_of(stop, stage)
        found = [grow(a, b, weights, size, 6 - stage, args.threads) for size in SIZES]
        after, before, model = min(found, key=lambda f: f[0])
        trees.append([nested(tree) for tree in T.export_trees(model) if tree[0]])
        print(f"place {stage + 1}: {len(trees[-1])} trees of {model.params['num_leaves']} leaves, loss {before:.5f} -> {after:.5f}", flush=True)
    out = {"version": 1, "fitted_until": str(fit[2].max()), "frames": EXHIBITION.tolist(), "trees": trees}
    write_json(args.output, {"id": hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:16], **out})


if __name__ == "__main__":
    main()
