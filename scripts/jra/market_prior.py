"""Learn how the public rated past fields and score upcoming runners before looking at any of their odds.

The teacher is the market of past races, rebuilt from the official popularity ranks and payouts. The student sees
only results of earlier days, so a card never uses its own odds or popularity here. The page mixes the score with
the odds published so far (jra/market-blend.mjs). TURFRATE v3 itself is not changed by this file.
Method, sources and test results: docs/turfrate-market.md
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import sqlite3
import time
from collections import defaultdict
from datetime import date
from itertools import groupby
from pathlib import Path

import lightgbm as lgb
import numpy as np

import train_jra as jra

# ---------- Teacher: win shares of a past market ----------
# [1, field / 10] @ CURVE are the mean coefficients of [1, ln(rank), 10 * rank / field] in ln(win share).
# Fitted on the final win odds of 158 races of 2026-12-05..20. evaluate_market.py refits these and the weights below.
CURVE = np.array([[-0.03799105781, 0.31273925527, -0.46472949405], [-0.59429539861, -0.34352241836, 0.02653819597]])
SPREAD = np.array([[0.07396068943, -0.11597136866, 0.01304293472],
                   [-0.11597136866, 0.40306341576, -0.09285786719],
                   [0.01304293472, -0.09285786719, 0.02721830809]])
RESIDUAL = 0.05667939414
# Error and bias in ln(share) of the first three when solved from the win, exacta and trifecta payouts.
NOISE = (.02, .33, .5)
SHIFT = (.011, .028, .186)

# ---------- Student ----------
RATING_WINDOW = 480
# half-life in days, shrinkage of (horse, jockey, trainer, horse on surface)
RATINGS = {"margin": (200, (1.2, 12.0, 15.0, 2.5)), "public": (150, (.8, 10.0, 12.0, 2.0))}
WARM_UP_DAYS = 49  # the first weeks of the history only fill the state
RUN_FIELDS = ("fin_pct", "margin", "l3_rel", "cspeed", "mspeed", "c1_pct", "c4_pct", "grade_ord", "pop_sc")
BASE = [i for i in range(100) if not 59 <= i <= 62 and i != 99]  # v3 features without race-day body weight
EXTRA = [f"{kind}_{part}" for kind in ("m", "p") for part in ("h", "j", "t", "s", "all")] + ["wh", "ws"] + [
    f"r{k}_{name}" for k in range(4)
    for name in ("fin", "mg", "l3", "cs", "ms", "c1", "c4", "go", "pop", "day", "dd", "sf", "pz")
] + ["best_cs", "best_mg", "best_pop", "same_dist_cs", "prev_j_p", "j_up", "n_runs", "wins", "t3",
     "tr_deb", "si_deb", "si_s", "jt", "has_sire"]
RANKED = [EXTRA.index(x) for x in ("m_h", "m_all", "p_h", "p_j", "p_all", "r0_mg", "r0_cs", "r0_pop",
                                   "best_cs", "best_mg", "best_pop")]
RANKED.sort()
PARAMS = {
    "learning_rate": .05, "num_leaves": 31, "min_child_samples": 60, "min_sum_hessian_in_leaf": 1.0,
    "feature_fraction": .35, "lambda_l2": 2.0, "max_bin": 127, "seed": 7, "metric": "None",
    "deterministic": True, "force_col_wise": True, "num_threads": 1, "verbose": -1,
}
GRADIENT_SCALE = 12.0
TABLE = """CREATE TABLE IF NOT EXISTS market_model (
    id INTEGER PRIMARY KEY CHECK (id = 1), code TEXT NOT NULL, trained_to TEXT NOT NULL,
    races INTEGER NOT NULL, model BLOB NOT NULL)"""

# ---------- Mixing with odds: keep in step with jra/market-blend.mjs ----------
LOG_SHARE = (.875, -.086)  # weight of ln(market share) = a + b * ln(minutes to the start / 60)
SCORE = (.411, .131)
SCORE_ALONE = 1.08


def known_shares(numbers, payouts):
    """Win shares of the first three, solved from the win, exacta and trifecta payouts (returns .80/.75/.725)."""
    at = {u: i for i, u in enumerate(numbers)}
    first = lambda kind: payouts[kind][0]
    out = {}
    try:
        win, exacta, tri = (first(k) for k in ("単勝", "馬単", "3連単"))
        i1 = at[int(win["c"])]
        p1 = out[i1] = .80 * 100 / win["p"]
        a, b = (at[int(x)] for x in exacta["c"].replace("→", "-").split("-"))
        if a != i1:
            return out
        p12 = .75 * 100 / exacta["p"]
        out[b] = min(p12 / p1 * (1 - p1), .9)
        x, y, z = (at[int(v)] for v in tri["c"].replace("→", "-").split("-"))
        if (x, y) == (a, b):
            out[z] = min(.725 * 100 / tri["p"] / p12 * max(1 - p1 - out[b], .02), .9)
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
        pass
    return out


def win_shares(numbers, popularity, order, payouts):
    """Estimate the final win-pool shares of a finished race. A more popular horse never gets a smaller share."""
    n = len(numbers)
    rank = np.array([p if p is not None else n for p in popularity], float)
    X = np.stack([np.ones(n), np.log(rank), 10 * rank / n], 1)
    share = X @ (np.array([1, n / 10]) @ CURVE)
    known = known_shares(numbers, payouts)
    places = [(place, i) for place, i in enumerate(order) if i in known]
    if places:
        near = np.exp(-np.abs(rank[:, None] - rank) / 1.5)
        cov = X @ SPREAD @ X.T + RESIDUAL * (.4 * np.eye(n) + .6 * near)
        idx = [i for _, i in places]
        seen = np.array([math.log(max(known[i], 1e-5)) - SHIFT[place] for place, i in places])
        noise = np.diag([NOISE[place] ** 2 for place, _ in places])
        share = share + cov[:, idx] @ np.linalg.solve(cov[np.ix_(idx, idx)] + noise, seen - share[idx])
    by_rank = np.argsort(rank, kind="stable")
    v = share[by_rank]
    share[by_rank] = (np.minimum.accumulate(v) + np.maximum.accumulate(v[::-1])[::-1]) / 2
    return softmax(share)


def softmax(z):
    e = np.exp(z - np.max(z))
    return e / e.sum()


def public_strength(popularity):
    n = len(popularity)
    p = np.array([q if q is not None else n for q in popularity], float)
    v = -1.1 * np.log(p) - .09 * p
    return v - v.mean()


class Ratings:
    """Ability of horse, jockey, trainer and horse-on-surface, solved together so that opponents are allowed for."""

    def __init__(self, races):
        self.ids = [{} for _ in range(4)]
        rows, days, race_no = [], [], []
        target = {"margin": [], "public": []}
        for r, (race, entries) in enumerate(races):
            day = date.fromisoformat(race["race_date"]).toordinal()
            scale = math.sqrt(1600 / (race["distance"] or 1600))
            lost = np.array([min(e["margin_sec"], 4.0) if e["margin_sec"] is not None else 4.0 for e in entries])
            beaten = -np.sqrt(lost * scale + .05)
            target["margin"].extend((beaten - beaten.mean()) / .45)
            target["public"].extend(public_strength([e["pop"] for e in entries]))
            for i, e in enumerate(entries):
                keys = self.keys(e, race["surface"], f"?{r}-{i}")
                rows.append([ids.setdefault(key, len(ids)) for ids, key in zip(self.ids, keys)])
                days.append(day)
                race_no.append(r)
        self.rows = np.array(rows, int).reshape(-1, 4)
        self.days, self.race_no, self.n_races = np.array(days), np.array(race_no, int), len(races)
        self.target = {k: np.array(v) for k, v in target.items()}
        self.value = {k: [np.zeros(len(ids)) for ids in self.ids] for k in RATINGS}
        self.weight = None

    @staticmethod
    def keys(entry, surface, unknown=None):
        horse = entry["horse_id"] or unknown
        return horse, entry["jockey_id"] or "?", entry["trainer_id"] or "?", (horse, jra.SURF_MAP.get(surface, 0))

    def solve(self, day):
        """Backfitting on results before `day`. Later calls continue from the previous day's solution."""
        steps = 12 if self.weight is not None else 300
        use = (self.days < day) & (self.days >= day - RATING_WINDOW)
        race_no, rows = self.race_no[use], self.rows[use].T
        runners = np.maximum(np.bincount(race_no, minlength=self.n_races), 1)
        for kind, (half_life, shrink) in RATINGS.items():
            w = .5 ** ((day - self.days[use]) / half_life)
            y = self.target[kind][use]
            value = self.value[kind]
            total = [np.bincount(r, w, len(v)) for r, v in zip(rows, value)]
            for _ in range(steps):
                parts = [v[r] for v, r in zip(value, rows)]
                field = np.bincount(race_no, sum(parts) - y, self.n_races) / runners
                goal = y + field[race_no]
                for k in range(4):
                    rest = sum(parts[m] for m in range(4) if m != k)
                    value[k] = np.bincount(rows[k], w * (goal - rest), len(value[k])) / (total[k] + shrink[k])
                    parts[k] = value[k][rows[k]]
            if kind == "margin":
                self.weight = total

    def of(self, kind, part, key):
        i = self.ids[part].get(key)
        return 0.0 if i is None else float(self.value[kind][part][i])

    def runs(self, part, key):
        i = self.ids[part].get(key)
        return 0.0 if i is None else float(self.weight[part][i])


