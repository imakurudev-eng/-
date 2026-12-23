"""Capture and verify immutable BOATRATE v7 experiment inputs."""
from datetime import UTC, date, datetime, timedelta
import re
import time
import urllib.request

from capture import HERE, ROOT, boat_cards, check_pages, digest, eligible, encode, parsed, predict, stamp
from fetch_enrichment import OPENAPI_V1, _extract_day_previews, _fetch_json_with_meta

EXPERIMENT = "boat-v7-c5ultra-l5u"
PROTOCOL = HERE / "v7-protocol.json"
CANDIDATE = HERE / "v7-model.json"
ENGINES = ("boatrace/race-model.mjs", "boatrace/ratings.mjs", "scripts/shadow/predict.mjs")
OFFICIAL_BEFOREINFO = "https://www.boatrace.jp/owpc/pc/race/beforeinfo"
PRE_MINUTES = 10
LIVE_MINUTES = 2

_TBODY_RE = re.compile(r'<tbody[^>]*class="[^"]*is-fs12[^"]*"[^>]*>([\s\S]*?)</tbody>', re.I)
_TD_RE = re.compile(r"<td[^>]*>([\s\S]*?)</td>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_START_RE = re.compile(
    r'table1_boatImage1Number[^>]*>(\d)<[\s\S]*?table1_boatImage1Time[^>]*>([^<]+)<', re.I
)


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


def parse_official_beforeinfo(html):
    """Extract 6-boat exhibition times and start-display courses from official boatrace.jp HTML."""
    exh = [None] * 6
    tbodies = _TBODY_RE.findall(html or "")
    for i, tb in enumerate(tbodies[:6]):
        tds = [re.sub(r"\s+", " ", _TAG_RE.sub(" ", td)).strip() for td in _TD_RE.findall(tb)]
        if len(tds) > 4:
            m = re.match(r"^(\d\.\d{2})$", tds[4])
            if m:
                exh[i] = float(m.group(1))
    starts = _START_RE.findall(html or "")
    courses = None
    if len(starts) == 6:
        frames = [int(f) for f, _ in starts]
        if sorted(frames) == [1, 2, 3, 4, 5, 6]:
            courses = [0] * 6
            for course_idx, frame in enumerate(frames, 1):
                courses[frame - 1] = course_idx
    if not any(v is not None for v in exh) and courses is None:
        return None
    return {"exh": exh, "courses": courses}


def cross_check_official_preview(day, venue, number, preview, *, fetcher=None):
    """Politely cross-check third-party preview exhibition & courses against official boatrace.jp."""
    ymd = day.replace("-", "")
    url = f"{OFFICIAL_BEFOREINFO}?rno={int(number)}&jcd={venue}&hd={ymd}"
    html = None
    fetched = None
    for attempt in range(2 if fetcher is None else 1):
        try:
            if fetcher is not None:
                html = fetcher(url)
            else:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; BOATRATE-Audit/1.0)"})
                with urllib.request.urlopen(req, timeout=15) as res:
                    html = res.read().decode("utf-8", errors="ignore")
            fetched = stamp(datetime.now(UTC))
            break
        except Exception:
            if attempt == 0 and fetcher is None:
                time.sleep(0.5)
    if html is None:
        return {"source": url, "fetched": None, "status": "unavailable",
                "exh_matched": None, "course_matched": None, "official_courses": None}

    parsed_off = parse_official_beforeinfo(html)
    if not parsed_off:
        return {"source": url, "fetched": fetched, "status": "unavailable",
                "exh_matched": None, "course_matched": None, "official_courses": None}

    p_exh = [b[13] for b in preview["b"]]
    p_crs = [b[11] for b in preview["b"]]
    o_exh = parsed_off["exh"]
    o_crs = parsed_off["courses"]

    compared_exh = [
        abs(pe - oe) <= 0.005
        for pe, oe in zip(p_exh, o_exh)
        if pe is not None and oe is not None
    ]
    exh_ok = bool(compared_exh) and all(compared_exh) if len(compared_exh) >= 3 else None
    crs_ok = (p_crs == o_crs) if (o_crs is not None and all(c in range(1, 7) for c in p_crs)) else None
    if exh_ok is False or crs_ok is False:
        status = "mismatch"
    elif exh_ok is True:
        status = "matched"
    else:
        status = "unavailable"
    return {
        "source": url,
        "fetched": fetched,
        "status": status,
        "exh_matched": exh_ok,
        "course_matched": crs_ok,
        "official_courses": o_crs,
    }


