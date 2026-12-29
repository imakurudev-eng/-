"""Fit the long-run forecast (boat_long.py) on the official archive. Run by hand, never on GitHub Actions.

The archive is the database built by tools/build.py of the private repository boatrace-archive.
  python scripts/fit_boat_long.py ARCHIVE.sqlite WORK entry   --first 2020-01-01 --stop 2025-04-01
  python scripts/fit_boat_long.py ARCHIVE.sqlite WORK inputs  --first 2016-01-01
  python scripts/fit_boat_long.py ARCHIVE.sqlite WORK fit     --first 2016-01-01 --stop 2026-08-02 --output MODEL.json.gz
  python scripts/fit_boat_long.py ARCHIVE.sqlite WORK predict --first 2026-08-02 --model MODEL.json.gz --output FORECASTS.npz
Only races before --stop are used for fitting.
Inputs are computed year by year from the two years before, exactly as the site does it every day.
"""
import argparse
import gzip
import hashlib
import json
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import lightgbm as lgb
import numpy as np
from scipy.optimize import minimize
from scipy.special import logsumexp, softmax

import boat_long as L
from rank_model import ORDERS

ENTRY = {"learning_rate": .08, "num_leaves": 31, "max_depth": 7, "min_child_samples": 500, "reg_lambda": 20.0,
         "colsample_bytree": .6, "subsample": .8, "subsample_freq": 1}
TREES = {"learning_rate": .05, "num_leaves": 63, "max_depth": 8, "min_child_samples": 400, "reg_lambda": 30.0,
         "colsample_bytree": .4, "subsample": .7, "subsample_freq": 1, "max_bin": 127}
ROUNDS = 500  # measured on the eight months after the races used for fitting; stopping on a few weeks ended too early
COMMON = {"verbose": -1, "seed": 1, "deterministic": True, "force_row_wise": True}
STARTED = time.time()


def say(*words):
    print(*words, f"{time.time() - STARTED:.0f}s", flush=True)


def ymd(day):
    return int(day.replace("-", ""))


