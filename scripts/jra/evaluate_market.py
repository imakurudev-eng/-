"""Check the market forecast of docs/turfrate-market.md on past races and refit its constants.

score  Forecast four periods, each from earlier days only, next to TURFRATE v3 and the final popularity ranks.
blend  Refit the weights of odds and score on the win odds in past versions of the published racecards.
curve  Refit the step from popularity ranks to win shares on races whose final odds are in those versions.

    git fetch --shallow-since=2026-12-05 origin main
    python scripts/jra/evaluate_market.py score --db .work/jra_history.sqlite
"""
from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import subprocess
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from itertools import combinations, permutations
from pathlib import Path

import numpy as np
from scipy.optimize import minimize_scalar

import market_prior as mp
import train_jra as jra
from rank_jra import fit_rank_heads, race_rank_distribution

ROOT = Path(__file__).resolve().parents[2]
CARDS = "jra/data/today_races.json"
PERIODS = [("2026-04-01", "2026-05-31"), ("2026-06-01", "2026-07-31"),
           ("2026-08-01", "2026-09-21"), ("2026-09-22", "2026-12-20")]
POWERS = (.83, .71)  # second and third places, HEADS in jra/market-blend.mjs
TICKETS = {"ワイド": (1, 5), "馬連": (5, 10), "馬単": (10,), "3連複": (5, 10), "3連単": (15, 30)}
# TURFRATE v3 before the body weights: settings of the published model
V3_FIRST_DAY, V3_CALIBRATION = "2025-11-15", 45
V3_TREES = {"gamma": 0.0, "max_depth": 3, "num_leaves": 7, "lr": .035, "min_child": 130, "reg_lambda": 25.0,
            "max_rounds": 120, "max_alpha": 1.15}
V3_COLUMNS = [*range(59), *range(63, 99)]


# ---------- Races ----------
def market_samples(races):
    """Inputs, teacher, finishing order, popularity and payouts of each race with a clear first three."""
    out = []
    for race, entries, X in mp.replay(races):
        q = mp.teacher(race, entries)
        if q is None:
            continue
        finish = [e["finish"] if e["finish"] is not None else 99 for e in entries]
        out.append({"rid": race["race_id"], "date": race["race_date"], "X": X, "q": q,
                    "order": tuple(finish.index(place) for place in (1, 2, 3)),
                    "numbers": [e["umaban"] for e in entries], "pop": [e["pop"] or len(entries) for e in entries],
                    "payouts": json.loads(race["payload"])["payouts"]})
    return out


def v3_samples(races):
    state, out = jra.WalkForwardState(), {}
    for race, entries in jra.causal_races(races, state):
        surface, dist = jra.SURF_MAP.get(race["surface"], 0), race["distance"] or 1600
        grade, ordinal = jra.GRADE_MAP.get(race["grade"], 2), date.fromisoformat(race["race_date"]).toordinal()
        gate, style = state.get_course_biases(race["jyo"], surface, jra.dist_band(dist))
        context = [surface, dist, jra.COND_MAP.get(race["track_cond"], 0), grade, *gate, *style,
                   round(jra.log_prize_val(race.get("prize1"), grade), 5),
                   1.0 if "ハンデ" in (race.get("weight_cond") or "") else 0.0]
        snaps = [state.snapshot_horse(e, ordinal, race["jyo"], surface, dist, grade,
                                      direction=race.get("direction") or "") for e in entries]
        rows = [[int(e["umaban"]), int(e["waku"] or 0), jra.SEX_MAP.get(e["sex"], 0), int(e["age"] or 4),
                 float(e["weight_carried"]) if e["weight_carried"] is not None else 56.0, int(e["allowance"] or 0),
                 int(e["blinker"] or 0), int(e.get("stable") == "栗東"), None, None] for e in entries]
        out[race["race_id"]] = (jra.build_race_features(context, rows, snaps, live_weight=False),
                                np.array([s["h"][10] for s in snaps]))
    return out