class PublicHistory:
    """How popular the runners of a stable, sire or jockey-trainer pair have been."""

    def __init__(self):
        self.debut_trainer, self.debut_sire, self.sire, self.pair = (defaultdict(lambda: [0.0, 0.0]) for _ in range(4))

    @staticmethod
    def mean(table, key, prior):
        n, total = table.get(key, (0.0, 0.0))
        return total / (n + prior)

    def update(self, race, entries, known_horses):
        surface = jra.SURF_MAP.get(race["surface"], 0)
        for e, v in zip(entries, public_strength([e["pop"] for e in entries])):
            cells = [self.sire[(e["sire_name"], surface)], self.pair[(e["jockey_id"], e["trainer_id"])]]
            if not known_horses.get(e["horse_id"]):
                cells += [self.debut_trainer[e["trainer_id"]], self.debut_sire[e["sire_name"]]]
            for cell in cells:
                cell[0] += 1
                cell[1] += v


def extra_features(race, entries, day, state, ratings, public):
    surface = jra.SURF_MAP.get(race["surface"], 0)
    dist = race["distance"] or 1600
    nan = math.nan
    out = []
    for e in entries:
        keys = ratings.keys(e, race["surface"])
        row = []
        for kind in ("margin", "public"):
            parts = [ratings.of(kind, k, key) for k, key in enumerate(keys)]
            row += [*parts, sum(parts)]
        row += [ratings.runs(0, keys[0]), ratings.runs(3, keys[3])]
        horse = state.horse.get(e["horse_id"])
        runs = horse["runs"][::-1] if horse else []
        for k in range(4):
            run = runs[k] if k < len(runs) else None
            if run is None:
                row += [nan] * 13
                continue
            row += [run[f] if run[f] is not None else nan for f in RUN_FIELDS]
            row += [day - run["day"], dist - run["dist"], float(run["surf"] == surface),
                    run["log_prize"] if run["log_prize"] is not None else nan]
        best = lambda field: max((r[field] for r in runs if r[field] is not None), default=nan)
        row += [best("cspeed"), best("margin"), best("pop_sc")]
        row.append(max((r["cspeed"] for r in runs if r["cspeed"] is not None and r["surf"] == surface
                        and abs(r["dist"] - dist) <= 200), default=nan))
        last = runs[0]["jid"] if runs else None
        before = ratings.of("public", 1, last) if last in ratings.ids[1] else nan
        row += [before, ratings.of("public", 1, keys[1]) - before if runs else 0.0]
        row += [horse["n"], horse["w"], horse["t3"]] if horse else [0.0] * 3
        row += [public.mean(public.debut_trainer, e["trainer_id"], 6), public.mean(public.debut_sire, e["sire_name"], 10),
                public.mean(public.sire, (e["sire_name"], surface), 25),
                public.mean(public.pair, (e["jockey_id"], e["trainer_id"]), 8), float(bool(e["sire_name"]))]
        out.append(row)
    return np.array(out, float)


