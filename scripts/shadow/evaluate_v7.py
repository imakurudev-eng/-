"""Evaluate the frozen prospective BOATRATE cohort without touching race-records."""
import argparse
import gzip
import json
import itertools
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

from capture import JST, parsed
from evaluate import labels, summary, values
from race_snapshots import job_summary
from v7_protocol import EXPERIMENT, protocol, validate_v7

RISK_GROUPS = ("wind", "wave", "outside", "course", "deep_in", "motor", "history")
ORDERS = np.array(list(itertools.permutations(range(6), 3)))
MIN_CONSECUTIVE_DAYS = 30
MIN_DAILY_PRE_COVERAGE = 0.80


def risk_groups(race, probabilities):
    preview = race.get("preview", {})
    environment = preview.get("pv") or [None] * 6
    courses = [boat[11] or i for i, boat in enumerate(preview.get("b", ()), 1)]
    if len(set(courses)) != 6:
        courses = list(range(1, 7))
    win = np.bincount(ORDERS[:, 0], weights=probabilities, minlength=6)
    course_change = courses != list(range(1, 7))
    deep_in = courses[0] == 1 and any(courses[i] <= 3 for i in range(3, 6))
    return dict(zip(RISK_GROUPS, (
        (environment[0] or 0) >= 6,
        (environment[2] or 0) >= 6,
        courses[win.argmax()] >= 4,
        course_change,
        deep_in,
        bool(race.get("motor_exchange_frames")),
        bool(race.get("missing_history")),
    ), strict=True))


def risk_report(observations):
    result = {}
    for name in RISK_GROUPS:
        per_day = observations.get(name, {})
        totals = np.asarray([per_day[d] for d in sorted(per_day)])
        n = int(totals[:, 0].sum()) if len(totals) else 0
        row = {"n": n, "days": len(totals), "overconfidence": None, "confirmed": False}
        if len(totals) >= 10 and n >= 200:
            weights = np.random.default_rng(2718).multinomial(
                len(totals), np.ones(len(totals)) / len(totals), 10000)
            trials = weights @ totals
            low = np.quantile(trials[:, 1] / trials[:, 0], .05 / (len(RISK_GROUPS) * 2))
            row.update(overconfidence=float(totals[:, 1].sum() / n), lower_bound=float(low),
                       confirmed=bool(low > .02))
        result[name] = row
    return result


def decision(pre, live, *, n_pre, n_live, completed, window_days=30, missing_result_days=0, missing_days=0, gap_days=0):
    if window_days < MIN_CONSECUTIVE_DAYS:
        return "hold_window_too_short"
    if not completed:
        return "collecting"
    if missing_result_days > 0:
        return "hold_missing_results"
    if missing_days > 0:
        return "hold_missing_race_day"
    if gap_days > 0:
        return "hold_mid_period_gap"
    if n_pre < 3500 or n_live < 500:
        return "hold_coverage"
    if not (pre["triLL"]["hi"] < 0 and pre["ECE2"]["alt"] <= .012 and pre["ECE3"]["alt"] <= .015):
        return "hold_pre"
    # LIVE safety: observed non-degradation, with uncertainty bounded for key outcomes.
    if not (live["triLL"]["delta"] <= 0 and live["TOP15"]["delta"] >= 0
            and live["triLL"]["hi"] <= .005 and live["TOP15"]["lo"] >= -.005
            and live["Top1"]["lo"] >= -.003 and live["winLL"]["hi"] <= .005
            and max(live["ECE2"]["hi"], live["ECE3"]["hi"]) <= .003):
        return "hold_live"
    if not (pre["Top1"]["lo"] >= -.003 and pre["winLL"]["hi"] <= .005
            and max(pre["ECE2"]["hi"], pre["ECE3"]["hi"]) <= .003):
        return "hold_other_metrics"
    return "review_required" if pre["TOP15"]["lo"] > 0 else "hold_probability_only"


def _program_clocks(db, start, end):
    clocks = {}
    for day, venue, rno, raw in db.execute(
        "SELECT race_date,jcd,rno,payload FROM archive WHERE kind='B' AND race_date BETWEEN ? AND ?",
        (start, end),
    ):
        clocks[(day, venue, rno)] = json.loads(raw).get("deadline") or ""
    return clocks


