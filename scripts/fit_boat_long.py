"""Fit the long-run forecast (boat_long.py) on the official archive. Run by hand, never on GitHub Actions.

The archive is the database built by tools/build.py of the private repository boatrace-archive.
  python scripts/fit_boat_long.py ARCHIVE.sqlite WORK entry   --first 2020-01-01 --stop 2025-04-01
  python scripts/fit_boat_long.py ARCHIVE.sqlite WORK inputs  --first 2016-01-01
  python scripts/fit_boat_long.py ARCHIVE.sqlite WORK fit     --first 2016-01-01 --stop 2026-11-07 --output MODEL.json.gz
  python scripts/fit_boat_long.py ARCHIVE.sqlite WORK predict --first 2026-11-07 --model MODEL.json.gz --output FORECASTS.npz
Only races before --stop are used for fitting. With --half, `fit` uses a random half of the races from --first to --stop and
`predict` forecasts the other half: the forecasts that fit_boat_live.py learns from.
Inputs are computed year by year from the two years before, exactly as the site does it every day.
"""
import argparse
import gc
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
KIM = {"objective": "multiclass", "num_class": 4, "learning_rate": .05, "num_leaves": 31, "max_depth": 6,
       "min_child_samples": 400, "reg_lambda": 20.0, "colsample_bytree": .6, "subsample": .8, "subsample_freq": 1}
KIM_ROUNDS = 250
RECENCY_HALFLIFE = 1460.0  # 4-year exponential sample-weight half-life across 2016+ regime
TREE_CONFIGS = (
    ({"learning_rate": .065, "num_leaves": 63, "max_depth": 8, "min_child_samples": 450, "reg_lambda": 40.0,
      "colsample_bytree": .35, "subsample": .7, "subsample_freq": 1, "max_bin": 127}, 340, 0.55, 1),
    ({"learning_rate": .07, "num_leaves": 31, "max_depth": 6, "extra_trees": True, "min_child_samples": 500,
      "reg_lambda": 45.0, "colsample_bytree": .45, "subsample": .7, "subsample_freq": 1, "max_bin": 127}, 340, 0.45, 2),
)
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
        qrows = db.execute(query, span).fetchall()
        numbers = np.array([row[:2 + len(names)] for row in qrows], float)
        race, boat = np.searchsorted(ids, numbers[:, 0].astype(np.int64)), numbers[:, 1].astype(int) - 1
        ok = (race < len(ids)) & (ids[np.minimum(race, len(ids) - 1)] == numbers[:, 0].astype(np.int64))
        for k, name in enumerate(names):
            out[name] = np.full((len(ids), 6), np.nan)
            out[name][race[ok], boat[ok]] = numbers[ok, 2 + k]
        if text:
            out[text] = np.full((len(ids), 6), "", dtype="<U16")
            out[text][race[ok], boat[ok]] = np.array([row[-1] or "" for row in qrows])[ok]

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

    # 37 columns matching boat_long.site_races(): reg, term, sex, win, avg_st, ability, branch_id, entries(6), p1(6), p2(6), p3(6), st(6).
    rec_rows = db.execute("""SELECT r.reg, r.year * 2 + r.half, r.sex, r.win_rate, r.average_start, r.ability, r.branch,
        c.entries, c.p1, c.p2, c.p3, c.average_start
        FROM racers r JOIN racer_courses c USING (file, reg) ORDER BY 1, 2, c.course""").fetchall()
    n_rec = len(rec_rows) // 6
    recs = np.zeros((n_rec, 37), dtype=float)
    for i in range(n_rec):
        r0 = rec_rows[i * 6]
        recs[i, :7] = (r0[0], r0[1], r0[2] or 0, (r0[3] or 0) / 100.0, (r0[4] or 0) / 100.0,
                       (r0[5] or 0) / 100.0, L.BRANCH_TO_ID.get(r0[6] or "", 0))
        for c in range(6):
            rc = rec_rows[i * 6 + c]
            recs[i, 7 + c] = rc[7] or 0
            recs[i, 13 + c] = rc[8] or 0
            recs[i, 19 + c] = rc[9] or 0
            recs[i, 25 + c] = rc[10] or 0
            recs[i, 31 + c] = (rc[11] or 0) / 100.0
    out["records"] = recs
    db.close()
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
    num_iter = getattr(found, "best_iteration", 0) or None
    out = []
    for line in found.model_to_string(num_iteration=num_iter).split("\nend of trees")[0].split("\n"):
        name, _, value = line.partition("=")
        if name == "leaf_value":
            line = f"{name}=" + " ".join(f"{float(v):.6g}" for v in value.split())
        if name not in ("split_gain", "leaf_weight", "leaf_count", "internal_value", "internal_weight", "internal_count", "tree_sizes"):
            out.append(line)
    return "\n".join(out) + "\nend of trees\n"