def base_features(race, entries, day, state):
    """The same inputs as the pre-weight mode of v3, without the longer records that only live cards carry."""
    surface = jra.SURF_MAP.get(race["surface"], 0)
    dist = race["distance"] or 1600
    grade = jra.GRADE_MAP.get(race["grade"], 2)
    gate, style = state.get_course_biases(race["jyo"], surface, jra.dist_band(dist))
    context = [surface, dist, jra.COND_MAP.get(race["track_cond"], 0), grade, *gate, *style,
               round(jra.log_prize_val(race.get("prize1"), grade), 5), float("ハンデ" in (race.get("weight_cond") or ""))]
    snaps = [state.snapshot_horse({**e, "jockey_name": ""}, day, race["jyo"], surface, dist, grade,
                                  direction=race.get("direction") or "") for e in entries]
    rows = [[int(e["umaban"]), int(e["waku"] or 0), jra.SEX_MAP.get(e["sex"], 0), int(e["age"] or 4),
             float(e["weight_carried"]) if e["weight_carried"] is not None else 56.0, int(e["allowance"] or 0),
             int(e["blinker"] or 0), int(e.get("stable") == "栗東"), None, None] for e in entries]
    X = jra.build_race_features(context, rows, snaps, live_weight=False)[:, BASE]
    return X, [*context[:4], len(rows), float(np.median([r[3] for r in rows]))]