# ---------- Forecasts of one period from earlier days ----------
def ticket_tensor(p):
    """Trifecta chances when second and third places follow the win chances to POWERS."""
    second, third = p ** POWERS[0], p ** POWERS[1]
    T = np.zeros((len(p),) * 3)
    for i, j, k in permutations(range(len(p)), 3):
        T[i, j, k] = (p[i] * second[j] / (second.sum() - second[i])
                      * third[k] / (third.sum() - third[i] - third[j]))
    return T


def hits(p, T, order):
    """Whether the n most likely tickets of each kind held a winning one."""
    first, top = np.argsort(-p, kind="stable"), sorted(order)
    exacta = T.sum(2)
    orders = sum(T.transpose(axes) for axes in permutations(range(3)))
    wide, quinella = orders.sum(2), exacta + exacta.T
    pairs = list(combinations(range(len(p)), 2))
    rank = lambda values, won: sum(v > won for v in values)
    place = {
        "馬連": rank((quinella[c] for c in pairs), quinella[tuple(sorted(order[:2]))]),
        "馬単": int((exacta > exacta[order[:2]]).sum()),
        "3連複": rank((orders[c] for c in combinations(range(len(p)), 3)), orders[tuple(top)]),
        "3連単": int((T > T[order]).sum()),
        "ワイド": min(rank((wide[c] for c in pairs), wide[c]) for c in combinations(top, 2)),
    }
    return {"LogLoss": -math.log(p[order[0]]), "1位": first[0] == order[0], "上位3頭に勝ち馬": order[0] in first[:3],
            "上位5頭に3着まで": set(order) <= set(first[:5]),
            **{f"{kind}{n}点": place[kind] < n for kind, counts in TICKETS.items() for n in counts}}


def popularity_hits(race):
    first, order = np.argsort(race["pop"], kind="stable"), race["order"]
    listed = lambda kind, n: any((x.get("pop") or 999) <= n for x in race["payouts"].get(kind) or [])
    return {"1位": first[0] == order[0], "上位3頭に勝ち馬": order[0] in first[:3], "上位5頭に3着まで": set(order) <= set(first[:5]),
            **{f"{kind}{n}点": listed(kind, n) for kind, counts in TICKETS.items() for n in counts}}


def v3_forecast(samples, features, start, end):
    """Train the published v3 procedure on the days before `start`. Returns win chances and trifecta tensors."""
    cut = (date.fromisoformat(start) - timedelta(days=V3_CALIBRATION)).isoformat()
    train = [s for s in samples if V3_FIRST_DAY <= s["date"] < cut]
    held = [s for s in samples if cut <= s["date"] < start]
    test = [s for s in samples if start <= s["date"] <= end]
    X = {name: [features[s["rid"]][0] for s in part] for name, part in (("train", train), ("held", held), ("test", test))}
    orders = lambda part: [list(s["order"]) for s in part]
    winners = lambda part: [s["order"][0] for s in part]
    w, _ = jra.fit_cond_logit(*jra._pack_variable_races(X["train"], winners(train)),
                              *jra._pack_variable_races(X["held"], winners(held)), feat_idx=V3_COLUMNS,
                              tr_orders=np.array(orders(train)), gamma_grid=(0.0, .35, .65))
    trees, _, scale = jra.fit_residual_softmax_gbdt(X["train"], orders(train), [x @ w for x in X["train"]],
                                                    X["held"], winners(held), [x @ w for x in X["held"]], V3_TREES)
    w = np.round(scale * w, 8)
    placed = lambda part, n: np.concatenate([np.isin(np.arange(len(s["q"])), s["order"][:n]).astype(float) for s in part])
    heads = [jra.fit_binary_logit(np.vstack(X["train"]), placed(train, n), np.vstack(X["held"]), placed(held, n))
             for n in (2, 3)]
    centre = lambda v: v - float(np.mean(v))

    def items(part, inputs):
        for s, x in zip(part, inputs):
            z = centre(x @ w + jra.eval_trees_batch(trees, x, feature_scale=jra.GBDT_FEATURE_SCALE))
            s2, s3 = (centre(b + x @ v) for b, v in heads)
            yield {"win_logits": z, "s2": s2, "s3": s3, "win": mp.softmax(z), "gate_pct": x[:, 0],
                   "run_style": features[s["rid"]][1], "order": list(s["order"]), "rid": s["rid"]}

    known = [*items(train, X["train"]), *items(held, X["held"])]
    ranks, _ = fit_rank_heads(known, np.arange(len(known)) >= len(train))
    out = {}
    for r in items(test, X["test"]):
        T = np.zeros((len(r["win"]),) * 3)
        for i, j, k, p in race_rank_distribution(r["win_logits"], r["s2"], r["s3"], r["win"], r["gate_pct"],
                                                 r["run_style"], ranks)["trifecta"]:
            T[i, j, k] = p
        out[r["rid"]] = (r["win"], T)
    return out