# --- Inputs, year by year -----------------------------------------------------------------------------------------------


def inputs_part(job):
    path, begin, end, trees, file = job
    if Path(file).exists():
        return file, 0
    r, rows = year_of((path, begin, end))
    values, lanes, chance = L.inputs(r, rows, lgb.Booster(model_file=trees))
    method_code = np.array([L.METHOD_CODE.get(str(m), -1) for m in r.method[rows]], dtype=np.int8)
    np.savez(file, x=np.stack(list(values.values()), 2), names=np.array(list(values)), id=r.id[rows],
             lanes=lanes, chance=chance, order=r.order[rows], regular=r.regular[rows],
             real=r.lane[rows], whole=r.whole[rows], method_code=method_code, exhibition=r.exhibition[rows])
    return file, len(rows)


def fitted_half(ids):
    """Marks the races that `fit --half` uses, given all regular races from --first to --stop in order."""
    return np.random.default_rng(20261230).random(len(ids)) < .5


def load_inputs(work, first, last, regular=True):
    """The races of some years: inputs, finishing order, id and kimarite code."""
    parts, names = [], None
    for begin, _ in years(first, last):
        z = np.load(work / f"inputs_{begin // 10000}.npz")
        day = z["id"] // 10000
        keep = np.flatnonzero((day >= first) & (day <= last) & (z["regular"] | (not regular)))
        if not len(keep):
            continue
        znames = z["names"].tolist()
        if names is None:
            names = znames
        zx = z["x"][keep]
        if znames != names:
            idx = [znames.index(c) for c in names]
            zx = zx[:, :, idx]
        parts.append((zx, z["lanes"][keep], z["chance"][keep],
                      np.where(z["regular"][keep, None], z["order"][keep], -1), z["id"][keep], z["method_code"][keep]))
    x, lanes, chance, order, ids, method_code = (np.concatenate(v) for v in zip(*parts))
    return L.Field(names, x, lanes, chance), order, ids, method_code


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


def fit_trees(data, size, cfg, rounds, seed, threads, row_weights=None):
    """Trees on top of the linear start: weighted softmax over the `size` boats left in a race."""

    def objective(z, dt):
        p = softmax(z.reshape(-1, size), axis=1)
        g = (p - dt.get_label().reshape(-1, size)).ravel()
        h = np.maximum(1e-4, p * (1 - p)).ravel()
        if row_weights is not None:
            g, h = g * row_weights, h * row_weights
        return g, h

    return lgb.train({**COMMON, **cfg, "seed": seed, "num_threads": threads, "objective": objective}, data, rounds)


