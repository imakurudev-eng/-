"""Publish the incumbent's morning B-card forecasts, before live adjustments."""
import argparse
import itertools
import json
import math
from datetime import UTC, datetime
from pathlib import Path

from capture import ROOT, boat_cards, digest, predict, stamp
from official import write_json

DATA = ROOT / "boatrace/data"
ORDERS = list(itertools.permutations(range(1, 7), 3))


def summarize(probabilities):
    if (
        len(probabilities) != len(ORDERS)
        or any(not math.isfinite(p) or p < 0 for p in probabilities)
        or abs(sum(probabilities) - 1) >= 1e-9
    ):
        raise ValueError("Invalid trifecta distribution")
    win = [0.0] * 6
    for (first, _, _), p in zip(ORDERS, probabilities, strict=True):
        win[first - 1] += p
    ranked = sorted(range(120), key=probabilities.__getitem__, reverse=True)
    top = [["-".join(map(str, ORDERS[i])), probabilities[i]] for i in ranked[:15]]
    return win, top


def export(directory):
    program = json.loads((directory / "today_races.json").read_bytes())
    day = program["date"]
    cards = list(boat_cards(program, day))
    model_bytes = (DATA / "model_params.json").read_bytes()
    model_meta = json.loads(model_bytes)
    features_meta = json.loads((DATA / "racer_features.json").read_bytes())
    if not cards or model_meta["as_of"] >= day:
        raise ValueError("A program and history ending before race day are required")
    rows = []
    pairs = predict("boatrace", [dict(card, board_only=True, header=program.get("headers", {}).get(card["venue"], {}).get(str(card["number"]), "")) for card in cards])
    for card, pair in zip(cards, pairs, strict=True):
        if not pair:
            continue
        win, top = summarize(pair["pre"])
        rows.append({
            "venue": card["venue"],
            "number": card["number"],
            "ids": card["ids"],
            "win": win,
            "top": top,
        })
        if pair.get("missing_history"):
            rows[-1]["missing_history"] = pair["missing_history"]
    if not rows:
        raise ValueError("No valid six-boat forecasts")
    write_json(directory / "program_scores.json", {
        "date": day,
        "fetched_at": program["fetched_at"],
        "generated_at": stamp(datetime.now(UTC)),
        "model_sha256": digest(model_bytes),
        "model_version": model_meta.get("version"),
        "model_as_of": model_meta.get("as_of"),
        "features_as_of": features_meta.get("as_of"),
        "races": rows,
    })
    print(f"{day}: {len(rows)} six-boat program forecasts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, default=DATA)
    export(parser.parse_args().directory)