SHARED = {}  # read by the forked workers


def run_period(period):
    samples, features = SHARED["market"], SHARED["v3"]
    start, end = period
    booster = mp.fit([(s["X"], s["q"]) for s in samples if s["date"] < start])
    v3 = v3_forecast(samples, features, start, end)
    rows = []
    for s in samples:
        if start <= s["date"] <= end:
            z = booster.predict(s["X"], num_threads=1)
            p = mp.blend(z - z.mean())
            rows.append({"date": s["date"], "z": z - z.mean(), "order": s["order"],
                         "v3": hits(*v3[s["rid"]], s["order"]), "new": hits(p, ticket_tensor(p), s["order"]),
                         "popularity": popularity_hits(s)})
    print(f"{start}〜{end}: {len(rows)}R", flush=True)
    return rows


def evaluate_score(db, jobs):
    fork = multiprocessing.get_context("fork")
    races = jra.load_races_from_db(db, include_nonfinish=True)
    with ProcessPoolExecutor(2, mp_context=fork) as pool:
        market, v3 = pool.submit(market_samples, races), pool.submit(v3_samples, races)
        SHARED.update(market=market.result(), v3=v3.result())
    with ProcessPoolExecutor(jobs, mp_context=fork) as pool:
        rows = [row for part in pool.map(run_period, PERIODS) for row in part]

    # Races of one day share their going and their crowd, so whole days are resampled.
    days = sorted({r["date"] for r in rows})
    at = np.array([days.index(r["date"]) for r in rows])
    counts = np.bincount(at, minlength=len(days))
    draws = np.random.default_rng(1).multinomial(len(days), np.ones(len(days)) / len(days), 10_000)
    print(f"{len(rows)}R / {len(days)}日\n| | v3 | 新しい計算 | 差と95%区間 | 最終の人気順 |\n|---|---:|---:|---:|---:|")
    for name in rows[0]["new"]:
        old, new = (np.array([float(r[k][name]) for r in rows]) for k in ("v3", "new"))
        low, high = np.percentile(draws @ np.bincount(at, new - old, len(days)) / (draws @ counts), [2.5, 97.5])
        scale, digits, unit = (1, 4, "") if name == "LogLoss" else (100, 1, "%")
        show = lambda v, sign="": f"{scale * v:{sign}.{digits}f}"
        final = "" if name == "LogLoss" else show(np.mean([r["popularity"][name] for r in rows])) + unit
        print(f"| {name} | {show(old.mean())}{unit} | {show(new.mean())}{unit} | {show((new - old).mean(), '+')} "
              f"[{show(low, '+')}, {show(high, '+')}] | {final} |")

    # SCORE_ALONE and the two powers that would have fitted these races best
    loss = lambda k: np.mean([-math.log(mp.softmax(k * r["z"])[r["order"][0]]) for r in rows])
    best = minimize_scalar(loss, bounds=(.6, 1.6), method="bounded").x

    def place_loss(power, place):
        total = 0.0
        for r in rows:
            v = mp.softmax(mp.SCORE_ALONE * r["z"]) ** power
            total -= math.log(v[r["order"][place]] / (v.sum() - v[list(r["order"][:place])].sum()))
        return total / len(rows)

    second, third = (minimize_scalar(place_loss, args=(k,), bounds=(.3, 1.3), method="bounded").x for k in (1, 2))
    print(f"SCORE_ALONE {best:.3f}  2着のべき {second:.3f}  3着のべき {third:.3f}")