def check_v7_feature_state(features, day=None):
    """Fail loudly if racer_features.json lacks required causal v7 state."""
    if not isinstance(features, dict):
        raise RuntimeError("racer_features.json is not a JSON object")
    missing = [
        key for key in ("ratings", "motors", "rated_day", "motor_last_days", "motor_venue_days", "motor_zero_majority")
        if not features.get(key)
    ]
    if missing:
        raise RuntimeError(
            f"racer_features.json missing required v7 state fields: {', '.join(missing)}"
        )
    if not isinstance(features["ratings"], dict) or not isinstance(features["motors"], dict):
        raise RuntimeError("racer_features.json ratings/motors must be non-empty objects")
    rated_day = date.fromisoformat(str(features["rated_day"])).isoformat()
    as_of = str(features.get("as_of") or "")
    if day is not None:
        if not as_of or as_of >= day:
            raise RuntimeError(f"racer_features.json as_of ({as_of!r}) is not strictly before {day}")
        if rated_day > day:
            raise RuntimeError(f"racer_features.json rated_day ({rated_day}) exceeds target day {day}")


def motor_exchange_provenance(features, venue, race_day, venue_entries, race_entries):
    """Mirror boatrace/ratings.mjs motorDayResets to record exact motor exchange provenance."""
    if not features or not race_day or not venue_entries:
        return [], False
    anchor = date(1970, 1, 1)
    day_num = (date.fromisoformat(race_day) - anchor).days
    zeros = {}
    for e in venue_entries:
        if len(e) >= 6 and e[4] is not None:
            zeros[e[4]] = zeros.get(e[4], True) and e[5] == 0.0
    majority = bool(zeros) and sum(zeros.values()) * 2 >= len(zeros)
    previous = (features.get("motor_venue_days") or {}).get(venue, -10**9)
    exchanges = (features.get("motor_exchange_days") or {}).get(venue, ())
    venue_reset = (majority and (features.get("motor_zero_majority") or {}).get(venue) is False) or any(
        previous < d <= day_num for d in exchanges
    )
    resets = set(zeros.keys()) if venue_reset else set()
    if not venue_reset:
        motors = features.get("motors") or {}
        last_days = features.get("motor_last_days") or {}
        for no, zero in zeros.items():
            key = f"{venue}-{no}"
            row = motors.get(key)
            elapsed = day_num - last_days.get(key, day_num)
            if elapsed > 85 or (zero and elapsed >= 14 and round((row[4] if row else 0) * 120) >= 10):
                resets.add(no)
    frames = sorted(
        int(e[0]) for e in race_entries
        if len(e) >= 6 and ((e[4] is not None and e[4] in resets) or e[5] == 0.0)
    )
    return frames, bool(venue_reset)


def v7_cards(data, day, now, previews, preview_proof=None, *, official_check=False, fetcher=None):
    for b in boat_cards(data, day):
        if eligible(b, now):
            yield b
        p = previews.get((b["venue"], b["number"]))
        if preview_proof and p and matched_preview(b, p):
            live_proof = dict(preview_proof)
            live = dict(b, cutoff=stamp(parsed(b["deadline"]) - timedelta(minutes=LIVE_MINUTES)),
                        preview=p, preview_proof=live_proof)
            if eligible(live, now):
                if official_check:
                    live_proof["official_check"] = cross_check_official_preview(
                        day, b["venue"], b["number"], p, fetcher=fetcher
                    )
                    if fetcher is None:
                        time.sleep(0.25)
                yield live