def centred(X):
    seen = np.isfinite(X)
    mean = np.where(seen, X, 0).sum(0) / np.maximum(seen.sum(0), 1)
    return X - np.where(seen.any(0), mean, np.nan)


def field_ranks(X):
    order = np.argsort(-np.nan_to_num(X, nan=-9), 0, kind="stable")
    return np.argsort(order, 0, kind="stable") / max(1, len(X) - 1)


def replay(races, cards=(), past=True):
    """Yield (race, entries, X) for past races and cards. Each day sees only the results of earlier days."""
    ratings, state, public = Ratings(races), jra.WalkForwardState(), PublicHistory()
    start = date.fromisoformat(races[0][0]["race_date"]).toordinal() + WARM_UP_DAYS
    results = {day: list(rows) for day, rows in groupby(races, key=lambda x: x[0]["race_date"])}
    waiting = defaultdict(list)
    for race, entries in cards:
        waiting[race["race_date"]].append((race, entries))
    for day in sorted(results.keys() | waiting.keys()):
        ordinal = date.fromisoformat(day).toordinal()
        wanted = waiting.get(day, []) + (results.get(day, []) if past and ordinal >= start else [])
        if wanted:
            ratings.solve(ordinal)
        for race, entries in wanted:
            base, context = base_features(race, entries, ordinal, state)
            extra = extra_features(race, entries, ordinal, state, ratings, public)
            X = np.concatenate([base, centred(base), extra, centred(extra), field_ranks(extra[:, RANKED]),
                                np.tile(context, (len(base), 1))], 1)
            yield race, entries, X.astype(np.float32)
        for race, entries in results.get(day, []):
            public.update(race, entries, state.horse)
            state.update_race(race, entries, ordinal)


def teacher(race, entries):
    placed = sorted((e["finish"], i) for i, e in enumerate(entries) if e["finish"] is not None and e["finish"] <= 3)
    if [f for f, _ in placed] != [1, 2, 3]:  # dead heats have no single trifecta to read
        return None
    payouts = json.loads(race["payload"])["payouts"]
    return win_shares([e["umaban"] for e in entries], [e["pop"] for e in entries], [i for _, i in placed], payouts)


def fit(samples):
    """Boosted trees whose field softmax follows the teacher. The number of trees comes from the latest 15%."""
    ends = np.cumsum([0] + [len(q) for _, q in samples])
    X, q = np.vstack([x for x, _ in samples]), np.concatenate([q for _, q in samples])

    def shares(z, bounds):
        top = np.maximum.reduceat(z, bounds[:-1])
        e = np.exp(z - np.repeat(top, np.diff(bounds)))
        return e / np.repeat(np.add.reduceat(e, bounds[:-1]), np.diff(bounds))

    def train(rounds, first, last, stop=None):
        bounds = ends[first:last + 1] - ends[first]
        a, b = ends[first], ends[last]

        def objective(z, _):
            p = shares(z, bounds)
            return (p - q[a:b]) * GRADIENT_SCALE, np.maximum(p * (1 - p), 1e-3) * GRADIENT_SCALE

        params = {**PARAMS, "objective": objective}
        if stop is None:
            return lgb.train(params, lgb.Dataset(X[a:b], q[a:b]), rounds)
        held = ends[stop:] - ends[stop]
        c = ends[stop]

        def loss(z, _):
            return "ce", -float(np.sum(q[c:] * np.log(np.maximum(shares(z, held), 1e-12)))) / (len(held) - 1), False

        return lgb.train(params, lgb.Dataset(X[a:b], q[a:b]), rounds, [lgb.Dataset(X[c:], q[c:])], feval=loss,
                         callbacks=[lgb.early_stopping(50, verbose=False)])

    n = len(samples)
    cut = int(n * .85)
    rounds = train(1500, 0, cut, stop=cut).best_iteration
    return train(max(20, int(rounds * 1.1)), 0, n)


def code_version():
    here = Path(__file__).resolve()
    digest = hashlib.sha256()
    for path in (here, here.with_name("train_jra.py")):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def train(db_path):
    """Fit on every finished race with a readable market. Returns the model as text and the number of races used."""
    samples = []
    for race, entries, X in replay(jra.load_races_from_db(db_path, include_nonfinish=True)):
        q = teacher(race, entries)
        if q is not None:
            samples.append((X, q))
    return fit(samples).model_to_string(), len(samples)