def archive_races(path, first, last):
    """Arrays for boat_long.Races of the races from day `first` to day `last` (yyyymmdd)."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    span = first * 10000, last * 10000 + 9999
    rows = db.execute("""SELECT r.race_id, coalesce(r.fixed, 0), coalesce(r.deadline, 0), coalesce(r.wind_m, -1), coalesce(r.wave_cm, -1),
        coalesce(r.name, ''), coalesce(m.title, ''), coalesce(r.method, '') FROM races r
        LEFT JOIN meetings m ON m.date = r.date AND m.venue = r.venue AND m.source = 'B'
        WHERE r.in_b = 1 AND r.race_id BETWEEN ? AND ? ORDER BY r.race_id""", span).fetchall()
    ids = np.array([row[0] for row in rows], np.int64)
    out = {"id": ids, "fixed": np.array([bool(row[1]) for row in rows]), "clock": np.array([row[2] for row in rows], float),
           "wind": np.array([row[3] for row in rows], float), "wave": np.array([row[4] for row in rows], float),
           "name": np.array([row[5] for row in rows]), "title": np.array([row[6] for row in rows]),
           "method": np.array([row[7] for row in rows])}

    def by_boat(query, names, text=None):
        rows = db.execute(query, span).fetchall()
        numbers = np.array([row[:2 + len(names)] for row in rows], float)
        race, boat = np.searchsorted(ids, numbers[:, 0].astype(np.int64)), numbers[:, 1].astype(int) - 1
        ok = (race < len(ids)) & (ids[np.minimum(race, len(ids) - 1)] == numbers[:, 0].astype(np.int64))
        for k, name in enumerate(names):
            out[name] = np.full((len(ids), 6), np.nan)
            out[name][race[ok], boat[ok]] = numbers[ok, 2 + k]
        if text:
            out[text] = np.full((len(ids), 6), "", dtype="<U16")
            out[text][race[ok], boat[ok]] = np.array([row[-1] or "" for row in rows])[ok]

    by_boat("""SELECT race_id, boat, reg, CASE grade WHEN 'A1' THEN 0 WHEN 'A2' THEN 1 WHEN 'B1' THEN 2 ELSE 3 END, win, two, local_win,
        local_two, motor, motor_two, hull, hull_two, weight, age, series FROM entries WHERE race_id BETWEEN ? AND ?""",
            ("reg", "grade", "win", "two", "local_win", "local_two", "motor", "motor2", "hull", "hull2", "weight", "age"), "series")
    by_boat("""SELECT race_id, boat, reg, place, CASE WHEN mark IS NULL THEN 0 WHEN mark LIKE 'S%' THEN 1 WHEN mark LIKE 'F%' THEN 2
        WHEN mark LIKE 'L%' THEN 3 ELSE 4 END, course, CASE WHEN start_mark IS NULL THEN start END, exhibition
        FROM results WHERE race_id BETWEEN ? AND ?""", ("raced", "place", "mark", "course", "start", "exhibition"))
    out["started"] = (out["reg"] == out.pop("raced")) & (out["reg"] > 0)
    for name in ("win", "two", "local_win", "local_two", "motor2", "hull2"):
        out[name] = np.where(out[name] > 0, out[name] / 100, np.nan)
    out["weight"] = np.where(out["weight"] > 30, out["weight"], np.nan)
    for name in ("start", "exhibition"):
        out[name] = np.where(out["started"], out[name] / 100, np.nan)
    for name in ("place", "mark", "course"):
        out[name] = np.where(out["started"], np.nan_to_num(out[name]), 0).astype(int)
    for name in ("reg", "grade", "motor", "hull"):
        out[name] = np.nan_to_num(out[name]).astype(int)
    records = db.execute("""SELECT r.reg, r.year * 2 + r.half, r.sex, r.win_rate, r.average_start, r.ability, c.course,
        c.entries, c.p1, c.p1 + c.p2, c.average_start FROM racers r JOIN racer_courses c USING (file, reg) ORDER BY 1, 2, c.course""").fetchall()
    records = np.array(records, float).reshape(-1, 6, 11)
    out["records"] = np.concatenate([records[:, 0, :3], records[:, 0, 3:6] / 100, records[:, :, 7], records[:, :, 8],
                                     records[:, :, 9], records[:, :, 10] / 100], 1)
    return out


def year_of(job):
    """The races of one year, with the two years before them as history."""
    path, begin, end = job
    history = date.fromisoformat(f"{begin // 10000}-01-01") - timedelta(days=731)
    r = L.Races(archive_races(path, int(f"{history:%Y%m%d}"), end))
    day = r.id // 10000
    return r, np.flatnonzero((day >= begin) & (day <= end) & (r.reg > 0).all(1))


def years(first, last):
    return [(max(first, y * 10000 + 101), min(last, y * 10000 + 1231)) for y in range(first // 10000, last // 10000 + 1)]


# --- Who takes which course ---------------------------------------------------------------------------------------------


def entry_part(job):
    """Rows of the entry model: every course goes to one of the boats still outside."""
    path, begin, end, file = job
    r, rows = year_of((path, begin, end))
    rows = rows[r.whole[rows] & ~r.fixed[rows]]
    card, lanes = L.entry_card(r, rows), r.lane[rows]
    x, y, race = [], [], []
    for step in range(5):
        found, left = L.entry_rows(card, np.arange(len(rows)), lanes, step)
        x.append(found)
        y.append((lanes == step)[left])
        race.append(np.repeat(r.id[rows] * 10 + step, 6 - step))
    np.savez(file, x=np.concatenate(x), y=np.concatenate(y), race=np.concatenate(race))
    return file


def grouped(z, sizes):
    """Probabilities and log sums of a softmax over consecutive groups of rows."""
    start = np.r_[0, np.cumsum(sizes)[:-1]]
    top = np.maximum.reduceat(z, start)
    e = np.exp(z - np.repeat(top, sizes))
    total = np.add.reduceat(e, start)
    return e / np.repeat(total, sizes), np.log(total) + top


def fit_entry(files, stop, threads):
    parts = [np.load(f) for f in files]
    x, y, race = (np.concatenate([p[k] for p in parts]) for k in ("x", "y", "race"))
    day = race // 100000
    keep = day < stop
    x, y, race, day = x[keep], y[keep].astype(float), race[keep], day[keep]
    held = day >= np.unique(day)[-56]
    sets, sizes = [], {}
    for part in (~held, held):
        sizes[int(part.sum())] = np.unique(race[part], return_counts=True)[1]
        order = np.argsort(race[part], kind="stable")
        sets.append((x[part][order], y[part][order]))
    train = lgb.Dataset(*sets[0], free_raw_data=True)
    check = lgb.Dataset(*sets[1], reference=train)

    def objective(z, data):
        p, _ = grouped(z, sizes[len(z)])
        return p - data.get_label(), np.maximum(1e-5, p * (1 - p))

    def loss(z, data):
        _, total = grouped(z, sizes[len(z)])
        return "loss", float((total.sum() - (z * data.get_label()).sum()) / (len(total) / 5)), False

    found = lgb.train({**COMMON, **ENTRY, "num_threads": threads, "objective": objective}, train, 500, valid_sets=[check], feval=loss,
                      callbacks=[lgb.early_stopping(25, verbose=False)])
    say(f"entry model: {len(np.unique(race // 10)):,} races, {found.best_iteration} trees, loss {found.best_score['valid_0']['loss']:.4f}")
    return slim(found)


def slim(found):
    """The trees as text, without what only describes the fit, and with leaves of six digits."""
    out = []
    for line in found.model_to_string(num_iteration=found.best_iteration).split("\nend of trees")[0].split("\n"):
        name, _, value = line.partition("=")
        if name == "leaf_value":
            line = f"{name}=" + " ".join(f"{float(v):.6g}" for v in value.split())
        if name not in ("split_gain", "leaf_weight", "leaf_count", "internal_value", "internal_weight", "internal_count", "tree_sizes"):
            out.append(line)
    return "\n".join(out) + "\nend of trees\n"


# --- Inputs, year by year -----------------------------------------------------------------------------------------------


def inputs_part(job):
    path, begin, end, trees, file = job
    r, rows = year_of((path, begin, end))
    values, lane = L.inputs(r, rows, lgb.Booster(model_file=trees))
    np.savez(file, x=np.stack(list(values.values()), 2), names=np.array(list(values)), id=r.id[rows], lane=lane, order=r.order[rows],
             regular=r.regular[rows], real=r.lane[rows], whole=r.whole[rows])
    return file, len(rows)


def load_inputs(work, first, last, regular=True):
    """The races of some years: inputs, finishing order and id. regular: only races that all six boats finished or tried to."""
    parts = []
    for begin, _ in years(first, last):
        z = np.load(work / f"inputs_{begin // 10000}.npz")
        day = z["id"] // 10000
        keep = np.flatnonzero((day >= first) & (day <= last) & (z["regular"] | (not regular)))
        parts.append((z["x"][keep], z["lane"][keep], np.where(z["regular"][keep, None], z["order"][keep], -1), z["id"][keep]))
        names = z["names"].tolist()
    x, lane, order, ids = (np.concatenate(v) for v in zip(*parts))
    return L.Field(names, x, lane), order, ids


# --- Who finishes where -------------------------------------------------------------------------------------------------


def fit_linear(gaps, lane, chosen, left=None, extra=None, by_course=False, pull=2e-3):
    """Conditional logit with the weights in the order that boat_long.linear() reads."""
    n, f = len(gaps), gaps.shape[2]
    switches = np.concatenate([np.eye(6, dtype=np.float32)[lane], *([extra] if extra is not None else []), gaps], 2)
    m, at = switches.shape[2], np.arange(n)
    flat = switches.reshape(-1, m)
    off = 0.0 if left is None else np.where(left, 0.0, -np.inf)
    where = [np.flatnonzero(lane.ravel() == c) for c in range(6)] if by_course else []
    own = [gaps.reshape(-1, f)[i] for i in where]
    weight = np.r_[np.full(m, pull / 20), np.full(f * len(own), pull * 2)]

    def loss(w):
        z = flat @ w[:m].astype(np.float32)
        for c, rows in enumerate(own):
            z[where[c]] += rows @ w[m + c * f:m + c * f + f].astype(np.float32)
        z = z.reshape(n, 6).astype(float) + off
        total = logsumexp(z, axis=1)
        p = np.exp(z - total[:, None])
        value = np.mean(total - z[at, chosen])
        p[at, chosen] -= 1
        g = p.astype(np.float32).ravel()
        slope = np.concatenate([flat.T @ g, *(rows.T @ g[i] for rows, i in zip(own, where))]).astype(float)
        return value + (weight * w * w).sum() / 2, slope / n + weight * w

    return minimize(loss, np.zeros(len(weight)), jac=True, method="L-BFGS-B", options={"maxiter": 150, "ftol": 1e-9}).x


def fit_trees(data, size, threads):
    """Trees on top of the linear start: one softmax over the `size` boats left in a race."""

    def objective(z, data):
        p = softmax(z.reshape(-1, size), axis=1)
        return (p - data.get_label().reshape(-1, size)).ravel(), np.maximum(1e-4, p * (1 - p)).ravel()

    return lgb.train({**COMMON, **TREES, "num_threads": threads, "objective": objective}, data, ROUNDS)


def fit(field, order, ids, entry_trees, threads):
    day = ids // 10000
    gaps, spread = field.gaps()
    few = np.arange(0, field.n, max(1, field.n // 100000))  # enough for the linear start
    weights, trees = [fit_linear(gaps[few], field.lane[few], order[few, 0], by_course=True)], []
    power = L.linear(weights[0], gaps, field.lane)
    rows = L.with_rivals(field, power)
    for k in range(3):
        placed = [order[:, i] for i in range(k)]
        if k:
            left = np.ones((field.n, 6), bool)
            for p in placed:
                left[np.arange(field.n), p] = False
            pairs = L.course_pairs(field.lane, placed)
            weights.append(fit_linear(gaps[few], field.lane[few], order[few, k], left[few], pairs[few]))
            start = L.linear(weights[k], gaps, field.lane, pairs)
            seen, left = L.after(field, rows, power, placed)
        else:
            seen, left, start = rows, np.ones((field.n, 6), bool), power
        chosen = np.arange(6)[None] == order[:, k][:, None]
        seen = seen[left]
        if k == 2:
            rows = None
        data = lgb.Dataset(seen, label=chosen[left].astype(np.float32), init_score=start[left],
                           params={**COMMON, **TREES, "num_threads": threads}).construct()
        seen = None  # gigabytes that the trees no longer need
        trees.append(slim(fit_trees(data, 6 - k, threads)))
        say(f"place {k + 1} fitted")
    saved = {"version": 1, "trained_from": int(day.min()), "trained_to": int(day.max()), "races": field.n, "window": L.WINDOW,
             "inputs": field.names, "spread": [round(float(v), 7) for v in spread],
             "weights": [[round(float(v), 7) for v in w] for w in weights], "entry_trees": entry_trees, "trees": trees}
    saved["id"] = hashlib.sha256(json.dumps(saved, sort_keys=True).encode()).hexdigest()[:16]
    return saved


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("archive")
    parser.add_argument("work", type=Path)
    parser.add_argument("step", choices=["entry", "inputs", "fit", "predict"])
    parser.add_argument("--first", type=ymd, required=True)
    parser.add_argument("--stop", type=ymd, default=99999999)
    parser.add_argument("--entry", help="file of the entry model, default WORK/entry.txt")
    parser.add_argument("--model")
    parser.add_argument("--output")
    parser.add_argument("--every", type=int, default=1, help="predict: only every nth race")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    trees = args.entry or str(args.work / "entry.txt")
    last = sqlite3.connect(f"file:{args.archive}?mode=ro", uri=True).execute("SELECT max(race_id) FROM races").fetchone()[0] // 10000
    end = min(last, args.stop)
    if args.step == "entry":
        jobs = [(args.archive, a, b, str(args.work / f"entry_{a // 10000}.npz")) for a, b in years(args.first, end)]
        with ProcessPoolExecutor(args.workers) as pool:
            files = list(pool.map(entry_part, jobs))
        say("rows ready")
        Path(trees).write_text(fit_entry(files, args.stop, args.threads))
    elif args.step == "inputs":
        jobs = [(args.archive, a, b, trees, str(args.work / f"inputs_{a // 10000}.npz")) for a, b in years(args.first, end)]
        with ProcessPoolExecutor(args.workers) as pool:
            for file, n in pool.map(inputs_part, jobs):
                say(file, n)
    elif args.step == "fit":
        field, order, ids = load_inputs(args.work, args.first, end)
        use = ids // 10000 < args.stop
        say(f"{use.sum():,} races")
        saved = fit(field.some(use), order[use], ids[use], Path(trees).read_text(), args.threads)
        raw = gzip.compress(json.dumps(saved, separators=(",", ":")).encode(), mtime=0)
        Path(args.output or L.MODEL).write_bytes(raw)
        say(f"model {saved['id']}: {len(raw) / 1e6:.2f} MB")
    else:
        field, order, ids = load_inputs(args.work, args.first, end, regular=False)
        use = np.flatnonzero(ids // 10000 < args.stop)[::args.every]
        found = L.Forecast(L.read_model(args.model or L.MODEL)).tickets(field.some(use))
        hit = (ORDERS[None] == order[use][:, None]).all(2)
        known = hit.any(1)
        ahead = (found[known] > found[hit][:, None]).sum(1)
        say(f"{known.sum():,} races, loss {-found[hit].mean():.5f}, among the first 15 {(ahead < 15).mean():.4f}")
        np.savez(args.output, id=ids[use], L=found.astype(np.float32), order=order[use])


if __name__ == "__main__":
    main()
