"""Fit and check the exponents behind the EV of boatrace/live-odds.mjs on past days.

Each race pairs the forecast after the exhibition, made with the model and card published that morning,
with the official odds 4 minutes before the deadline and the payout. Fetch the history of both branches first:

    git fetch --shallow-since=2026-12-21 origin main boat-odds
    python3 scripts/fit_boat_odds_ev.py 2026-12-22 2026-12-23 2026-12-24 2026-12-25

To try a change of the forecast before it is published, put its files in DIR/all and those of a single day in
DIR/<day>, and pass --overlay DIR. They are laid over the files published on each day.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import itertools
import json
import multiprocessing
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

import numpy as np
from scipy.optimize import minimize

import rank_model as rank

ROOT = Path(__file__).resolve().parents[1]
OPENAPI = "https://raw.githubusercontent.com/boatraceopenapi/api/gh-pages/docs/v1/"
ORDERS = ["-".join(map(str, o)) for o in itertools.permutations(range(1, 7), 3)]
PAIRS = ["=".join(map(str, o)) for o in itertools.combinations(range(1, 7), 2)]
PAIR_OF = np.array([PAIRS.index("=".join(sorted(code.split("-")[:2]))) for code in ORDERS])
PAYOUT_RATE = 0.75


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def commits(branch, day, *path):
    return git("log", "--format=%H", f"--since={day}T00:00:00+09:00", f"--until={day}T23:59:59+09:00",
               f"origin/{branch}", "--", *path).decode().split()


def collect(day, overlay=None):
    """Runs in a process of its own, since it imports the modules published that day."""
    odds = json.loads(git("show", commits("boat-odds", day)[0] + ":odds.json"))
    card = "boatrace/data/today_races.json"
    # The first card of the day, scored before any result of the day was known.
    commit = next(c for c in reversed(commits("main", day, card)) if json.loads(git("show", f"{c}:{card}"))["date"] == day)
    if odds["date"] != day:
        raise ValueError(f"{day}: no odds of this day")
    with urllib.request.urlopen(f"{OPENAPI}{day[:4]}/{day.replace('-', '')}.json", timeout=60) as response:
        api = json.loads(response.read())
    with tempfile.TemporaryDirectory() as folder:
        archive = git("archive", commit, "boatrace", "jra/frozen", "jra/race-model.mjs", "jra/data/model_params.json", "scripts")
        subprocess.run(["tar", "-x", "-C", folder], input=archive, check=True)
        for files in (overlay / "all", overlay / day) if overlay else ():
            if files.is_dir():
                shutil.copytree(files, folder, dirs_exist_ok=True)
        sys.path[:0] = [folder + "/scripts/shadow", folder + "/scripts"]
        from capture import boat_cards, predict
        from fetch_enrichment import _extract_day_previews

        previews = {(v, n): json.loads(raw) for _, _, v, n, raw in _extract_day_previews(day, api)}
        work = []
        program = json.loads((Path(folder) / card).read_bytes())
        for race in boat_cards(program, day):
            seen = previews.get((race["venue"], race["number"]))
            row = odds["races"].get(f"{race['venue']}-{race['number']}")
            result = api["programs"]["stadiums"][str(int(race["venue"]))]["races"][str(race["number"])].get("result")
            # Six boats, all exhibition times and odds, one winning ticket and no refund.
            if (not seen or not row or not result or result.get("refunds") or row["ids"] != race["ids"]
                or [b[1] for b in seen["b"]] != race["ids"] or any(b[13] is None for b in seen["b"])
                or any(not v or v < 1 for v in row["trifecta"])):
                continue
            won = [x for x in result["payouts"].get("trifecta") or [] if x.get("combination")]
            pair = [x for x in result["payouts"].get("quinella") or [] if x.get("combination")]
            if len(won) != 1:
                continue
            quinella = row.get("quinella") or []
            has_pair = len(pair) == 1 and len(quinella) == 15 and all(v and v >= 1 for v in quinella)
            work.append((dict(race, board_only=True, preview=seen), row["trifecta"], ORDERS.index(won[0]["combination"]),
                         won[0]["amount"] / 100, quinella if has_pair else [np.nan] * 15,
                         pair[0]["amount"] / 100 if has_pair else np.nan))
        scored = [(x, p["pre"]) for x, p in zip(work, predict("boatrace", [x[0] for x in work]), strict=True) if p]
        work, forecasts = zip(*scored)
        if (Path(folder) / "boatrace/data/refine_params.json").exists():  # published since 2026-12-29
            from export_board import corrected
            long = Path(folder) / "boatrace/data/long_forecast.json"  # published since the version that also counts its races
            refined = corrected(program, [x[0] for x in work], forecasts, *([json.loads(long.read_bytes())] if long.exists() else []))
            refined, mixed = refined if isinstance(refined, tuple) else (refined, 0)
            print(f"{day}: {len(work)} races, {'with' if refined else 'WITHOUT'} the daily correction, {mixed} with the long-run forecast", flush=True)
            forecasts = refined or forecasts
    return [(day, p, *x[1:]) for x, p in zip(work, forecasts, strict=True)]


def pooled(exponents, p, odds):
    z = exponents[0] * np.log(p) - exponents[1] * np.log(odds)
    t = np.exp(z - z.max(1, keepdims=True))
    return t / t.sum(1, keepdims=True)


def fit(p, odds, won, payout):
    at = np.arange(len(won))
    chance = minimize(lambda x: -np.log(pooled(x, p, odds)[at, won]).mean(), [.6, .5], method="Nelder-Mead").x

    def gap(x):  # Gamma likelihood: right on average, whatever the spread of the payouts.
        expected = PAYOUT_RATE / pooled(x, p, odds)[at, won]
        return (payout / expected + np.log(expected)).mean()
    return chance, minimize(gap, [.25, .8], method="Nelder-Mead").x


def report(name, chance, expected, won, payout, top):
    ev = chance * expected
    hit = np.zeros(ev.shape, bool)
    hit[np.arange(len(won)), won] = True
    paid = np.where(hit, payout[:, None], 0)
    best = np.zeros(ev.shape, bool)
    best[np.arange(len(won))[:, None], np.argsort(-ev, 1, kind="stable")[:, :top]] = True
    for label, chosen in ((f"top {top}", best), ("EV>=1", ev >= 1)):
        print(f"  {name:22s} {label:6s} {chosen.sum():6d} tickets  EV {ev[chosen].mean():.3f}  return {paid[chosen].mean():.3f}"
              f"  hits {(chosen & hit).sum()} (expected {chance[chosen].sum():.0f})")


def check(title, p, odds, won, payout, days, top, likely, published):
    print(f"\n{title}: {len(won)} races ({', '.join(f'{d} {(days == d).sum()}' for d in np.unique(days))})")
    chance, share = fit(p, odds, won, payout)
    print(f"  exponents [forecast, odds]  chance {chance.round(3)}  share {share.round(3)}  published {published}")
    q, f = np.empty_like(p), np.empty_like(p)
    for day in np.unique(days):  # Every day is scored with the exponents of the others.
        a, b = days != day, days == day
        x, y = fit(p[a], odds[a], won[a], payout[a])
        q[b], f[b] = pooled(x, p[b], odds[b]), pooled(y, p[b], odds[b])
    loss = lambda t: -np.log(t[np.arange(len(won)), won])
    market = (1 / odds) / (1 / odds).sum(1, keepdims=True)
    print(f"  log loss  forecast {loss(p).mean():.4f}  odds {loss(market).mean():.4f}  pooled {loss(q).mean():.4f}"
          f"  pooled-forecast {rank.loss_interval(loss(q) - loss(p), days)}")
    hits = lambda t: (np.argsort(-t, 1, kind="stable")[:, :likely] == won[:, None]).any(1).mean()
    print(f"  hit rate of the {likely} most likely  forecast {hits(p):.4f}  odds {hits(market):.4f}  pooled {hits(q):.4f}")
    report("forecast x odds", p, odds, won, payout, top)
    if published[0] is None:
        q = p
    report("new", q, PAYOUT_RATE / f, won, payout, top)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("days", nargs="+")
    parser.add_argument("--overlay", type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    with ProcessPoolExecutor(4, mp_context=multiprocessing.get_context("spawn"), max_tasks_per_child=1) as pool:
        races = [race for rows in pool.map(partial(collect, overlay=args.overlay), args.days) for race in rows]
    days, p, odds, won, payout, odds2, payout2 = (np.array(x) for x in zip(*races))
    source = (ROOT / "boatrace/live-odds.mjs").read_text(encoding="utf-8")
    prob, share, share2 = (json.loads(re.search(rf"const {name} = (\[.*?\]);", source)[1])
                           for name in ("TRIFECTA_PROB", "TRIFECTA_SHARE", "QUINELLA_SHARE"))
    check("3連単", p, odds, won, payout, days, 10, 15, (prob, share))
    s = np.isfinite(payout2) & (payout2 > 0)
    pairs = np.stack([p[:, PAIR_OF == i].sum(1) for i in range(15)], 1)
    check("2連複", pairs[s], odds2[s], PAIR_OF[won[s]], payout2[s], days[s], 3, 3, (None, share2))