# ---------- Odds of past publications ----------
def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def published_odds(ref, since):
    """Win odds in every published version of the racecards: rid -> (final odds, [(minutes to the start, odds)])."""
    final, before, starts = {}, defaultdict(dict), {}
    for commit in git("log", "--format=%H", f"--since={since}T00:00:00+09:00", ref, "--", CARDS).decode().split():
        data = json.loads(git("show", f"{commit}:{CARDS}"))
        for day, venues in data["days"].items():
            for card in (card for races in venues.values() for card in races):
                rid, odds = card["rid"], {h["u"]: h["odds"] for h in card["horses"] if h.get("odds")}
                if card["time"]:  # newest version first; the very first versions had no time
                    starts.setdefault(rid, datetime.fromisoformat(f"{day}T{card['time']}+09:00"))
                if not odds or day < since or rid not in starts:
                    continue
                if card.get("result"):
                    final.setdefault(rid, odds)
                    continue
                stamp = card.get("odds_at") or card.get("fetched_at") or data["updated_at"]
                read = datetime.fromisoformat(stamp.replace(" JST", "+09:00").replace("Z", "+00:00"))
                minutes = (starts[rid] - read).total_seconds() / 60
                if minutes > 0:
                    key = tuple(sorted(odds.items()))
                    before[rid][key] = max(minutes, before[rid].get(key, 0))  # the same odds count once
    return {rid: (odds, [(m, dict(o)) for o, m in before[rid].items()]) for rid, odds in final.items()}


def in_order(odds, numbers):
    """1 / odds of the starters, or None when one of them has no odds."""
    return None if any(u not in odds for u in numbers) else np.array([1 / odds[u] for u in numbers])


def closing(odds, numbers, payouts):
    """The same for the final odds. A result can be attached to a card with earlier odds, so check the payout."""
    won = payouts["単勝"][0]
    return in_order(odds, numbers) if round(100 * odds.get(int(won["c"]), 0)) == won["p"] else None


