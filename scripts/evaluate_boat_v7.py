"""Score a preregistered pair on observed, pre-cutoff B and P snapshots."""

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import numpy as np

import rank_model as rank
from train_models import FanHistory, connect, dataset, score_boat_model


def report(champion, candidate, x, places, courses, days, mode):
    old = score_boat_model(champion, x, places, courses, mode)
    new = score_boat_model(candidate, x, places, courses, mode)
    loss = rank.loss_interval(new["tri_loss"] - old["tri_loss"], days)
    interval = [float(v) for v in loss]
    ece2, ece3 = (new["marginal"][k]["ece"] for k in ("top2", "top3"))
    return {
        "races": len(days),
        "days": len(set(days)),
        "loss_ci95": interval,
        "champion_logloss": old["rank"]["log_loss"],
        "candidate_logloss": new["rank"]["log_loss"],
        "champion_top15": old["rank"]["top15_hit"],
        "candidate_top15": new["rank"]["top15_hit"],
        "candidate_ece2": ece2,
        "candidate_ece3": ece3,
        "candidate_top1": new["marginal"]["win"]["top1_hit"],
        "champion_top1": old["marginal"]["win"]["top1_hit"],
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", required=True, type=Path)
    cli.add_argument("--protocol", required=True, type=Path)
    cli.add_argument("--champion", required=True, type=Path)
    cli.add_argument("--candidate", required=True, type=Path)
    args = cli.parse_args()
    protocol = json.loads(args.protocol.read_bytes())
    start, end = (date.fromisoformat(protocol[k]) for k in ("start", "end"))
    jst = timezone(timedelta(hours=9))
    registered = (
        datetime.fromisoformat(protocol["registered_at"]).astimezone(jst).date()
    )
    if registered >= start or (end - start).days < 29:
        cli.error("Register before the start of a window covering at least 30 days")
    db = connect(args.db)
    count = db.execute(
        "SELECT COUNT(*) FROM ingested WHERE kind='K' AND race_date BETWEEN ? AND ?",
        (str(start), str(end)),
    ).fetchone()[0]
    if count != (end - start).days + 1:
        print(
            json.dumps(
                {
                    "decision": "hold",
                    "archived_days": count,
                    "required_days": (end - start).days + 1,
                }
            )
        )
        return
    models = []
    for kind, path, version in (
        ("champion", args.champion, 6),
        ("candidate", args.candidate, 7),
    ):
        raw = path.read_bytes()
        model = json.loads(raw)
        if (
            hashlib.sha256(raw).hexdigest() != protocol[kind + "_sha256"]
            or model["version"] != version
            or max(model["as_of"], (model.get("promotion_used_until") or model["as_of"]))
            >= str(start)
        ):
            cli.error(
                f"{kind} does not match the registered version or touches the evaluation dates"
            )
        models.append(model)
    _, y, days, _, _, _, verified = dataset(
        db, FanHistory(db), str(start), "", str(start), version=7
    )
    eligible = [r for r in verified if str(start) <= days[r[0]] <= str(end)]
    live = [r for r in eligible if r[3] is not None]
    if len(eligible) < 3500 or len(live) < 500:
        print(
            json.dumps(
                {
                    "decision": "hold",
                    "verified_pre": len(eligible),
                    "verified_live": len(live),
                    "required_pre": 3500,
                    "required_live": 500,
                }
            )
        )
        return
    results = {}
    for mode, rows, source in (("pre", eligible, 1), ("live", live, 3)):
        idx = np.array([r[0] for r in rows])
        results[mode] = report(
            *models,
            np.array([r[source] for r in rows]),
            y[idx],
            np.array([r[2] for r in rows]),
            days[idx],
            mode,
        )
    p, l = results["pre"], results["live"]
    accepted = (
        p["loss_ci95"][1] < 0
        and p["candidate_ece2"] <= 0.012
        and p["candidate_ece3"] <= 0.015
        and l["candidate_logloss"] <= l["champion_logloss"]
        and l["candidate_top15"] >= l["champion_top15"]
        and l["candidate_top1"] >= l["champion_top1"]
    )
    print(
        json.dumps(
            {"decision": "eligible_for_review" if accepted else "hold", **results},
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