def fit(work, first, last, stop, entry_trees, threads, ckpt_dir=None, max_sec=None, prep_bins=False, half=False):
    """Fit v2 long-run model with optional per-stage checkpointing & binary dataset reuse."""
    ckpt = Path(ckpt_dir) if ckpt_dir else None
    if ckpt:
        ckpt.mkdir(parents=True, exist_ok=True)
    need_stages = []
    if ckpt:
        for k in range(3):
            need_k = [mi for mi in range(len(TREE_CONFIGS)) if not (ckpt / f"s{k}_m{mi}.txt").exists()]
            if need_k:
                need_stages.append((k, need_k))
    else:
        need_stages = [(k, list(range(len(TREE_CONFIGS)))) for k in range(3)]

    bins_ready = (ckpt is not None and not prep_bins and bool(need_stages)
                  and (ckpt / "meta.json").exists() and (ckpt / "linear.npz").exists() and (ckpt / "kim.txt").exists()
                  and all((ckpt / f"ds_stage{k}.bin").exists() and (ckpt / f"init_stage{k}.npy").exists()
                          for k, _ in need_stages))
    all_done = (ckpt is not None and not need_stages and (ckpt / "meta.json").exists()
                and (ckpt / "linear.npz").exists() and (ckpt / "kim.txt").exists())

    if bins_ready:
        trained = 0
        for k, need_k in need_stages:
            size = 6 - k
            init_path = ckpt / f"init_stage{k}.npy"
            w_path = ckpt / f"w_stage{k}.npy"
            init_flat = np.load(init_path)
            w_flat = np.load(w_path) if w_path.exists() else None
            for mi in need_k:
                if max_sec and trained > 0 and (time.time() - STARTED) > max_sec:
                    say(f"PAUSED_NEEDS_RESUME before stage {k + 1} model {mi}")
                    return None
                cfg, rounds, _, seed = TREE_CONFIGS[mi]
                ds_params = {**COMMON, **cfg, "seed": seed, "num_threads": threads}
                data = lgb.Dataset(str(ckpt / f"ds_stage{k}.bin"), params=ds_params, free_raw_data=True).construct()
                data.set_init_score(init_flat)
                assert data.get_init_score() is not None and len(data.get_init_score()) == len(init_flat)
                bst = fit_trees(data, size, cfg, rounds, seed, threads, w_flat)
                (ckpt / f"s{k}_m{mi}.txt").write_text(slim(bst))
                del data, bst
                gc.collect()
                trained += 1
                say(f"place {k + 1} model {mi} fitted (from bin)")
            if all((ckpt / f"s{k}_m{m}.txt").exists() for m in range(len(TREE_CONFIGS))):
                (ckpt / f"ds_stage{k}.bin").unlink(missing_ok=True)
                init_path.unlink(missing_ok=True)
                w_path.unlink(missing_ok=True)
        all_done = all((ckpt / f"s{k}_m{m}.txt").exists() for k in range(3) for m in range(len(TREE_CONFIGS)))
        if not all_done:
            say("PAUSED_NEEDS_RESUME")
            return None

    if not all_done:
        field, order, ids, method_code = load_inputs(work, first, last)
        use = ids // 10000 < stop
        if half:
            use = np.flatnonzero(use)[fitted_half(ids[use])]
        field, order, ids, method_code = field.some(use), order[use], ids[use], method_code[use]
        day = ids // 10000
        say(f"{field.n:,} races")
        meta = {"trained_from": int(day.min()), "trained_to": int(day.max()), "races": int(field.n), "inputs": field.names}
        if ckpt:
            (ckpt / "meta.json").write_text(json.dumps(meta))

        if ckpt and (ckpt / "kim.txt").exists() and (ckpt / "tr_kim.npy").exists():
            kim_text, tr_kim = (ckpt / "kim.txt").read_text(), np.load(ckpt / "tr_kim.npy")
        else:
            valid = (method_code >= 0) & (method_code <= 3)
            xk = L.kim_inputs(field, field.lane)
            kim_ds = lgb.Dataset(xk[valid], label=method_code[valid].astype(np.int32), free_raw_data=True)
            kim_bst = lgb.train({**COMMON, **KIM, "seed": 7, "num_threads": threads}, kim_ds, KIM_ROUNDS)
            kim_text = slim(kim_bst)
            tr_kim = lgb.Booster(model_str=kim_text).predict(xk, num_threads=threads).astype(np.float32)
            del kim_ds, kim_bst, xk
            if ckpt:
                (ckpt / "kim.txt").write_text(kim_text)
                np.save(ckpt / "tr_kim.npy", tr_kim)
            say("kimarite model fitted")

        if ckpt and (ckpt / "linear.npz").exists():
            lz = np.load(ckpt / "linear.npz")
            spread, weights = lz["spread"], [lz["w0"], lz["w1"], lz["w2"]]
            gaps, _ = field.gaps(spread)
        else:
            gaps, spread = field.gaps()
            few = np.arange(0, field.n, max(1, field.n // 100000))
            weights = [fit_linear(gaps[few], field.lane[few], order[few, 0], by_course=True)]
            for k in (1, 2):
                placed = [order[few, i] for i in range(k)]
                left_f = np.ones((len(few), 6), bool)
                for p in placed:
                    left_f[np.arange(len(few)), p] = False
                weights.append(fit_linear(gaps[few], field.lane[few], order[few, k], left_f, L.course_pairs(field.lane[few], placed)))
            if ckpt:
                np.savez(ckpt / "linear.npz", spread=spread, w0=weights[0], w1=weights[1], w2=weights[2])
            say("linear starts fitted")

        tr_days = L.day_number(day).astype(np.float64)
        race_w = np.power(0.5, (tr_days.max() - tr_days) / RECENCY_HALFLIFE)
        race_w = (race_w / race_w.mean()).astype(np.float32)

        power = L.linear(weights[0], gaps, field.lane)
        rows = L.with_rivals(field, power)
        trained = 0
        trees_mem = [[None] * len(TREE_CONFIGS) for _ in range(3)]

        for k, need_k in need_stages:
            if ckpt and prep_bins and (ckpt / f"ds_stage{k}.bin").exists() and (ckpt / f"init_stage{k}.npy").exists():
                say(f"skip existing ds_stage{k}.bin")
                continue
            if max_sec and (prep_bins or trained > 0) and (time.time() - STARTED) > max_sec:
                say(f"PAUSED_NEEDS_RESUME before stage {k + 1}")
                return None
            size = 6 - k
            placed = [order[:, i] for i in range(k)]
            if k:
                pairs = L.course_pairs(field.lane, placed)
                start = L.linear(weights[k], gaps, field.lane, pairs)
                del pairs
                seen, left = L.after(field, rows, power, placed, kim_probs=tr_kim)
            else:
                seen, left, start = rows, np.ones((field.n, 6), bool), power
            chosen = np.arange(6)[None] == order[:, k][:, None]
            seen_flat = seen[left]
            label_flat = chosen[left].astype(np.float32)
            init_flat = start[left].astype(np.float64)
            w_flat = np.repeat(race_w, size)
            del seen
            if k == 2:
                rows = None
            gc.collect()

            if ckpt and prep_bins:
                cfg0 = TREE_CONFIGS[0][0]
                ds_params = {**COMMON, **cfg0, "num_threads": threads}
                data = lgb.Dataset(seen_flat, label=label_flat, init_score=init_flat,
                                   params=ds_params, free_raw_data=True).construct()
                data.save_binary(str(ckpt / f"ds_stage{k}.bin"))
                np.save(ckpt / f"init_stage{k}.npy", init_flat)
                np.save(ckpt / f"w_stage{k}.npy", w_flat)
                del data, seen_flat, label_flat, init_flat
                gc.collect()
                say(f"saved ds_stage{k}.bin + init_stage{k}.npy")
                continue

            for mi in need_k:
                if max_sec and trained > 0 and (time.time() - STARTED) > max_sec:
                    say(f"PAUSED_NEEDS_RESUME before stage {k + 1} model {mi}")
                    return None
                cfg, rounds, _, seed = TREE_CONFIGS[mi]
                ds_params = {**COMMON, **cfg, "seed": seed, "num_threads": threads}
                data = lgb.Dataset(seen_flat, label=label_flat, init_score=init_flat,
                                   params=ds_params, free_raw_data=True).construct()
                text = slim(fit_trees(data, size, cfg, rounds, seed, threads, w_flat))
                if ckpt:
                    (ckpt / f"s{k}_m{mi}.txt").write_text(text)
                else:
                    trees_mem[k][mi] = text
                del data
                gc.collect()
                trained += 1
                say(f"place {k + 1} model {mi} fitted")
            del seen_flat, label_flat, init_flat
            gc.collect()

        if ckpt and prep_bins:
            say("PREP_BINS_DONE")
            return None
        if ckpt:
            meta = json.loads((ckpt / "meta.json").read_text())
            lz = np.load(ckpt / "linear.npz")
            spread, weights = lz["spread"], [lz["w0"], lz["w1"], lz["w2"]]
            kim_text = (ckpt / "kim.txt").read_text()
            trees = [[(ckpt / f"s{k}_m{mi}.txt").read_text() for mi in range(len(TREE_CONFIGS))] for k in range(3)]
        else:
            trees = trees_mem
    else:
        meta = json.loads((ckpt / "meta.json").read_text())
        lz = np.load(ckpt / "linear.npz")
        spread, weights = lz["spread"], [lz["w0"], lz["w1"], lz["w2"]]
        kim_text = (ckpt / "kim.txt").read_text()
        trees = [[(ckpt / f"s{k}_m{mi}.txt").read_text() for mi in range(len(TREE_CONFIGS))] for k in range(3)]

    saved = {
        "version": 2, "trained_from": meta["trained_from"], "trained_to": meta["trained_to"], "races": meta["races"],
        "window": L.WINDOW, "inputs": meta["inputs"], "spread": [round(float(v), 7) for v in spread],
        "weights": [[round(float(v), 7) for v in w] for w in weights], "entry_trees": entry_trees,
        "kim_trees": kim_text, "stage_weights": [w for _, _, w, _ in TREE_CONFIGS], "trees": trees,
    }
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
    parser.add_argument("--ckpt", help="checkpoint directory for resumable fit")
    parser.add_argument("--max-sec", type=float, help="pause cleanly after this many seconds during fit")
    parser.add_argument("--prep-bins", action="store_true", help="only prepare LightGBM binary datasets in --ckpt")
    parser.add_argument("--half", action="store_true", help="fit on a random half of the races, predict the other half")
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
        saved = fit(args.work, args.first, end, args.stop, Path(trees).read_text(), args.threads,
                    ckpt_dir=args.ckpt, max_sec=args.max_sec, prep_bins=args.prep_bins, half=args.half)
        if saved is None:
            return
        raw = gzip.compress(json.dumps(saved, separators=(",", ":")).encode(), mtime=0)
        Path(args.output or L.MODEL).write_bytes(raw)
        say(f"model {saved['id']}: {len(raw) / 1e6:.2f} MB")
    else:
        saved = L.read_model(args.model or L.MODEL)
        field, order, ids, _ = load_inputs(args.work, args.first, end, regular=args.half)
        use = np.flatnonzero(ids // 10000 < args.stop)
        if args.half:
            use = use[~fitted_half(ids[use])]
        use = use[::args.every]
        field = field.some(use)
        if field.names != saved["inputs"]:
            field = L.Field(saved["inputs"], field.values[:, :, [field.names.index(name) for name in saved["inputs"]]],
                            field.lanes, field.chance)
        found = L.Forecast(saved).tickets(field)
        hit = (ORDERS[None] == order[use][:, None]).all(2)
        known = hit.any(1)
        ahead = (found[known] > found[hit][:, None]).sum(1)
        say(f"{known.sum():,} races, loss {-found[hit].mean():.5f}, among the first 15 {(ahead < 15).mean():.4f}")
        np.savez(args.output, id=ids[use], L=found.astype(np.float32), order=order[use], exh=L.usual_exhibition(field))


if __name__ == "__main__":
    main()