def current_model(db_path):
    """The stored model, refitted once when results were added or the code changed."""
    with sqlite3.connect(db_path) as db:
        db.execute(TABLE)
        row = db.execute("SELECT code, trained_to, races, model FROM market_model").fetchone()
        latest, races = db.execute("SELECT MAX(race_date), COUNT(*) FROM races").fetchone()
    db.close()
    now = (code_version(), latest, races)
    if not row or row[:3] != now:
        started = time.monotonic()
        text, used = train(db_path)
        row = (*now, gzip.compress(text.encode(), mtime=0))
        with sqlite3.connect(db_path) as db:
            db.execute("INSERT OR REPLACE INTO market_model VALUES (1, ?, ?, ?, ?)", row)
        db.close()
        print(f"Market score model fitted on {used} of {races} races to {latest} "
              f"({len(row[3]):,} bytes, {time.monotonic() - started:.0f}s).", flush=True)
    return {"trained_to": row[1], "text": gzip.decompress(row[3]).decode()}


def card_rows(day, venue, card):
    """A published racecard in the shape of the history tables. Odds, popularity and body weight are left out."""
    race = {"race_id": card["rid"], "race_date": day, "jyo": venue, "surface": card["surf"], "distance": card["dist"],
            "grade": card["grade"], "direction": card["dir"], "track_cond": card["cond"], "prize1": card["prize"],
            "weight_cond": card["wtc"]}
    names = {"umaban": "u", "waku": "w", "horse_id": "hid", "jockey_id": "jid", "trainer_id": "tid", "sex": "sex",
             "age": "age", "weight_carried": "wt", "allowance": "alw", "blinker": "blk", "stable": "st"}
    return race, [{**{name: h.get(key) for name, key in names.items()}, "sire_name": h.get("sire") or "",
                   "damsire_name": h.get("dsire") or ""} for h in card["horses"]]


def score(db_path, model, cards):
    """Centred score of each runner, one list per card. Every card must be later than the model's last race."""
    if any(race["race_date"] <= model["trained_to"] for race, _ in cards):
        raise ValueError("A card is not later than the training races")
    races = [r for r in jra.load_races_from_db(db_path, include_nonfinish=True)
             if r[0]["race_date"] <= model["trained_to"]]
    booster = lgb.Booster(model_str=model["text"])
    out = {}
    for race, _, X in replay(races, cards, past=False):
        z = booster.predict(X, num_threads=1)
        out[race["race_id"]] = z - z.mean()
    return [out[race["race_id"]] for race, _ in cards]


def keep_published(card, before):
    """Carry over the scores of the previous publication when the field is the same."""
    old = {(h["u"], h["hid"]): h["mk"] for h in (before or {}).get("horses", []) if "mk" in h}
    if not old or any((h["u"], h["hid"]) not in old for h in card["horses"]):
        return False
    card["mk_to"] = before["mk_to"]
    for h in card["horses"]:
        h["mk"] = old[h["u"], h["hid"]]
    return True


def attach(db_path, days, published):
    """Add `mk` to the runners. Days the model has learned from keep the score that was published before them."""
    cards = [(day, venue, card) for day, venues in days.items() for venue, races in venues.items() for card in races]
    kept = {card["rid"] for day, _, card in cards if keep_published(card, published.get((day, card["rid"])))}
    model = current_model(db_path)
    upcoming = [(card, card_rows(day, venue, card)) for day, venue, card in cards if day > model["trained_to"]]
    if upcoming:
        for (card, _), z in zip(upcoming, score(db_path, model, [rows for _, rows in upcoming])):
            card["mk_to"] = model["trained_to"]
            for h, v in zip(card["horses"], z):
                h["mk"] = round(float(v), 4)
    return len(upcoming), len(kept - {card["rid"] for card, _ in upcoming})


def blend(scores, shares=None, minutes=None):
    """Win probabilities from the score and, once there are odds, the market shares `minutes` before the start."""
    z = SCORE_ALONE * np.asarray(scores, float)
    if shares is not None:
        x = math.log(min(max(minutes, 5), 1440) / 60)
        z = (SCORE[0] + SCORE[1] * x) * np.asarray(scores, float) + \
            (LOG_SHARE[0] + LOG_SHARE[1] * x) * np.log(np.maximum(np.asarray(shares, float), 1e-6))
    return softmax(z)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--cards", type=Path, required=True, help="Racecard file (today_races.json) to add the scores to")
    args = parser.parse_args()
    data = json.loads(args.cards.read_bytes())
    scored, _ = attach(args.db, data["days"], {})
    args.cards.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"Scored {scored} cards.")


if __name__ == "__main__":
    main()
