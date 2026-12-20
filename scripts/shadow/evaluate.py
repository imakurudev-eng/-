"""Retrospective joining is isolated from prediction. No model publishing."""

import argparse
import gzip
import itertools
import json
import math
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
from capture import HERE, JST, PINS, digest, eligible, encode, parsed
from train_models import joined_race

START = "2027-01-01"
END = "2028-12-31"


def labels(db, app, *, start=START, end=END):
    if app == "boatrace":
        rows = db.execute(
            """SELECT k.race_date,k.jcd,k.rno,k.payload,b.payload
        FROM archive k JOIN archive b ON b.kind='B' AND
        (k.race_date,k.jcd,k.rno)=(b.race_date,b.jcd,b.rno)
        WHERE k.kind='K' AND k.race_date BETWEEN ? AND ?""",
            (start, end),
        )
        for d, v, n, k, b in rows:
            pair = joined_race(json.loads(b), json.loads(k), Counter())
            if pair:
                field, result = pair
                ids = [e[1] for e in field]
                yield (
                    (d, v, n),
                    ids,
                    [
                        next(i for i, x in enumerate(ids) if result[x][2] == t)
                        for t in (1, 2, 3)
                    ],
                )
    else:
        rows = db.execute(
            """SELECT r.race_date,r.jyo,r.rno,e.umaban,e.horse_id,e.finish
        FROM races r JOIN entries e USING(race_id)
        WHERE r.race_date BETWEEN ? AND ? AND r.surface IN ('芝','ダート')
        AND (e.finish IS NOT NULL OR e.finish_status IN ('中止','失格'))
        ORDER BY 1,2,3,4""",
            (start, end),
        )
        for key, batch in itertools.groupby(rows, lambda x: x[:3]):
            field = list(batch)
            places = [e[5] or 99 for e in field]
            if 5 <= len(field) <= 18 and sorted(f for f in places if f <= 3) == [
                1,
                2,
                3,
            ]:
                yield (
                    key,
                    [list(e[3:5]) for e in field],
                    [places.index(t) for t in (1, 2, 3)],
                )


def record_key(row, app):
    r = row["race"]
    if row.get("experiment") or row["app"] != app or not START <= r["day"] <= END:
        return None
    if row.get("record_sha") != digest(
        encode({k: v for k, v in row.items() if k != "record_sha"})
    ):
        raise ValueError("Changed forecast record")
    f = row["files"]
    if (
        (f["data/model_params.json"], f["race-model.mjs"]) != PINS[app]
        or row["b1"] != digest((HERE / "b1.json").read_bytes())
        or row["pair_sha"] != digest(encode(row["pair"]))
    ):
        raise ValueError("Model drift or changed prediction")
    scheduled = parsed(r["day"] + "T" + r["clock"] + "+09:00")
    if (scheduled - parsed(r["cutoff"])).total_seconds() != (
        600 if app == "boatrace" else 900
    ):
        raise ValueError("Bad forecast cutoff")
    if app == "boatrace" and parsed(r["deadline"]) != scheduled:
        raise ValueError("Bad boat deadline")
    t = parsed(row["predicted"])
    if not (
        parsed(r["fetched"]) <= parsed(row["committed"]) <= parsed(row["pages"]) <= t
        and eligible(r, t)
    ):
        raise ValueError("Unverified time order")
    return (r["day"], r["venue"], r["number"])


def values(p, y, n):
    p = np.array(p, dtype=float)
    order = np.array(list(itertools.permutations(range(n), 3)))
    if (
        len(p) != len(order)
        or not np.isfinite(p).all()
        or min(p) < 0
        or abs(sum(p) - 1) > 1e-9
    ):
        raise ValueError("Invalid probabilities")
    target = int(np.flatnonzero((order == y).all(1))[0])
    win = np.bincount(order[:, 0], p, minlength=n)
    ans = [
        1,
        int(win.argmax() == y[0]),
        int(target in np.argsort(-p, kind="stable")[:15]),
        -math.log(max(win[y[0]], 1e-15)),
        -math.log(max(p[target], 1e-15)),
        n,
    ]
    q = win.copy()
    for i in (1, 2):
        q += np.bincount(order[:, i], p, minlength=n)
        ans.extend(
            np.bincount(
                np.minimum((12 * q).astype(int), 11),
                q - np.isin(np.arange(n), y[: i + 1]),
                minlength=12,
            )
        )
    return np.asarray(ans)


