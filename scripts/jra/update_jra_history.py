#!/usr/bin/env python3
"""Maintain rolling JRA race-day accuracy history and Champion/Challenger promotion audit log."""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path


def update_history(work: Path, output: Path):
    eval_path = work / "model_eval.json"
    if not eval_path.exists():
        raise FileNotFoundError(f"Missing {eval_path}")
    report = json.loads(eval_path.read_text(encoding="utf-8"))
    hist_path = output / "eval_history.json"
    if hist_path.exists():
        try:
            history = json.loads(hist_path.read_text(encoding="utf-8"))
        except Exception:
            history = {}
    else:
        history = {}

    by_date = {row["date"]: row for row in (history.get("daily") or []) if isinstance(row, dict) and row.get("date")}
    if report.get("promotion", {}).get("promoted", True):
        for row in report.get("daily_test") or []:
            by_date[row["date"]] = row
    daily = [by_date[d] for d in sorted(by_date)[-120:]]

    recent = daily[-8:] if daily else []  # Last 8 race days (~4 weekends)

    def avg(rows, key):
        vals = [r[key] for r in rows if r.get(key) is not None]
        return round(sum(vals) / len(vals), 5) if vals else None

    promo = report.get("promotion") or {}
    models = report.get("models") or {}
    ranking = report.get("ranking") or {}
    pre_w = models.get("pre_deployed") or {}
    live_w = models.get("live_deployed") or {}
    live_rk = ranking.get("live") or {}
    as_of = (report.get("history") or [None, None])[1]

    run_entry = {
        "as_of": as_of,
        "version": report.get("model_version", 1),
        "pre_engine": promo.get("pre_engine", "linear"),
        "live_engine": promo.get("live_engine", "linear"),
        "rank_method": ranking.get("active", "direct"),
        "train_races": report.get("train_races", 0),
        "test_races": report.get("test_races", 0),
        "pre_auc": pre_w.get("auc"),
        "live_auc": live_w.get("auc"),
        "live_ece": live_w.get("ece"),
        "live_race_ll": live_w.get("race_ll"),
        "live_top1": live_w.get("top1_hit"),
        "live_top3": live_w.get("top3_contains_winner"),
        "live_3t_ll": live_rk.get("trifecta_ll"),
        "live_t15": live_rk.get("top15_hit"),
        "promoted": bool(promo.get("promoted", True)),
        "reason": promo.get("reason", "promoted"),
    }

    runs_by_day = {r["as_of"]: r for r in (history.get("runs") or []) if isinstance(r, dict) and r.get("as_of")}
    if as_of:
        runs_by_day[as_of] = run_entry
    runs = [runs_by_day[d] for d in sorted(runs_by_day)[-60:]]

    payload = {
        "as_of": as_of,
        "model_version": report.get("model_version", 1),
        "promotion": promo,
        "challenger": report.get("challenger") or {},
        "assets": report.get("assets") or {},
        "rolling": {
            "days": len(recent),
            "races": sum(r.get("races", 0) for r in recent),
            "live_top1": avg(recent, "live_top1"),
            "live_top3": avg(recent, "live_top3"),
            "live_t15": avg(recent, "live_t15"),
            "live_auc": avg(recent, "live_auc"),
            "live_3t_ll": avg(recent, "live_3t_ll"),
        },
        "daily": daily,
        "runs": runs,
    }
    output.mkdir(parents=True, exist_ok=True)
    hist_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    gz = len(gzip.compress(hist_path.read_bytes(), mtime=0))
    print(f"jra/data/eval_history.json gzip: {gz:,} bytes ({len(daily)} race-day rows, {len(runs)} run logs)", flush=True)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--work", default=".work/jra", type=Path)
    cli.add_argument("--output", default="jra/data", type=Path)
    args = cli.parse_args()
    update_history(args.work, args.output)


if __name__ == "__main__":
    main()
