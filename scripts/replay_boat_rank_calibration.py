"""Replay PRE trifecta calibration on official B programs and K labels.

Use the incumbent model as it stood before calibration. The SQLite must cover
its prehistory and the calibration and test dates. The existing archive ingester
can fill later dates using the same official source.
"""
import argparse
import json
from collections import Counter
from datetime import date
from itertools import groupby
from pathlib import Path
import sqlite3

import numpy as np
from scipy.optimize import minimize
from scipy.special import logsumexp, softmax

import rank_model as rank
import train_models as boat


def replay(db, model, first_day):
    fan, history = boat.FanHistory(db), boat.History()
    rows = db.execute("""SELECT k.race_date,k.jcd,k.rno,k.payload,b.payload
        FROM archive k LEFT JOIN archive b
        ON b.kind='B' AND (b.race_date,b.jcd,b.rno)=(k.race_date,k.jcd,k.rno)
        WHERE k.kind='K' ORDER BY k.race_date,k.jcd,k.rno""")
    features, labels, dates = [], [], []
    excluded = Counter()
    for iso, races in groupby(rows, key=lambda row: row[0]):
        day = date.fromisoformat(iso)
        results = []
        for _, venue, number, k, b in races:
            result = json.loads(k)
            results.append((venue, result))
            if iso < first_day:
                continue
            program = json.loads(b) if b else None
            pair = boat.joined_race(program, result, excluded)
            if pair is None:
                continue
            entries, finish = pair
            grade = boat.meet_grade(program["title"], [fan.racer(r[1], r[0], iso)[2] for r in entries])
            ext, _, meta = boat.unpack_enrichment(
                entries, {"cl": program.get("deadline")}, number,
                grade=grade, model_version=model.get("version", 6),
                age_lookup=lambda reg, _iso=iso: fan.age_at(reg, _iso),
            )
            slots = [[r[0], r[0], r[5], None, r[7], r[9], r[10], r[11], r[12], r[8], ext[i], None]
                     for i, r in enumerate(entries)]
            contexts = [history.context(fan, day, venue, r[1], grade, r[0], r[0], meta) for r in entries]
            features.append(boat.race_features(slots, contexts, use_exhibition=False))
            labels.append([finish[r[1]][2] if isinstance(finish[r[1]][2], int) else 7 for r in entries])
            dates.append(iso)
        # Today's results become input history on subsequent dates only.
        for venue, result in results:
            history.add(fan, day, venue, result)
    if not dates:
        raise ValueError("No paired races found after the calibration start")
    x = np.asarray(features, dtype=np.float64)
    cols = model["pre_cols"]
    prior = np.asarray(model["prior"])
    scores, logits = boat._score_linear(x, cols, np.asarray(model["pre_race_weights"]),
                                       np.asarray(model["pre_win_weights"]), np.vectorize(boat.logit)(prior),
                                       np.log(prior[:, 0]))
    gb = model["pre_gbdt"]
    if gb.get("trees") and gb.get("alpha", 0) > 0:
        matrix = boat.build_gbdt_matrix(x, cols, gb.get("feature_scale"))
        logits += gb["alpha"] * boat.eval_trees_batch(gb["trees"], matrix).reshape(-1, 6)
    return scores, logits * model["pre_win_temp"], np.asarray(labels), np.asarray(dates)


def calibrate(scores, logits, win, order, heads, *, adjust_courses):
    corrected = []
    rows = np.arange(len(order))
    for stage, head in enumerate(heads, start=1):
        head = np.asarray(head, dtype=np.float64)
        x, eligible = rank.design_v5(scores, logits, win, order[:, :stage].T)
        baseline = x @ head
        design = np.concatenate((baseline[:, :, None], x[:, :, 6:11]), axis=2) if adjust_courses else baseline[:, :, None]
        penalty = np.array([0.08] + ([0.15] * 5 if adjust_courses else []))
        targets = order[:, stage]

        def objective(delta):
            z = np.where(eligible, baseline + design @ delta, -np.inf)
            residual = softmax(z, axis=1)
            residual[rows, targets] -= 1
            loss = np.mean(logsumexp(z, axis=1) - z[rows, targets]) + 0.5 * np.dot(penalty, delta ** 2)
            gradient = np.einsum("rc,rcf->f", residual, design) / len(rows) + penalty * delta
            return loss, gradient

        fit = minimize(objective, np.zeros(len(penalty)), method="L-BFGS-B", jac=True,
                       bounds=[(-0.25, 0.25)] * len(penalty))
        if not fit.success:
            raise RuntimeError(fit.message)
        new_head = head * (1 + fit.x[0])
        if adjust_courses:
            new_head[6:11] += fit.x[1:]
        corrected.append(new_head.round(8).tolist())
    return corrected


def evaluate(scores, logits, place, dates, incumbent, tune_end, forward_start):
    win = softmax(logits, axis=1)
    order = np.argsort(place, axis=1)[:, :3]
    tune = dates < tune_end
    holdout = (dates >= tune_end) & (dates < forward_start)
    forward = dates >= forward_start
    if not tune.any() or not holdout.any() or not forward.any():
        raise ValueError("Provide official archives for all three date windows")

    def score(heads, mask):
        tickets = rank.distribution_v5(scores[mask], logits[mask], win[mask], heads)
        stats, loss = rank.rank_scores(tickets, place[mask], include_bins=False)
        observed = (rank.ORDERS[None, :, :] == order[mask, None, :]).all(axis=2)
        top = np.argsort(-tickets, axis=1, kind="stable")[:, :15]
        hits = np.take_along_axis(observed, top, axis=1).any(axis=1).astype(float)
        marginals = rank.marginal(tickets)
        stats["n"] = len(tickets)
        for i, target in enumerate(boat.TARGETS):
            metrics = boat.metrics(marginals[:, :, i], place[mask], i)
            stats[target] = {key: metrics[key] for key in ("log_loss", "brier", "ece", "top1_hit")}
        return stats, loss, hits

    candidates = {
        name: calibrate(scores[tune], logits[tune], win[tune], order[tune], incumbent, adjust_courses=adjust)
        for name, adjust in (("temperature", False), ("temperature_course", True))
    }
    baseline = score(incumbent, tune)[0]
    tuning = {name: score(heads, tune)[0] for name, heads in candidates.items()}
    selected = min(tuning, key=lambda name: tuning[name]["log_loss"])
    result = {"method": selected, "heads": candidates[selected], "tuning": {"baseline": baseline, **tuning}}
    for key, mask in (("holdout", holdout), ("forward", forward)):
        before, before_loss, before_hits = score(incumbent, mask)
        after, after_loss, after_hits = score(candidates[selected], mask)
        result[key] = {"dates": [str(dates[mask][0]), str(dates[mask][-1])], "before": before, "after": after,
                       "ll_ci95": rank.loss_interval(after_loss - before_loss, dates[mask]),
                       "top15_ci95": rank.loss_interval(after_hits - before_hits, dates[mask])}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    model = json.loads(args.model.read_text())
    if model["version"] != 6 or model["as_of"] != "2026-12-06" or model.get("pre_rank_calibrated_on"):
        raise ValueError("Use the uncalibrated BOATRATE v6 model from 2026-12-06")
    uri = args.db.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as db:
        arrays = replay(db, model, "2026-10-08")
    result = evaluate(*arrays, model["rank_heads"]["pre"], "2026-11-07", "2026-12-07")
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