def metrics(d):
    return np.column_stack(
        (
            d[:, 1:5] / d[:, 0, None],
            abs(d[:, 6:18]).sum(1) / d[:, 5],
            abs(d[:, 18:]).sum(1) / d[:, 5],
        )
    )


def summary(by_day, conditional=False):
    days = sorted(by_day)
    x, y = np.array([by_day[d] for d in days]).transpose(1, 0, 2)
    base, alt = [metrics(z.sum(0, keepdims=True))[0] for z in (x, y)]
    m = np.random.default_rng(2718).multinomial(
        len(days), np.ones(len(days)) / len(days), 10000
    )
    diffs = metrics(m @ y) - metrics(m @ x)
    lo, hi = np.quantile(diffs, [0.025, 0.975], axis=0)
    ok = (
        alt[1] - base[1] >= 0.002
        and lo[1] > 0
        and lo[0] >= -0.003
        and max(hi[2:4]) <= 0.005
        and max(hi[4:]) <= 0.003
    )
    names = ["Top1", "TOP15", "winLL", "triLL", "ECE2", "ECE3"]
    result = {
        k: {"base": a, "alt": b, "delta": b - a, "lo": l, "hi": h}
        for k, a, b, l, h in zip(names, base, alt, lo, hi)
    }

    if conditional:
        left, right = np.quantile(diffs[:, 1], [0.0125, 0.9875])
        result["TOP15"].update(lo975=left, hi975=right)
        ok = ok and left > 0
    return bool(ok), result


def conditional_prediction(row):
    from trifecta.verify import replay

    proof = row.get("conditional")
    if not proof:
        return None
    r = row["race"]
    at = parsed(proof["at"])
    if at < parsed(row["predicted"]) or not eligible(r, at):
        raise ValueError("Unverified conditional forecast time")
    return replay(row["app"], row["pair"], len(r["ids"]), proof)


def evaluate(db, app, paths, conditional=False):
    latest = {}
    for path in sorted(paths):
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt") as f:
            for line in f:
                row = json.loads(line)
                key = record_key(row, app)
                if key and (
                    key not in latest
                    or parsed(row["predicted"]) > parsed(latest[key]["predicted"])
                ):
                    latest[key] = row
    days = {}
    counts = Counter()
    for key, ids, y in labels(db, app):
        counts["target"] += 1
        if key not in latest:
            counts["missing"] += 1
            continue
        row = latest[key]
        r = row["race"]
        if ids != r["ids"]:
            counts["changed"] += 1
            continue
        if not r["deadline"]:
            counts["unknown_deadline"] += 1
            continue
        pair = row["pair"]
        if pair["mode"] == "live" and pair["pre"] != pair["alt"]:
            raise ValueError("Live fallback mismatch")
        alt = conditional_prediction(row) if conditional else pair["alt"]
        if alt is None:
            counts["missing_conditional"] += 1
            continue
        stats = np.array([values(p, y, len(ids)) for p in (pair["pre"], alt)])
        days.setdefault(key[0], np.zeros_like(stats))[:] += stats
        counts["qualified"] += 1
    coverage = counts["qualified"] / max(1, counts["target"])
    out = {
        "counts": dict(counts),
        "days": len(days),
        "coverage": coverage,
        "status": "hold",
    }
    if datetime.now(JST).date().isoformat() <= END:
        out["status"] = "collecting"
    elif len(days) >= 60 and coverage >= 0.95:
        ok, out["metrics"] = summary(days, conditional=conditional)
        if ok:
            out["status"] = "review_required"
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("app", choices=PINS)
    ap.add_argument("db", type=Path)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--conditional", action="store_true", help="Evaluate B4 or J4 only")
    args = ap.parse_args()
    with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        print(
            json.dumps(
                evaluate(
                    db,
                    args.app,
                    itertools.chain(
                        args.folder.rglob("*.jsonl"), args.folder.rglob("*.jsonl.gz")
                    ),
                    conditional=args.conditional,
                ),
                indent=2,
            )
        )