def evaluate_blend(db, ref, since):
    history = published_odds(ref, since)
    samples = market_samples(jra.load_races_from_db(db, include_nonfinish=True))
    booster = mp.fit([(s["X"], s["q"]) for s in samples if s["date"] < since])
    centre = lambda v: v - v.mean()
    rows = []
    for s in samples:
        if s["rid"] not in history or s["date"] < since:
            continue
        odds, earlier = history[s["rid"]]
        close = closing(odds, s["numbers"], s["payouts"])
        if close is None:
            continue
        score = centre(booster.predict(s["X"], num_threads=1))
        for minutes, then in earlier:
            seen = in_order(then, s["numbers"])
            if seen is not None:
                x = math.log(min(max(minutes, 5), 1440) / 60)
                rows.append({"rid": s["rid"], "date": s["date"], "minutes": minutes, "x": x, "odds": centre(np.log(seen)),
                             "score": score, "close": centre(np.log(close)), "winner": s["order"][0]})
    repeats = Counter(r["rid"] for r in rows)

    def solve(part):
        X = np.concatenate([np.stack([r["odds"], r["x"] * r["odds"], r["score"], r["x"] * r["score"]], 1) for r in part])
        y = np.concatenate([r["close"] for r in part])
        w = np.concatenate([np.sqrt(mp.softmax(r["close"]) / repeats[r["rid"]]) for r in part])
        return np.linalg.lstsq(X * w[:, None], y * w, rcond=None)[0]

    a, b, c, d = solve(rows)
    print(f"{len(rows)} readings of {len(repeats)}R\nLOG_SHARE = ({a:.3f}, {b:.3f})  SCORE = ({c:.3f}, {d:.3f})")
    table = []
    for day in sorted({r["date"] for r in rows}):  # each day is measured with the weights of the other days
        a, b, c, d = solve([r for r in rows if r["date"] != day])
        for r in (r for r in rows if r["date"] == day):
            z = (a + b * r["x"]) * r["odds"] + (c + d * r["x"]) * r["score"]
            close = mp.softmax(r["close"])
            kinds = [mp.softmax(v) for v in (r["odds"], mp.SCORE_ALONE * r["score"], z)]
            table.append([r["minutes"], 1 / repeats[r["rid"]], *(np.sum(close * np.log(close / p)) for p in kinds),
                          *(-math.log(p[r["winner"]]) for p in (*kinds, close)),
                          *(np.argmax(p) == r["winner"] for p in (*kinds, close))])
    table = np.array(table, float)
    print("| 発走まで | 件数 | 確定オッズとのKL: オッズ / 点数 / 混合 | 勝ち馬のLogLoss: オッズ / 点数 / 混合 / 確定 | 1位的中: 同じ順 |\n|---|---:|---|---|---|")
    for low, high, label in ((0, 60, "1時間以内"), (60, 240, "1〜4時間"), (240, 700, "4〜12時間"), (700, 1e9, "それより前"),
                             (0, 1e9, "全体")):
        part = table[(table[:, 0] >= low) & (table[:, 0] < high)]
        if len(part):
            m = np.average(part[:, 2:], 0, part[:, 1])
            print(f"| {label} | {len(part)} | " + " / ".join(f"{v:.4f}" for v in m[:3]) + " | "
                  + " / ".join(f"{v:.4f}" for v in m[3:7]) + " | " + " / ".join(f"{100 * v:.1f}%" for v in m[7:]) + " |")


def evaluate_curve(db, ref, since):
    history = published_odds(ref, since)
    coefficients, fields, rest = [], [], []
    for race, entries in jra.load_races_from_db(db, include_nonfinish=True):
        if race["race_id"] not in history or mp.teacher(race, entries) is None:
            continue
        close = closing(history[race["race_id"]][0], [e["umaban"] for e in entries], json.loads(race["payload"])["payouts"])
        if close is None:
            continue
        n, share = len(entries), np.log(close / close.sum())
        rank = np.array([e["pop"] or n for e in entries], float)
        X = np.stack([np.ones(n), np.log(rank), 10 * rank / n], 1)
        fit = np.linalg.solve(X.T @ X + np.diag([0, .02, .02]), X.T @ share)
        coefficients.append(fit)
        fields.append([1, n / 10])
        rest.append(share - X @ fit)
    fields, coefficients = np.array(fields), np.array(coefficients)
    curve = np.linalg.lstsq(fields, coefficients, rcond=None)[0]
    print(f"{len(fields)}R\nCURVE = {curve.tolist()}\nSPREAD = {np.cov((coefficients - fields @ curve).T).tolist()}\n"
          f"RESIDUAL = {np.mean(np.concatenate(rest) ** 2):.11f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("score", "blend", "curve"))
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4, help="Periods forecast at the same time")
    parser.add_argument("--ref", default="origin/main")
    parser.add_argument("--since", default="2026-12-05", help="First race day whose odds are used")
    args = parser.parse_args()
    if args.what == "score":
        evaluate_score(args.db, args.jobs)
    elif args.what == "blend":
        evaluate_blend(args.db, args.ref, args.since)
    else:
        evaluate_curve(args.db, args.ref, args.since)


if __name__ == "__main__":
    main()
