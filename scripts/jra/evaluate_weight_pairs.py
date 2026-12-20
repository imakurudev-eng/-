"""Exploratory same-race comparison of JRA PRE and LIVE in the public records.

Run with --ledger /path/to/race-records. Separate PRE and LIVE model parameters
mean that the contrast measures the operational switch, including its model
change. The stored predictions are limited to the top win pick and 15 tickets.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import random
from statistics import quantiles

JST = timezone(timedelta(hours=9))
REPEATS = 10_000
SEED = 2718


def timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Missing timezone")
    return stamp


def hits(prediction, numbers, actual):
    winner, probability = prediction["top1"]
    tickets = prediction["top15"]
    if str(winner) not in numbers or not 0 <= probability <= 1 or len(tickets) != 15:
        raise ValueError("Invalid winner or ticket count")
    codes = set()
    mass = 0.0
    last = 1.0
    for code, p in tickets:
        legs = code.split("-")
        if (len(legs) != 3 or len(set(legs)) != 3 or not set(legs) <= numbers
                or code in codes or not 0 <= p <= last):
            raise ValueError("Invalid or duplicate ticket")
        codes.add(code)
        last = p
        mass += p
    if abs(mass - prediction["mass"]) >= 1e-9 or not 0 <= prediction["mass"] <= 1:
        raise ValueError("Invalid probability mass")
    return {
        "top1": (str(winner) == actual.split("-")[0], probability),
        "top15": (actual in codes, mass),
    }


def score_pair(day, row):
    f = row["forecast"]
    fetched = timestamp(f["fetched"])
    start = timestamp(f["start"])
    cutoff = timestamp(f["cutoff"])
    if (start.astimezone(JST).date() != day or start - cutoff != timedelta(minutes=15)
            or not fetched <= timestamp(f["predicted"]) <= timestamp(row["proof_time"]) <= cutoff
            or fetched.astimezone(JST).date() != day):
        raise ValueError("Missing or late proof")
    if row["group"] == "official" and not (f["official"] and f["body_sha"] and cutoff < timestamp(f["deadline"])):
        raise ValueError("Official deadline unconfirmed")
    if row["group"] == "reference" and f["official"]:
        raise ValueError("Inconsistent timing class")
    numbers = {str(n) for n, _ in f["ids"]}
    runners = {runner for _, runner in f["ids"]}
    if (len(numbers) != len(f["ids"]) or len(runners) != len(numbers) or not all(runners)
            or not 5 <= len(numbers) <= 18 or f["weights"] != len(numbers)):
        raise ValueError("Incomplete field")
    actual = row["result"]["actual"]
    legs = actual.split("-")
    if len(legs) != 3 or len(set(legs)) != 3 or not set(legs) <= numbers:
        raise ValueError("Invalid official finish")
    pre = hits(f["pre"], numbers, actual)
    live = hits(f, numbers, actual)
    if live["top1"][0] != row["result"]["win"] or live["top15"][0] != bool(row["result"]["rank"]):
        raise ValueError("Mismatch with settled prediction")
    return pre, live


def metric(daily_pairs, key):
    totals = Counter()
    by_day = []
    for pairs in daily_pairs.values():
        net = 0
        for pre, live in pairs:
            old, old_prediction = pre[key]
            new, new_prediction = live[key]
            totals["pre_hits"] += old
            totals["live_hits"] += new
            totals["pre_prediction"] += old_prediction
            totals["live_prediction"] += new_prediction
            totals["gained"] += new and not old
            totals["lost"] += old and not new
            net += int(new) - int(old)
        by_day.append((len(pairs), net))
    n = sum(count for count, _ in by_day)
    net = totals["gained"] - totals["lost"]
    interval = None
    if len(by_day) >= 2:
        rng = random.Random(SEED)
        differences = []
        for _ in range(REPEATS):
            sample = rng.choices(by_day, k=len(by_day))
            count = sum(size for size, _ in sample)
            differences.append(100 * sum(diff for _, diff in sample) / count)
        percentiles = quantiles(differences, n=40, method="inclusive")
        interval = [percentiles[0], percentiles[-1]]
    return {
        "pre_hits": totals["pre_hits"], "live_hits": totals["live_hits"],
        "pre_pct": 100 * totals["pre_hits"] / n,
        "live_pct": 100 * totals["live_hits"] / n,
        "pre_predicted_pct": 100 * totals["pre_prediction"] / n,
        "live_predicted_pct": 100 * totals["live_prediction"] / n,
        "gained": totals["gained"], "lost": totals["lost"], "net": net,
        "live_minus_pre_pp": 100 * net / n, "paired_day_95pct_pp": interval,
    }


def evaluate(ledger, start=date.min, end=date.max):
    folder = ledger / "jra"
    if not folder.is_dir():
        raise ValueError("Expected the jra directory from the race-records branch")
    pairs = {group: defaultdict(list) for group in ("official", "reference")}
    counts = {group: Counter(graded=0, not_graded=0, graded_live=0, no_pre_pair=0) for group in pairs}
    seen = set()
    for path in sorted(folder.glob("????-??-??.json")):
        day = date.fromisoformat(path.stem)
        if not start <= day <= end:
            continue
        doc = json.loads(path.read_bytes())
        if doc["day"] != path.stem:
            raise ValueError(f"Ledger date mismatch in {path}")
        for row in doc["races"]:
            group = row["group"]
            f = row["forecast"]
            if not f["rid"] or f["rid"] in seen:
                raise ValueError(f"Duplicate or missing race ID in {path}")
            seen.add(f["rid"])
            if row["result"]["status"] != "graded":
                counts[group]["not_graded"] += 1
                continue
            counts[group]["graded"] += 1
            if f["mode"] != "live":
                continue
            counts[group]["graded_live"] += 1
            if not f.get("pre"):
                counts[group]["no_pre_pair"] += 1
                continue
            try:
                pair = score_pair(day, row)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ValueError(f"{path} race {f['rid']}: {exc}") from exc
            pairs[group][day].append(pair)

    report = {
        "analysis": "exploratory_same_field_live_vs_pre",
        "bootstrap": {"unit": "JST race day", "repeats": REPEATS, "seed": SEED},
    }
    for group, daily in pairs.items():
        report[group] = {
            "counts": dict(counts[group]),
            "paired_races": sum(map(len, daily.values())), "paired_days": len(daily),
            "first_day": min(daily).isoformat() if daily else None,
            "last_day": max(daily).isoformat() if daily else None,
            "top1": metric(daily, "top1") if daily else None,
            "top15": metric(daily, "top15") if daily else None,
        }
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ledger", required=True, type=Path)
    cli.add_argument("--start", type=date.fromisoformat, default=date.min)
    cli.add_argument("--end", type=date.fromisoformat, default=date.max)
    args = cli.parse_args()
    if args.end < args.start:
        cli.error("--end must be on or after --start")
    print(json.dumps(evaluate(args.ledger, args.start, args.end), indent=2, allow_nan=False))
