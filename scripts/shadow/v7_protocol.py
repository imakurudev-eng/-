"""Capture and verify immutable BOATRATE v7 experiment inputs."""
from datetime import UTC, date, datetime, timedelta

from capture import HERE, ROOT, boat_cards, check_pages, digest, eligible, encode, parsed, predict, stamp
from fetch_enrichment import OPENAPI_V1, _extract_day_previews, _fetch_json_with_meta

EXPERIMENT = "boat-v7-c5ultra-l5u"
PROTOCOL = HERE / "v7-protocol.json"
CANDIDATE = HERE / "v7-model.json"
ENGINES = ("boatrace/race-model.mjs", "boatrace/ratings.mjs", "scripts/shadow/predict.mjs")
PRE_MINUTES = 10
LIVE_MINUTES = 2


def protocol():
    import json

    config = json.loads(PROTOCOL.read_bytes())
    length = (date.fromisoformat(config["end"]) - date.fromisoformat(config["start"])).days + 1
    if length < 30:
        raise ValueError("v7 requires at least 30 consecutive calendar days")
    return config


def matched_preview(card, p):
    return (p["cl"] == card["clock"]
            and [(b[0], b[1]) for b in p["b"]] == list(enumerate(card["ids"], 1))
            and sum(b[13] is not None for b in p["b"]) >= 3)


def v7_cards(data, day, now, previews, preview_proof=None):
    for b in boat_cards(data, day):
        if eligible(b, now):
            yield b
        p = previews.get((b["venue"], b["number"]))
        if preview_proof and p and matched_preview(b, p):
            live = dict(b, cutoff=stamp(parsed(b["deadline"]) - timedelta(minutes=LIVE_MINUTES)),
                        preview=p, preview_proof=preview_proof)
            if eligible(live, now):
                yield live


def capture_v7(day, out):
    import json
    import subprocess

    config = protocol()
    if not config["start"] <= day <= config["end"]:
        print("Outside the pinned v7 prospective window")
        return
    if {p: digest((ROOT / p).read_bytes()) for p in ENGINES} != config["engines"]:
        raise ValueError("v7 inference code differs from the pinned version")
    raw_model = CANDIDATE.read_bytes()
    if digest(raw_model) != config["candidate_sha256"]:
        raise ValueError("Unexpected v7 model")
    candidate = json.loads(raw_model)
    if candidate["as_of"] >= config["start"]:
        raise ValueError("Candidate training overlaps the prospective window")
    data = json.loads((ROOT / "boatrace/data/today_races.json").read_bytes())
    features = json.loads((ROOT / "boatrace/data/racer_features.json").read_bytes())
    if not features.get("ratings") or not features.get("motors") or not features.get("rated_day"):
        print("Waiting for the first compatible daily data export")
        return
    now = datetime.now(UTC)
    if not any(now <= parsed(r["deadline"]) - timedelta(minutes=LIVE_MINUTES)
               for r in boat_cards(data, day)):
        print("No opening cards published before cutoff")
        return
    hashes = check_pages("boatrace", v7=True)
    seen = datetime.now(UTC)
    rev, committed = subprocess.check_output(
        ["git", "show", "-s", "--format=%H %cI", "HEAD"], cwd=ROOT, text=True
    ).split()
    url = f"{OPENAPI_V1}/today.json"
    response, revision = _fetch_json_with_meta(url, timeout=8, retries=1)
    retrieved = datetime.now(UTC)
    previews = {(v, n): json.loads(p) for _, _, v, n, p in
                _extract_day_previews(day, response, require_date=True)}
    proof = {"source": url, "fetched": stamp(retrieved), "revision": revision}
    cards = list(v7_cards(data, day, retrieved, previews, proof))
    pairs = predict("boatrace", cards, candidate=candidate)
    predicted = datetime.now(UTC)
    count = {"pre": 0, "live": 0}
    out.mkdir(parents=True, exist_ok=True)
    with (out / f"{day}-{EXPERIMENT}.jsonl").open("ab") as f:
        for card, pair in zip(cards, pairs, strict=True):
            if not pair or not eligible(card, predicted) or not parsed(card["fetched"]) <= parsed(committed) <= seen:
                continue
            card["missing_history"] = any(str(reg) not in features["racers"] for reg in card["ids"])
            row = {"app": "boatrace", "experiment": EXPERIMENT, "sha": rev, "committed": committed,
                   "protocol_sha": digest(PROTOCOL.read_bytes()), "files": hashes, "pages": stamp(seen),
                   "candidate_sha": config["candidate_sha256"], "predicted": stamp(predicted),
                   "pair": pair, "pair_sha": digest(encode(pair)), "race": card}
            validate_v7(row, config, check_hash=False)
            row["record_sha"] = digest(encode(row))
            f.write(encode(row) + b"\n")
            count[pair["mode"]] += 1
    print(f"{EXPERIMENT}: {count}")


def validate_v7(row, config, *, receipt=None, check_hash=True, protocol_sha=None):
    race, pair = row["race"], row["pair"]
    if row.get("experiment") != EXPERIMENT or row["app"] != "boatrace":
        raise ValueError("Unexpected v7 experiment")
    if check_hash and row.get("record_sha") != digest(encode({k: v for k, v in row.items() if k != "record_sha"})):
        raise ValueError("Changed prediction record")
    if (row["protocol_sha"] != (protocol_sha or digest(PROTOCOL.read_bytes()))
            or row["candidate_sha"] != config["candidate_sha256"]
            or row["files"]["race-model.mjs"] != config["engines"][ENGINES[0]]
            or row["pair_sha"] != digest(encode(pair))):
        raise ValueError("Unexpected model, protocol, or predictions")
    if not config["start"] <= race["day"] <= config["end"]:
        raise ValueError("Outside locked evaluation window")
    predicted, cutoff = parsed(row["predicted"]), parsed(race["cutoff"])
    if not parsed(race["fetched"]) <= parsed(row["committed"]) <= parsed(row["pages"]) <= predicted <= cutoff:
        raise ValueError("Unverified record time")
    if receipt is not None and not predicted <= receipt <= cutoff:
        raise ValueError("Late workflow receipt")
    deadline = parsed(race["day"] + "T" + race["clock"] + "+09:00")
    if deadline != parsed(race["deadline"]) or [b[0] for b in race["entries"]] != list(range(1, 7)):
        raise ValueError("Unexpected official card")
    if len(set(race["ids"])) != 6 or [b[1] for b in race["entries"]] != race["ids"]:
        raise ValueError("Unexpected B-card lineup")
    if pair["mode"] == "live":
        proof = race["preview_proof"]
        if (cutoff != deadline - timedelta(minutes=LIVE_MINUTES)
                or proof["source"] != f"{OPENAPI_V1}/today.json"
                or not parsed(row["pages"]) <= parsed(proof["fetched"]) <= predicted
                or not matched_preview(race, race["preview"])):
            raise ValueError("Unverified exhibition inputs")
    elif pair["mode"] != "pre" or "preview" in race or cutoff != deadline - timedelta(minutes=PRE_MINUTES):
        raise ValueError("Unverified PRE inputs")
    for probabilities in (pair["pre"], pair["alt"]):
        if (len(probabilities) != 120 or not all(0 <= p <= 1 for p in probabilities)
                or abs(sum(probabilities) - 1) > 1e-12):
            raise ValueError("Invalid 120-ticket distribution")
    return race["day"], race["venue"], race["number"]