def evaluate_v7(db, ledger, config, today, *, require_receipt=True, protocol_sha=None):
    window_days = (date.fromisoformat(config["end"]) - date.fromisoformat(config["start"])).days + 1
    records = {}
    rejected = Counter()
    with gzip.open(ledger, "rt") as f:
        for line in f:
            row = json.loads(line)
            if row.get("experiment") != EXPERIMENT:
                continue
            try:
                key_base = validate_v7(
                    row, config,
                    require_receipt=require_receipt,
                    protocol_sha=protocol_sha,
                )
            except (ValueError, KeyError, TypeError) as exc:
                rejected[str(exc)] += 1
                continue
            k = (*key_base, row["pair"]["mode"])
            if k not in records or parsed(row["predicted"]) > parsed(records[k]["predicted"]):
                records[k] = row

    clocks = _program_clocks(db, config["start"], config["end"])
    by_day = {"pre": {}, "live": {}}
    counts = {m: Counter() for m in by_day}
    missing_hours = {m: Counter() for m in by_day}
    day_target = Counter()
    day_pre = Counter()
    day_live = Counter()
    target_days = set()
    risk = {mode: {} for mode in by_day}
    for key, ids, y in labels(db, "boatrace", start=config["start"], end=config["end"]):
        target_days.add(key[0])
        day_target[key[0]] += 1
        hour = (clocks.get(key) or "")[:2] or "unknown"
        for mode, stat in counts.items():
            stat["target"] += 1
            row = records.get((*key, mode))
            if row is None:
                stat["missing"] += 1
                missing_hours[mode][hour] += 1
                continue
            if row["race"]["ids"] != ids:
                stat["changed"] += 1
                missing_hours[mode][hour] += 1
                continue
            if mode == "live":
                off = (row["race"].get("preview_proof") or {}).get("official_check")
                off_status = off.get("status") if isinstance(off, dict) else "unrecorded"
                stat[f"official_{off_status}"] += 1
                # Exclude unconfirmed (unavailable/unrecorded) and mismatched LIVE records from formal evaluation.
                if off_status != "matched":
                    stat["unconfirmed_excluded"] += 1
                    missing_hours[mode][hour] += 1
                    continue
            pair = row["pair"]
            vals = np.array([values(pair[field], y, 6) for field in ("pre", "alt")])
            by_day[mode].setdefault(key[0], np.zeros_like(vals))[:] += vals
            stat["qualified"] += 1
            if mode == "pre":
                day_pre[key[0]] += 1
            else:
                day_live[key[0]] += 1
            top = np.argsort(-np.asarray(pair["alt"]), kind="stable")[:15]
            residual = sum(pair["alt"][i] for i in top) - vals[1, 2]
            for name, flagged in risk_groups(row["race"], pair["alt"]).items():
                if flagged:
                    risk[mode].setdefault(name, {}).setdefault(key[0], np.zeros(2))[:] += [1, residual]
    last_k = db.execute("SELECT MAX(race_date) FROM ingested WHERE kind='K'").fetchone()[0]
    ingested_k = {
        d for (d,) in db.execute(
            "SELECT race_date FROM ingested WHERE kind='K' AND race_date BETWEEN ? AND ?",
            (config["start"], config["end"]),
        )
    }
    program_days = {
        d for (d,) in db.execute(
            "SELECT DISTINCT race_date FROM archive WHERE kind='B' AND race_date BETWEEN ? AND ?",
            (config["start"], config["end"]),
        )
    }
    start_d = date.fromisoformat(config["start"])
    all_window_days = [(start_d + timedelta(days=i)).isoformat() for i in range(max(0, window_days))]
    missing_result_days = sorted(
        d for d in all_window_days
        if d < today and (d not in ingested_k or (d in program_days and d not in target_days))
    )
    complete = today > config["end"] and last_k is not None and last_k >= config["end"]
    missing_race_days = sorted(target_days.difference(by_day["pre"]))
    mid_period_gap_days = sorted(
        d for d in target_days
        if day_pre[d] > 0 and day_target[d] > 0 and (day_pre[d] / day_target[d]) < MIN_DAILY_PRE_COVERAGE
    )
    daily_coverage = {
        d: {
            "target": day_target[d],
            "pre": day_pre[d],
            "live": day_live[d],
            "pre_rate": round(day_pre[d] / day_target[d], 4) if day_target[d] else 0.0,
        }
        for d in sorted(target_days)
    }
    # Until the locked window closes, report coverage only: no v6/v7 comparison to act on early.
    metrics = {m: summary(d)[1] if complete and d else {} for m, d in by_day.items()}
    n_pre = counts["pre"]["qualified"]
    n_live = counts["live"]["qualified"]
    status = decision(
        metrics["pre"],
        metrics["live"],
        n_pre=n_pre,
        n_live=n_live,
        completed=complete,
        window_days=window_days,
        missing_result_days=len(missing_result_days),
        missing_days=len(missing_race_days),
        gap_days=len(mid_period_gap_days),
    )
    shortfall = {
        "pre": max(0, 3500 - n_pre),
        "live": max(0, 500 - n_live),
        "missing_result_days": missing_result_days,
        "missing_race_days": missing_race_days,
        "mid_period_gap_days": mid_period_gap_days,
        "missing_hours_jst": {m: dict(sorted(h.items())) for m, h in missing_hours.items()},
    }
    return {
        "experiment": EXPERIMENT, "start": config["start"], "end": config["end"],
        "window_days": window_days, "status": status,
        "target_days": len(target_days), "results_as_of": last_k,
        "counts": {m: dict(c) for m, c in counts.items()},
        "rejected_records": dict(rejected),
        "daily_coverage": daily_coverage,
        "shortfall": shortfall,
        "metrics": metrics,
        "risk": {m: risk_report(r) if complete else {} for m, r in risk.items()},
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=Path(".work/boatrace_history.sqlite"))
    parser.add_argument("--ledger", type=Path, default=Path("paired-ledger.jsonl.gz"))
    parser.add_argument("--output", type=Path, default=Path("boat-v7-evaluation.json"))
    args = parser.parse_args()
    with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        result = evaluate_v7(db, args.ledger, protocol(), datetime.now(JST).date().isoformat())
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    rows = ["| モード | 指標 | v6 | v7 | 差の95%区間 |", "|---|---|---:|---:|---:|"]
    for mode, metrics in result["metrics"].items():
        count = result["counts"][mode].get("qualified", 0)
        for name, row in metrics.items():
            rows.append(f"| {mode.upper()} {count}R | {name} | {row['base']:.5f} | {row['alt']:.5f} | "
                        f"[{row['lo']:+.5f}, {row['hi']:+.5f}] |")
    sf = result["shortfall"]
    notes = (
        f"{result['start']}〜{result['end']} ({result['window_days']}日間) · {result['status']} · "
        f"不足件数 PRE={sf['pre']}R / LIVE={sf['live']}R"
    )
    if sf["missing_result_days"] or sf["missing_race_days"] or sf["mid_period_gap_days"]:
        notes += (
            f"\n\n記録欠損日: 結果未取得={sf['missing_result_days']} / "
            f"全欠損={sf['missing_race_days']} / 途中欠損(<80%)={sf['mid_period_gap_days']}"
        )
    if result["rejected_records"]:
        notes += f"\n\n除外レコード（未検証・時刻不備等）: {result['rejected_records']}"
    if sf["pre"] > 0 or sf["live"] > 0:
        notes += f"\n\n欠測時間帯 (JST): PRE={sf['missing_hours_jst']['pre']} / LIVE={sf['missing_hours_jst']['live']}"
    if result["status"] == "collecting":
        rows = [f"件数: PRE={result['counts']['pre'].get('qualified', 0)}R / "
                f"LIVE={result['counts']['live'].get('qualified', 0)}R。成績は期間の終了後に表示する。"]
    job_summary("BOATRATE v7 前向き評価", notes + "\n\n" + "\n".join(rows))
    print("::notice title=BOATRATE v7::" + " / ".join(f"{m.upper()}={result['counts'][m].get('qualified', 0)}R" for m in ("pre", "live")))


if __name__ == "__main__":
    main()
