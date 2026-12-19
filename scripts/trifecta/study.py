"""Train on the earlier window, select once, then report the operational pilot."""

import argparse
import csv
import gzip
import json
from collections import namedtuple
from pathlib import Path

import numpy as np

from .model import correct, fit, order, validate

Race = namedtuple("Race", "app day key mode n y p")
WINDOWS = {
    "B": ("2026-11-07", "2026-12-06", "2026-12-16", 4314, 1501),
    "J": ("2026-09-22", "2026-10-25", "2026-12-13", 308, 446),
}
METRICS = [
    "Top1",
    "TOP15",
    "winLL",
    "triLL",
    "miss1",
    "miss2",
    "miss3",
    "runnerMiss",
    "favMiss",
    "favPlace",
    "favExpected",
    "rank16to20",
    "ECE2",
    "ECE3",
]


def read(path):
    seen = set()
    with gzip.open(path, "rt") as f:
        for line in f:
            app, d, key, mode, n, y, p = json.loads(line)
            identity = app, d, key
            if (
                identity in seen
                or app not in WINDOWS
                or (app == "B" and n != 6)
                or len(y) != 3
                or len(set(y)) != 3
                or not 0 <= min(y) <= max(y) < n
                or (
                    mode != "pre"
                    and not (d == "2026-12-19" and app == "J" and mode == "live")
                )
            ):
                raise ValueError(identity)
            seen.add(identity)
            yield Race(app, d, key, mode, n, y, validate(p, n))


def score(r, p):
    i, j, k = r.y
    o = order(r.n)
    win = p.reshape(r.n, -1).sum(1)
    fav = win.argmax()
    ranking = np.argsort(-p, kind="stable")
    a, b, c = o[:, ranking[:15]]
    first = a == i
    second = first & (b == j)
    hit = (second & (c == k)).any()
    answer = np.flatnonzero((o == np.array(r.y)[:, None]).all(0))[0]
    rank = int(np.argmax(ranking == answer)) + 1
    assert hit == (rank <= 15)
    fav_place = fav in (j, k)
    q = win.copy()
    result = [
        1,
        fav == i,
        hit,
        -np.log(win[i]),
        -np.log(p[answer]),
        not first.any(),
        first.any() and not second.any(),
        second.any() and not hit,
        first.any() and not hit,
        fav_place and not hit,
        fav_place,
        p[(o[1] == fav) | (o[2] == fav)].sum(),
        16 <= rank <= 20,
        r.n,
    ]
    for pos in (1, 2):
        q += np.bincount(o[pos], weights=p, minlength=r.n)
        truth = np.isin(np.arange(r.n), r.y[: pos + 1])
        result.extend(
            np.bincount(np.minimum((12 * q).astype(int), 11), q - truth, minlength=12)
        )
    return np.array(result), rank


def metrics(a):
    return np.column_stack(
        [
            a[:, 1:13] / a[:, 0, None],
            np.abs(a[:, 14:26]).sum(1) / a[:, 13],
            np.abs(a[:, 26:]).sum(1) / a[:, 13],
        ]
    )


def daily(data, days):
    labels, index = np.unique(days, return_inverse=True)
    agg = np.zeros((len(labels), data.shape[1]))
    np.add.at(agg, index, data)
    point = metrics(agg.sum(0, keepdims=True))[0]
    if len(labels) == 1:
        return point, None
    # Matched dates use exactly the same draws for both models.
    counts = np.random.default_rng(2718).multinomial(
        len(labels), np.ones(len(labels)) / len(labels), 10000
    )
    return point, metrics(counts @ agg)


def interval(samples):
    if samples is None:
        return [[None] * 3 for _ in METRICS]
    lo, hi = np.quantile(samples, [0.025, 0.975], axis=0)
    return list(zip(lo, hi, samples.std(0)))


