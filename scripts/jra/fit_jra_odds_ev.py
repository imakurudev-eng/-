"""Fit and cross-validate calibrated JRA 3連単 EV exponents on historical jra-odds days.

Mirrors scripts/fit_boat_odds_ev.py for variable-field-size (N=5..18) JRA races with
JRA's 72.5% trifecta payout rate (27.5% takeout).

Usage once 2-4+ racing weekends have accrued on the `jra-odds` branch:
    git fetch --shallow-since=2026-12-20 origin main jra-odds jra-weights jra-results
    python3 scripts/jra/fit_jra_odds_ev.py 2026-12-26 2026-12-27 ...
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np
from scipy.optimize import minimize

ROOT = Path(__file__).resolve().parents[2]
PAYOUT_RATE = 0.725  # Official JRA 3連単 payout rate (72.5%).


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=ROOT)


def commits(branch: str, day: str, *paths: str) -> list[str]:
    return git(
        "log", "--format=%H",
        f"--since={day}T00:00:00+09:00",
        f"--until={day}T23:59:59+09:00",
        f"origin/{branch}", "--", *paths,
    ).decode().split()


def unpack_odds_detail(detail: dict) -> tuple[list[str], np.ndarray]:
    """Decode lossless packed odds/{rid}.json -> (codes, decimal_odds) aligned with active horses."""
    horses = detail["horses"]
    n = len(horses)
    scale = float(detail.get("scale") or 10)
    packed = detail["t"]
    if len(packed) != n * (n - 1) * (n - 2):
        raise ValueError(f"Invalid packed odds length {len(packed)} for n={n}")
    codes: list[str] = []
    odds = np.empty(len(packed), dtype=np.float64)
    pos = 0
    for i, a in enumerate(horses):
        for j, b in enumerate(horses):
            if j == i:
                continue
            for k, c in enumerate(horses):
                if k == i or k == j:
                    continue
                raw = packed[pos]
                codes.append(f"{a}-{b}-{c}")
                odds[pos] = (raw / scale) if (isinstance(raw, (int, float)) and raw >= scale) else np.nan
                pos += 1
    return codes, odds


def align_race_arrays(
    prob_by_code: dict[str, float],
    codes: list[str],
    odds: np.ndarray,
    winning_code: str,
) -> tuple[np.ndarray, np.ndarray, int] | None:
    """Align model probabilities and T-3m odds over valid quoted trifectas, renormalizing p."""
    valid_p = []
    valid_o = []
    won_idx = -1
    for code, od in zip(codes, odds):
        if not (np.isfinite(od) and od >= 1.0):
            continue
        pr = prob_by_code.get(code)
        if pr is None or not (np.isfinite(pr) and pr > 0.0):
            continue
        if code == winning_code:
            won_idx = len(valid_p)
        valid_p.append(float(pr))
        valid_o.append(float(od))
    if won_idx < 0 or len(valid_p) < 6:
        return None
    p_arr = np.asarray(valid_p, dtype=np.float64)
    p_arr = p_arr / float(p_arr.sum())
    o_arr = np.asarray(valid_o, dtype=np.float64)
    return p_arr, o_arr, won_idx


def pooled_race(exponents: np.ndarray | list[float], p: np.ndarray, odds: np.ndarray) -> np.ndarray:
    """Log-linear pool of model probability p and implied market share 1/odds for one variable-N race."""
    a, b = float(exponents[0]), float(exponents[1])
    z = a * np.log(np.clip(p, 1e-12, 1.0)) - b * np.log(np.clip(odds, 1.0, None))
    z = z - float(np.max(z))
    t = np.exp(z)
    return t / float(np.sum(t))


def fit_exponents(races: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """Fit [forecast, odds] exponents for true hit chance (log-loss) and closing share (Gamma)."""
    if not races:
        raise ValueError("No races to fit")

    def chance_loss(x):
        tot = 0.0
        for r in races:
            q = pooled_race(x, r["p"], r["odds"])
            tot -= math.log(max(1e-12, float(q[r["won"]])))
        return tot / len(races)

    def share_loss(x):
        tot = 0.0
        for r in races:
            q = pooled_race(x, r["p"], r["odds"])
            expected = PAYOUT_RATE / max(1e-12, float(q[r["won"]]))
            tot += r["payout"] / expected + math.log(expected)
        return tot / len(races)

    chance = minimize(chance_loss, [0.55, 0.55], method="Nelder-Mead").x
    share = minimize(share_loss, [0.20, 0.85], method="Nelder-Mead").x
    return np.asarray(chance, dtype=np.float64), np.asarray(share, dtype=np.float64)


def day_clustered_ci95(diffs: np.ndarray, days: list[str], draws: int = 1000) -> tuple[float, float]:
    by_day: dict[str, list[float]] = defaultdict(list)
    for d, v in zip(days, diffs):
        by_day[d].append(float(v))
    groups = [np.asarray(vs, dtype=np.float64) for vs in by_day.values()]
    if not groups:
        return 0.0, 0.0
    rng = np.random.default_rng(0)
    boots = np.empty(draws, dtype=np.float64)
    n_g = len(groups)
    for i in range(draws):
        pick = rng.integers(0, n_g, n_g)
        boots[i] = sum(groups[j].sum() for j in pick) / sum(len(groups[j]) for j in pick)
    lo, hi = np.quantile(boots, [0.025, 0.975])
    return float(lo), float(hi)


def evaluate_ev(name: str, races: list[dict], chances: list[np.ndarray], expected_pays: list[np.ndarray], top_k: int = 15) -> dict:
    """Summarize Top-K and EV>=1.0 ticket counts, predicted EV, realized return, and hit counts."""
    summary = {}
    for label, mode in ((f"top {top_k}", "top"), ("EV>=1", "plus")):
        n_tickets = 0
        ev_sum = 0.0
        ret_sum = 0.0
        hits = 0
        exp_hits = 0.0
        for r, ch, exp_p in zip(races, chances, expected_pays):
            ev = ch * exp_p
            if mode == "top":
                idx = np.argsort(-ev, kind="stable")[: min(top_k, len(ev))]
            else:
                idx = np.flatnonzero(ev >= 1.0)
            if len(idx) == 0:
                continue
            n_tickets += int(len(idx))
            ev_sum += float(ev[idx].sum())
            exp_hits += float(ch[idx].sum())
            if r["won"] in idx:
                hits += 1
                ret_sum += float(r["payout"])
        mean_ev = ev_sum / n_tickets if n_tickets else 0.0
        mean_ret = ret_sum / n_tickets if n_tickets else 0.0
        summary[label] = {
            "tickets": n_tickets,
            "mean_ev": mean_ev,
            "mean_return": mean_ret,
            "hits": hits,
            "expected_hits": exp_hits,
        }
        print(
            f"  {name:20s} {label:6s} {n_tickets:6d} tickets  EV {mean_ev:.3f}  "
            f"return {mean_ret:.3f}  hits {hits} (expected {exp_hits:.1f})"
        )
    return summary


def cross_validate(races: list[dict], top_k: int = 15) -> dict:
    """Leave-one-day-out cross-validation of JRA 3連単 probability pooling & payout calibration."""
    unique_days = sorted({r["day"] for r in races})
    if len(unique_days) < 2:
        raise ValueError("Need at least 2 distinct racing days for leave-one-day-out cross-validation")
    full_chance, full_share = fit_exponents(races)
    day_counts = ", ".join(f"{d} {sum(r['day'] == d for r in races)}" for d in unique_days)
    print(f"\nJRA 3連単: {len(races)} races ({day_counts})")
    print(f"  full-sample exponents [forecast, odds]  chance {full_chance.round(3)}  share {full_share.round(3)}")

    q_list: list[np.ndarray] = [None] * len(races)  # type: ignore[list-item]
    f_list: list[np.ndarray] = [None] * len(races)  # type: ignore[list-item]
    for held_day in unique_days:
        tr = [r for r in races if r["day"] != held_day]
        c_exp, s_exp = fit_exponents(tr)
        for idx, r in enumerate(races):
            if r["day"] == held_day:
                q_list[idx] = pooled_race(c_exp, r["p"], r["odds"])
                f_list[idx] = pooled_race(s_exp, r["p"], r["odds"])

    ll_forecast = np.array([-math.log(max(1e-12, float(r["p"][r["won"]]))) for r in races])
    ll_market = np.array([
        -math.log(max(1e-12, float(((1.0 / r["odds"]) / float((1.0 / r["odds"]).sum()))[r["won"]])))
        for r in races
    ])
    ll_pooled = np.array([-math.log(max(1e-12, float(q[r["won"]]))) for r, q in zip(races, q_list)])
    ci_lo, ci_hi = day_clustered_ci95(ll_pooled - ll_forecast, [r["day"] for r in races])
    print(
        f"  log loss  forecast {ll_forecast.mean():.4f}  odds {ll_market.mean():.4f}  "
        f"pooled {ll_pooled.mean():.4f}  pooled-forecast {float((ll_pooled - ll_forecast).mean()):+.4f} "
        f"(95% CI [{ci_lo:+.4f}, {ci_hi:+.4f}])"
    )
    raw_report = evaluate_ev("forecast x odds", races, [r["p"] for r in races], [r["odds"] for r in races], top_k=top_k)
    cal_report = evaluate_ev("calibrated pooled", races, q_list, [PAYOUT_RATE / np.clip(f, 1e-12, 1.0) for f in f_list], top_k=top_k)
    return {
        "n_races": len(races),
        "days": unique_days,
        "chance_exponents": [round(float(x), 4) for x in full_chance],
        "share_exponents": [round(float(x), 4) for x in full_share],
        "ll_forecast": float(ll_forecast.mean()),
        "ll_market": float(ll_market.mean()),
        "ll_pooled": float(ll_pooled.mean()),
        "ll_diff_ci95": [ci_lo, ci_hi],
        "raw": raw_report,
        "calibrated": cal_report,
    }


def collect_day(day: str) -> list[dict]:
    """Load one day's JRA forecast, T-3m 3連単 odds, and official payout from git branches."""
    odds_commits = commits("jra-odds", day, "odds.json")
    if not odds_commits:
        raise ValueError(f"{day}: no jra-odds commits found")
    odds_commit = odds_commits[0]
    odds_index = json.loads(git("show", f"{odds_commit}:odds.json"))
    if odds_index.get("date") != day:
        raise ValueError(f"{day}: odds.json holds {odds_index.get('date')}")

    card_path = "jra/data/today_races.json"
    main_commits = commits("main", day, card_path)
    if not main_commits:
        raise ValueError(f"{day}: no main racecard commits found")
    card_commit = next(
        c for c in reversed(main_commits)
        if day in (json.loads(git("show", f"{c}:{card_path}")).get("days") or {})
    )

    res_commits = commits("jra-results", day, "results.json")
    results_index = json.loads(git("show", f"{res_commits[0]}:results.json")) if res_commits else {}
    if results_index.get("date") != day:
        results_index = {"races": {}}

    wt_commits = commits("jra-weights", day, "weights.json")
    weights_index = json.loads(git("show", f"{wt_commits[0]}:weights.json")) if wt_commits else {}
    if weights_index.get("date") != day:
        weights_index = {"races": {}}

    with tempfile.TemporaryDirectory() as folder:
        archive = git("archive", card_commit, "jra/race-model.mjs", "jra/data/model_params.json", card_path)
        subprocess.run(["tar", "-x", "-C", folder], input=archive, check=True)
        cards_data = json.loads((Path(folder) / card_path).read_bytes())
        day_venues = (cards_data.get("days") or {}).get(day) or {}
        by_rid = {r["rid"]: (venue, r) for venue, rows in day_venues.items() for r in rows}

        jobs = []
        meta = []
        for rid, summary in sorted((odds_index.get("races") or {}).items()):
            pair = by_rid.get(rid)
            res_row = (results_index.get("races") or {}).get(rid)
            if not pair or not res_row:
                continue
            venue, race = pair
            trifecta_pays = (res_row.get("result") or {}).get("payouts", {}).get("3連単") or []
            if len(trifecta_pays) != 1:
                continue
            winning_code = trifecta_pays[0].get("c")
            payout = float(trifecta_pays[0].get("p") or 0) / 100.0
            if not winning_code or payout <= 0:
                continue
            detail = json.loads(git("show", f"{odds_commit}:{summary['file']}"))
            codes, odds_arr = unpack_odds_detail(detail)
            # Apply race-day weights if captured before the odds snapshot.
            race_copy = json.loads(json.dumps(race))
            w_row = (weights_index.get("races") or {}).get(rid)
            if w_row and w_row.get("fetched_at") and summary.get("fetched_at") and w_row["fetched_at"] <= summary["fetched_at"]:
                by_u = {int(x[0]): (x[2], x[3]) for x in (w_row.get("runners") or [])}
                for h in race_copy.get("horses") or []:
                    if h["u"] in by_u:
                        h["hw"], h["hwd"] = by_u[h["u"]]
            jobs.append({"venue": venue, "race": race_copy})
            meta.append((rid, codes, odds_arr, winning_code, payout))

        if not jobs:
            return []

        node_script = (
            "import fs from 'node:fs';"
            "import { predictRace } from './jra/race-model.mjs';"
            "const mp = JSON.parse(fs.readFileSync('./jra/data/model_params.json', 'utf8'));"
            "const jobs = JSON.parse(fs.readFileSync(0, 'utf8'));"
            "const out = jobs.map(({ venue, race }) => {"
            "  const pr = predictRace(race, mp, { jyo: venue, includeTickets: true });"
            "  const horses = pr.horses;"
            "  const probs = {};"
            "  for (const [i, j, k, p] of pr.trifecta) {"
            "    probs[`${horses[i].u}-${horses[j].u}-${horses[k].u}`] = p;"
            "  }"
            "  return probs;"
            "});"
            "process.stdout.write(JSON.stringify(out));"
        )
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", node_script],
            input=json.dumps(jobs).encode("utf-8"),
            cwd=folder,
            check=True,
            capture_output=True,
        )
        pred_maps = json.loads(proc.stdout)

    out_races = []
    for (rid, codes, odds_arr, winning_code, payout), prob_map in zip(meta, pred_maps, strict=True):
        aligned = align_race_arrays(prob_map, codes, odds_arr, winning_code)
        if not aligned:
            continue
        p_arr, o_arr, won_idx = aligned
        out_races.append({"day": day, "rid": rid, "p": p_arr, "odds": o_arr, "won": won_idx, "payout": payout})
    return out_races


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("days", nargs="+", help="JRA racing dates YYYY-MM-DD present on origin/jra-odds")
    parser.add_argument("--top", type=int, default=15, help="Top-K tickets to evaluate per race")
    args = parser.parse_args()
    races = [r for d in args.days for r in collect_day(d)]
    cross_validate(races, top_k=args.top)


if __name__ == "__main__":
    main()
