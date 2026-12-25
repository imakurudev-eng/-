"""Publish the incumbent's morning race card forecasts, before live adjustments."""
import argparse
import itertools
import json
import math
from datetime import UTC, datetime
from pathlib import Path

from capture import ROOT, boat_cards, digest, predict, stamp
from fetch_enrichment import OPENAPI_V1, _extract_day_previews, _fetch_json
from fetch_results_and_programs import utc_now_iso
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


def race_card_details(day):
    """Race card fields that the official B file lacks (F/L, average ST, top-3 rates, weight), by race."""
    ymd = day.replace("-", "")
    payload = _fetch_json(f"{OPENAPI_V1}/{ymd[:4]}/{ymd}.json")
    rows = _extract_day_previews(day, payload, require_date=True, previews=False)
    return {(venue, number): json.loads(raw) for _, _, venue, number, raw in rows}


def add_details(program, details):
    """Keep the details in the card itself, so that the hash of a recorded card covers them."""
    added = 0
    for venue, races in program["venues"].items():
        for race in races:
            found = details.get((venue, race[0]))
            if found and len(race) >= 5 and [b[1] for b in found["b"]] == [e[1] for e in race[3]]:
                race[5:] = [{"g": found["g"], "sub": found["sub"], "b": [b[2:11] for b in found["b"]]}]
                added += 1
    return added


def without_exhibition(details, ids):
    """The preview argument of predict.mjs: the race card details, with every exhibition field empty."""
    return {"g": details["g"], "sub": details["sub"], "pv": None, "b": [
        [frame, reg, *card, None, None, None, None, None, 0, 0]
        for frame, (reg, card) in enumerate(zip(ids, details["b"], strict=True), 1)
    ]}


def export(directory, fetch=race_card_details):
    path = directory / "today_races.json"
    program = json.loads(path.read_bytes())
    day = program["date"]
    try:
        added = add_details(program, fetch(day))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:  # A changed format must not stop the board.
        print(f"::warning::Race card details unreadable: {exc!r}", flush=True)
        added = 0
    if added:
        program["fetched_at"] = utc_now_iso()
        write_json(path, program)
    details = {(venue, race[0]): race[5] for venue, races in program["venues"].items()
               for race in races if len(race) > 5}
    cards = list(boat_cards(program, day))
    model_bytes = (DATA / "model_params.json").read_bytes()
    model_meta = json.loads(model_bytes)
    features_meta = json.loads((DATA / "racer_features.json").read_bytes())
    if not cards or model_meta["as_of"] >= day:
        raise ValueError("A program and history ending before race day are required")
    rows = []
    pairs = predict("boatrace", [
        dict(card, board_only=True, preview=without_exhibition(found, card["ids"]) if found else None)
        for card in cards for found in [details.get((card["venue"], card["number"]))]
    ])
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
    print(f"{day}: {len(rows)} six-boat program forecasts, {len(details)} cards with Open API details")
    if len(details) < len(cards):
        print(f"::warning::{len(cards) - len(details)} of {len(cards)} cards were scored from the B file alone")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, default=DATA)
    export(parser.parse_args().directory)