def capture_v7(day, out):
    import json
    import subprocess

    config = protocol()
    if not config["start"] <= day <= config["end"]:
        print("Outside the pinned v7 prospective window")
        return
    engine_hashes = {p: digest((ROOT / p).read_bytes()) for p in ENGINES}
    if engine_hashes != config["engines"]:
        raise ValueError("v7 inference code differs from the pinned version")
    raw_model = CANDIDATE.read_bytes()
    if digest(raw_model) != config["candidate_sha256"]:
        raise ValueError("Unexpected v7 model")
    candidate = json.loads(raw_model)
    if candidate["as_of"] >= config["start"]:
        raise ValueError("Candidate training overlaps the prospective window")
    data = json.loads((ROOT / "boatrace/data/today_races.json").read_bytes())
    features = json.loads((ROOT / "boatrace/data/racer_features.json").read_bytes())
    # Never exit 0 silently when v7 rating/motor state is absent during the prospective window.
    check_v7_feature_state(features, day=day)
    base = json.loads((ROOT / "boatrace/data/boatrace_data.json").read_bytes())
    local_aff = json.loads((ROOT / "boatrace/data/local_affinity.json").read_bytes())
    local_cnt = json.loads((ROOT / "boatrace/data/local_course_counts.json").read_bytes())
    causal_dates = {
        "boatrace_data.meta.to": base.get("meta", {}).get("to"),
        "racer_features.as_of": features.get("as_of"),
        "local_course_counts.as_of": local_cnt.get("as_of"),
        "local_affinity._as_of": local_aff.get("_as_of"),
    }
    bad_dates = {k: v for k, v in causal_dates.items() if not v or str(v) >= day}
    if bad_dates:
        raise RuntimeError(f"Causal BOATRATE history dates are not strictly before {day}: {bad_dates}")
    if data.get("date") != day:
        print(f"::warning::today_races.json date ({data.get('date')}) != target day ({day}); awaiting morning publication")
        return
    now = datetime.now(UTC)
    if not any(now <= parsed(r["deadline"]) - timedelta(minutes=LIVE_MINUTES)
               for r in boat_cards(data, day)):
        print("No opening cards published before cutoff")
        return
    hashes = check_pages("boatrace", v7=True)
    hashes["predict.mjs"] = engine_hashes[ENGINES[2]]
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
    cards = list(v7_cards(data, day, retrieved, previews, proof, official_check=True))
    venue_all_entries = {
        v: [entry for race in races for entry in race[3]]
        for v, races in data.get("venues", {}).items()
    }
    pairs = predict("boatrace", cards, candidate=candidate)
    predicted = datetime.now(UTC)
    count = {"pre": 0, "live": 0}
    out.mkdir(parents=True, exist_ok=True)
    with (out / f"{day}-{EXPERIMENT}.jsonl").open("ab") as f:
        for card, pair in zip(cards, pairs, strict=True):
            if not pair or not eligible(card, predicted) or not parsed(card["fetched"]) <= parsed(committed) <= seen:
                continue
            card["missing_history"] = any(str(reg) not in features["racers"] for reg in card["ids"])
            ex_frames, venue_reset = motor_exchange_provenance(
                features, card["venue"], day, venue_all_entries.get(card["venue"], ()), card["entries"]
            )
            card["motor_exchange_frames"] = ex_frames
            card["motor_venue_reset"] = venue_reset
            row = {"app": "boatrace", "experiment": EXPERIMENT, "sha": rev, "committed": committed,
                   "protocol_sha": digest(PROTOCOL.read_bytes()), "files": hashes, "pages": stamp(seen),
                   "candidate_sha": config["candidate_sha256"], "predicted": stamp(predicted),
                   "pair": pair, "pair_sha": digest(encode(pair)), "race": card}
            validate_v7(row, config, check_hash=False)
            row["record_sha"] = digest(encode(row))
            f.write(encode(row) + b"\n")
            count[pair["mode"]] += 1
    print(f"{EXPERIMENT}: {count}")


def receipt_end(receipt):
    """GitHub reports artifact times in whole seconds; use the last instant that second covers."""
    return receipt.replace(microsecond=999999)


