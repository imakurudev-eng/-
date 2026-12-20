"""Maintain rolling daily accuracy history and Champion/Challenger promotion audit log."""
import argparse
import gzip
import json
from pathlib import Path

from official import write_json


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

    # Merge per-day zero-leakage test breakdown (keep up to 180 most recent days)
    by_date = {row["date"]: row for row in (history.get("daily") or []) if isinstance(row, dict) and row.get("date")}
    if report.get("promotion", {}).get("promoted", True):
        for row in report.get("daily_test") or []:
            by_date[row["date"]] = row
    daily = [by_date[d] for d in sorted(by_date)[-180:]]

    # Compute 7-day rolling summary for dashboard header
    recent7 = daily[-7:] if daily else []
    def avg(rows, key):
        vals = [r[key] for r in rows if r.get(key) is not None]
        return round(sum(vals) / len(vals), 5) if vals else None

    promo = report.get("promotion") or {}
    models = report.get("models") or {}
    deployed = (report.get("ranking") or {}).get("deployed") or {}
    pre_w = (models.get("equipment") or {}).get("win") or {}
    live_w = (models.get("exhibition") or {}).get("win") or {}
    pre_3t = deployed.get("equipment") or {}
    live_3t = deployed.get("exhibition") or {}

    as_of = (report.get("history") or [None, None])[1]
    run_entry = {
        "as_of": as_of,
        "version": report.get("model_version", 5),
        "pre_engine": promo.get("pre_engine", "linear"),
        "live_engine": promo.get("live_engine", "linear"),
        "rank_method": (report.get("ranking") or {}).get("active", "direct"),
        "train_races": report.get("train_races", 0),
        "test_races": report.get("test_races", 0),
        "pre_auc": pre_w.get("auc"),
        "live_auc": live_w.get("auc"),
        "pre_ece": pre_w.get("ece"),
        "live_ece": live_w.get("ece"),
        "pre_3t_ll": pre_3t.get("log_loss"),
        "live_3t_ll": live_3t.get("log_loss"),
        "live_top1": live_w.get("top1_hit"),
        "live_t15": live_3t.get("top15_hit"),
        "promoted": bool(promo.get("promoted", True)),
        "reason": promo.get("reason", "promoted"),
    }

    runs_by_day = {r["as_of"]: r for r in (history.get("runs") or []) if isinstance(r, dict) and r.get("as_of")}
    if as_of:
        runs_by_day[as_of] = run_entry
    runs = [runs_by_day[d] for d in sorted(runs_by_day)[-90:]]

    running = json.loads((output / "model_params.json").read_bytes())
    payload = {
        "as_of": as_of,
        "model_version": report.get("model_version", 5),
        "promotion": promo,
        "champion": {"as_of": running["as_of"], "version": running["version"],
                     "daily_through": daily[-1]["date"] if daily else None},
        "challenger": report.get("challenger") or {"as_of": as_of, "promoted": run_entry["promoted"]},
        "assets": report.get("assets") or {},
        "venue_drift": report.get("venue_drift") or history.get("venue_drift", {}),
        "rolling7": {
            "days": len(recent7),
            "races": sum(r.get("races", 0) for r in recent7),
            "live_top1": avg(recent7, "live_top1"),
            "live_t15": avg(recent7, "live_t15"),
            "live_auc": avg(recent7, "live_auc"),
            "live_3t_ll": avg(recent7, "live_3t_ll"),
        },
        "daily": daily,
        "runs": runs,
    }
    write_json(hist_path, payload)
    gz = len(gzip.compress(hist_path.read_bytes(), mtime=0))
    print(f"eval_history.json gzip: {gz:,} bytes ({len(daily)} daily rows, {len(runs)} run logs)")


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--work", default=".work", type=Path)
    cli.add_argument("--output", default="boatrace/data", type=Path)
    args = cli.parse_args()
    update_history(args.work, args.output)


if __name__ == "__main__":
    main()