def compare(rows, stage, name, beta, table, paired):
    days = [r.day for r in rows]
    values = []
    gain = loss = rescue = drop = 0
    for r in rows:
        p = correct(r.p, r.n, r.mode, name, beta)
        before, b = score(r, r.p)
        after, a = score(r, p)
        values.append((before, after))
        gain += b > 15 >= a
        loss += a > 15 >= b
        rescue += 16 <= b <= 20 and a <= 15
        drop += 11 <= b <= 15 and a > 15
        paired.writerow([stage, name, r.day, r.key, r.mode, r.n, b, a])
    old, new = np.array(values).transpose(1, 0, 2)
    base, x = daily(old, days)
    alt, y = daily(new, days)
    delta = alt - base
    targeted = (
        rescue > drop
        if name.endswith("5")
        else new[:, 8 if name[0] == "B" else 9].sum()
        < old[:, 8 if name[0] == "B" else 9].sum()
    )
    ok = bool(
        stage == "select"
        and gain > loss
        and targeted
        and delta[0] >= -0.003
        and max(delta[2:4]) <= 0.005
        and max(delta[-2:]) <= 0.003
    )
    ci = interval(None if x is None else y - x)
    for j, m in enumerate(METRICS):
        table.writerow(
            [
                stage,
                name,
                min(days),
                max(days),
                len(set(days)),
                len(rows),
                m,
                base[j],
                alt[j],
                delta[j],
                *ci[j],
                gain,
                loss,
                rescue,
                drop,
                int(targeted),
                int(ok),
            ]
        )
    return ok, gain - loss, alt[3]


def run(path, out):
    out.mkdir(parents=True, exist_ok=True)
    data = list(read(path))
    models = {}
    with (
        (out / "comparison.csv").open("w", newline="") as f,
        (out / "ranks.csv").open("w", newline="") as g,
        (out / "diagnosis.csv").open("w", newline="") as h,
    ):
        table = csv.writer(f)
        table.writerow(
            [
                "stage",
                "case",
                "first",
                "last",
                "days",
                "n",
                "metric",
                "base",
                "alt",
                "delta",
                "lo",
                "hi",
                "sd",
                "gain",
                "loss",
                "rescue",
                "drop",
                "target",
                "pass",
            ]
        )
        paired = csv.writer(g)
        paired.writerow(
            ["stage", "case", "day", "key", "mode", "n", "old_rank", "new_rank"]
        )
        diag = csv.writer(h)
        diag.writerow(["app", "stage", "n", "metric", "mean", "lo", "hi", "sd"])
        for app, (start, end, last, num, valid) in WINDOWS.items():
            races = [r for r in data if r.app == app]
            train = [r for r in races if start <= r.day <= end]
            select = [r for r in races if end < r.day <= last]
            pilot = [r for r in races if r.day in ("2026-12-18", "2026-12-19")]
            if (len(train), len(select)) != (num, valid) or len(
                races
            ) != num + valid + len(pilot):
                raise ValueError("Unexpected historical sample")
            for stage, rows in (("train", train), ("select", select)):
                v, s = daily(
                    np.array([score(r, r.p)[0] for r in rows]), [r.day for r in rows]
                )
                for m, b, bounds in zip(METRICS, v, interval(s)):
                    diag.writerow([app, stage, len(rows), m, b, *bounds])
            fits = {}
            passed = []
            for number in (4, 5, 6):
                name = app + str(number)
                coef, informative = fit(train, name)
                fits[name] = {"beta": coef, "informative": informative}
                ok, net, ll = compare(select, "select", name, coef, table, paired)
                if ok:
                    passed.append((-net, ll, name))
            choice = min(passed)[2] if passed else None
            models[app] = {"selected": choice, "fits": fits}
            for name, params in fits.items():
                for day in sorted({r.day for r in pilot}):
                    compare(
                        [r for r in pilot if r.day == day],
                        "pilot",
                        name,
                        params["beta"],
                        table,
                        paired,
                    )
    (out / "models.json").write_text(json.dumps(models, indent=2) + "\n")

    selected = {
        item["selected"]: item["fits"][item["selected"]]["beta"]
        for item in models.values()
        if item["selected"]
    }
    (out / "selected.json").write_text(json.dumps(selected, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.input, args.out)