def validate_v7(row, config, *, receipt=None, check_hash=True, protocol_sha=None, require_receipt=False):
    race, pair = row["race"], row["pair"]
    if row.get("experiment") != EXPERIMENT or row["app"] != "boatrace":
        raise ValueError("Unexpected v7 experiment")
    if check_hash:
        body = {k: v for k, v in row.items() if k not in ("record_sha", "receipt")}
        if row.get("record_sha") != digest(encode(body)):
            raise ValueError("Changed prediction record")
    files = row.get("files") or {}
    if (row["protocol_sha"] != (protocol_sha or digest(PROTOCOL.read_bytes()))
            or row["candidate_sha"] != config["candidate_sha256"]
            or files.get("race-model.mjs") != config["engines"][ENGINES[0]]
            or ("ratings.mjs" in files and files["ratings.mjs"] != config["engines"][ENGINES[1]])
            or ("predict.mjs" in files and files["predict.mjs"] != config["engines"][ENGINES[2]])
            or row["pair_sha"] != digest(encode(pair))):
        raise ValueError("Unexpected model, protocol, or predictions")
    window_days = (date.fromisoformat(config["end"]) - date.fromisoformat(config["start"])).days + 1
    if window_days < 30:
        raise ValueError("v7 requires at least 30 consecutive calendar days")
    if not config["start"] <= race["day"] <= config["end"]:
        raise ValueError("Outside locked evaluation window")
    predicted, cutoff = parsed(row["predicted"]), parsed(race["cutoff"])
    if not parsed(race["fetched"]) <= parsed(row["committed"]) <= parsed(row["pages"]) <= predicted <= cutoff:
        raise ValueError("Unverified record time")
    eff_receipt = receipt if receipt is not None else (parsed(row["receipt"]) if row.get("receipt") else None)
    if require_receipt and eff_receipt is None:
        raise ValueError("Missing server receipt timestamp")
    if eff_receipt is not None and not predicted <= receipt_end(eff_receipt) <= cutoff:
        raise ValueError("Late workflow receipt")
    deadline = parsed(race["day"] + "T" + race["clock"] + "+09:00")
    if deadline != parsed(race["deadline"]) or [b[0] for b in race["entries"]] != list(range(1, 7)):
        raise ValueError("Unexpected official card")
    if len(set(race["ids"])) != 6 or [b[1] for b in race["entries"]] != race["ids"]:
        raise ValueError("Unexpected B-card lineup")
    if "motor_exchange_frames" in race:
        ex = race["motor_exchange_frames"]
        if not isinstance(ex, list) or any(not isinstance(f, int) or f not in range(1, 7) for f in ex):
            raise ValueError("Invalid motor exchange frames")
    if pair["mode"] == "live":
        proof = race["preview_proof"]
        if (cutoff != deadline - timedelta(minutes=LIVE_MINUTES)
                or proof["source"] != f"{OPENAPI_V1}/today.json"
                or not parsed(row["pages"]) <= parsed(proof["fetched"]) <= predicted
                or not matched_preview(race, race["preview"])):
            raise ValueError("Unverified exhibition inputs")
        off = proof.get("official_check")
        if off is not None:
            if (off.get("status") not in ("matched", "mismatch", "unavailable")
                    or not str(off.get("source", "")).startswith(OFFICIAL_BEFOREINFO)):
                raise ValueError("Invalid official pre-race cross-check")
            if off.get("fetched") is not None and not parsed(row["pages"]) <= parsed(off["fetched"]) <= predicted:
                raise ValueError("Unverified official pre-race cross-check timestamp")
    elif pair["mode"] != "pre" or "preview" in race or cutoff != deadline - timedelta(minutes=PRE_MINUTES):
        raise ValueError("Unverified PRE inputs")
    for probabilities in (pair["pre"], pair["alt"]):
        if (len(probabilities) != 120 or not all(0 <= p <= 1 for p in probabilities)
                or abs(sum(probabilities) - 1) > 1e-12):
            raise ValueError("Invalid 120-ticket distribution")
    return race["day"], race["venue"], race["number"]
