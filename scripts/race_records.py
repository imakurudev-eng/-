"""Publish standard pre-race predictions and reconcile them with official outcomes."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, date, datetime, timedelta
import gzip
import hashlib
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from official import JST, write_json
from fetch_results_and_programs import load as load_boat_archive

ROOT = Path(__file__).resolve().parents[1]
REPO = "imakurudev-eng/-"
PAGES = "https://imakurudev-eng.github.io/-/"
WEIGHTS = f"https://raw.githubusercontent.com/{REPO}/jra-weights/weights.json"
APPS = ("boatrace", "jra")


def iso_now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def instant(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("timezone missing")
    return t


def at(day, clock):
    return datetime.fromisoformat(day + "T" + clock + "+09:00")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def checked_write(path, value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if len(gzip.compress(raw, mtime=0)) >= 500 * 1024:
        raise ValueError(f"Publication exceeds gzip limit: {path}")
    write_json(path, value)


def url_bytes(url, headers=None):
    try:
        with urlopen(Request(url, headers=headers or {}), timeout=15) as response:
            if response.url != url:
                raise ValueError(f"Unexpected redirect: {url}")
            return response.read(12_000_001)
    except HTTPException as exc:  # The reply was cut short. Callers treat it like any network failure.
        raise OSError(f"{url}: {exc!r}") from exc


def public_bytes(url):
    """One bounded retry for temporary network failures, without masking rate limits."""
    try:
        return url_bytes(url)
    except HTTPError as exc:
        if exc.code not in (500, 502, 503, 504):
            raise
    except OSError:
        pass
    time.sleep(1)
    return url_bytes(url)


def matching_pages(app, names):
    hashes = {}
    for name in names:
        if app == "boatrace" and name in ("data/local_affinity.json", "data/local_course_counts.json"):
            continue
        local = (ROOT / app / name).read_bytes()
        version = sha(local)
        if public_bytes(PAGES + app + "/" + name + "?v=" + version[:16]) != local:
            raise ValueError(f"{app}/{name}: waiting for matching Pages publication")
        hashes[name] = version
    if app == "boatrace" and "data/local_affinity.json" in names:
        from stage_venues import SOURCE_NAMES, history_receipt
        data = ROOT / app / "data"
        receipt = history_receipt(data)
        html = public_bytes(PAGES + app + "/index.html?v=" + receipt[:16]).decode()
        if f'name="boat-history-receipt" content="{receipt}"' not in html:
            # Legacy, before the staged partition is deployed.
            for name in SOURCE_NAMES:
                raw = (data / name).read_bytes()
                if public_bytes(PAGES + app + "/data/" + name) != raw:
                    raise ValueError("Venue history does not match this deployment")
        for name in SOURCE_NAMES:
            hashes["data/" + name] = sha((data / name).read_bytes())
    return hashes


def read_app(app, name):
    return json.loads((ROOT / app / "data" / f"{name}.json").read_bytes())


def number_one(win, top, ids):
    numbers = {str(i) for i, _ in ids}
    seen = set()
    if (len(win) != len(ids) or any(not math.isfinite(p) or not 0 <= p <= 1 for p in win)
        or abs(sum(win) - 1) >= 1e-9 or len(top) != 15):
        raise ValueError("Invalid forecast distribution")
    last = 1.0
    for code, p in top:
        legs = set(code.split("-"))
        if code.count("-") != 2 or len(legs) != 3 or not legs <= numbers or code in seen or not 0 <= p <= last:
            raise ValueError("Invalid forecast tickets")
        seen.add(code)
        last = p
    if sum(p for _, p in top) > 1 + 1e-9:
        raise ValueError("Invalid ticket mass")
    i = max(range(len(win)), key=win.__getitem__)
    return [ids[i][0], win[i]]


def make_forecast(day, venue, number, ids, rid, data, evidence, seen, official):
    scheduled = at(day, data["time"])
    limit = scheduled - timedelta(minutes=10 if rid is None else 15)
    deadline = at(day, data["deadline"]) if data.get("deadline") else None
    predicted = iso_now()
    if deadline and limit >= deadline:
        return None
    if not instant(data["stamp"]) <= instant(seen) <= instant(predicted) <= limit:
        return None

    def summary(scores):
        return {"top1": number_one(scores["win"], scores["top"], ids),
                "top15": scores["top"], "mass": sum(p for _, p in scores["top"])}

    forecast = {
        "venue": venue, "number": number, "rid": rid, "ids": ids,
        "start": scheduled.isoformat(), "deadline": deadline.isoformat() if deadline else None,
        "cutoff": limit.isoformat(), "fetched": data["stamp"], "predicted": predicted, "mode": data["mode"],
        "weights": data.get("weights"), "official": official, "body_sha": data.get("body"),
        "input_sha": sha(canonical(evidence)), **summary(data),
    }
    if data.get("missing_history"):
        forecast["missing_history"] = data["missing_history"]
    for name in ("refine", "long"):
        if data.get(name):
            forecast[name] = data[name]
    if rid:
        forecast["weight_source"] = data["weight_source"]
        forecast["feed_unavailable"] = data["feed_unavailable"]
        if data["mode"] == "live" and data["weights"] == len(ids) and data.get("pre") and data.get("body"):
            forecast["pre"] = summary(data["pre"])
        if data.get("blend"):
            # Stored for a later comparison. The published record counts v3 only and must not depend on this.
            try:
                forecast["blend"] = {**summary(data["blend"]), "odds_at": data["blend"]["odds_at"]}
            except ValueError as exc:
                print(f"::warning::Market forecast not stored for {rid}: {exc}", flush=True)
    return forecast


def verified_files(app, names, reasons):
    """Preserve the published target list on a temporary Pages failure, never score mixed versions."""
    try:
        return matching_pages(app, names)
    except (OSError, ValueError) as exc:
        print(f"::warning::Pages verification deferred: {exc}", flush=True)
        for key in reasons:
            reasons[key] = "version_mismatch" if isinstance(exc, ValueError) else "capture_failed"
        return {}


def capture_boat(day, reasons=None):
    if reasons is None:
        reasons = {}
    program = read_app("boatrace", "today_races")
    if program["date"] != day:
        return None
    cards = {(v, r[0]): r for v, rows in program["venues"].items() for r in rows}
    for v, n in sorted(cards):
        reasons[f"{v}-{n}"] = "no_score"
    targets = list(reasons)
    names = ["data/today_races.json", "data/program_scores.json", "data/model_params.json",
             "data/boatrace_data.json", "data/local_affinity.json", "data/local_course_counts.json",
             "data/racer_features.json", "data/refine_params.json", "data/form_state.json",
             "data/long_forecast.json", "race-model.mjs", "refine.mjs"]
    hashes = verified_files("boatrace", names, reasons)
    seen = iso_now()
    if not hashes:
        return seen, None, hashes, {}, targets
    board = read_app("boatrace", "program_scores")
    base = read_app("boatrace", "boatrace_data")
    history = max(base["meta"]["to"], read_app("boatrace", "local_affinity")["_as_of"],
                  read_app("boatrace", "local_course_counts")["as_of"], read_app("boatrace", "racer_features")["as_of"])
    if (board["date"] != day or program["fetched_at"] != board["fetched_at"]
        or board["model_sha256"] != hashes["data/model_params.json"]
        or history != board["features_as_of"] or history >= day or board["model_as_of"] >= day
        or not instant(program["fetched_at"]) <= instant(board["generated_at"]) <= instant(seen)):
        reasons.update(dict.fromkeys(targets, "version_mismatch"))
        return seen, history, hashes, {}, targets

    known = {r[0] for r in base["racers"]}
    scores = {(r["venue"], r["number"]): r for r in board["races"]}
    forecasts = {}
    for (venue, number), card in cards.items():
        key = f"{venue}-{number}"
        row = scores.get((venue, number))
        if not row:
            if any(e[1] not in known for e in card[3]):
                reasons[key] = "no_history"
            continue
        ids = [[e[0], e[1]] for e in card[3]]
        if (not card[1] or [u for u, _ in ids] != list(range(1, 7))
            or len(set(row["ids"])) != 6 or [i for _, i in ids] != row["ids"]):
            reasons[key] = "invalid_card"
            continue
        data = {**row, "time": card[1], "deadline": card[1], "stamp": program["fetched_at"], "mode": "pre",
                "refine": board.get("refine_sha256"), "long": board.get("long_model")}
        forecast = make_forecast(day, venue, number, ids, None, data, card, seen, True)
        if forecast:
            forecasts[key] = forecast
            del reasons[key]
        else:
            reasons[key] = "late"
    return seen, history, hashes, forecasts, targets


def jra_exclusion(card, day, now, latest_history):
    if card.get("scratched"):
        return "scratched"
    if card.get("result"):
        return "already_finished"
    if latest_history >= day or not card.get("history_before") or card["history_before"] > day:
        return "history"
    if not card.get("time") or not card.get("fetched_at") or not card.get("biases"):
        return "invalid_card"
    horses = card["horses"]
    if (not all(h.get("snap") and h.get("hid") for h in horses)
        or len({h["hid"] for h in horses}) != len(horses)
        or len({h["u"] for h in horses}) != len(horses)):
        return "invalid_card"
    if now > at(day, card["time"]) - timedelta(minutes=15):
        return "late"
    return None


def weight_feed(day, hashes):
    # Same public feed as the browser. A fresh URL avoids missing a just-pushed observation.
    try:
        revision = os.environ.get("WEIGHTS_REVISION", "")
        if re.fullmatch(r"[0-9a-f]{40}", revision):
            raw = public_bytes(WEIGHTS.replace("/jra-weights/", "/" + revision + "/"))
        else:
            raw = public_bytes(f"{WEIGHTS}?t={int(datetime.now(UTC).timestamp() * 1000)}")
        feed = json.loads(raw)
        if (not isinstance(feed, dict) or not isinstance(feed.get("date"), str)
                or date.fromisoformat(feed["date"]) > date.fromisoformat(day)
                or not isinstance(feed.get("races"), dict)):
            return None
        hashes["weights.json"] = sha(raw)
        return feed if feed["date"] == day else {"date": day, "races": {}}
    except (OSError, ValueError) as exc:
        print(f"::warning::JRA weight feed unavailable, scoring published cards: {exc}", flush=True)
        return None


def capture_jra(day, reasons=None):
    if reasons is None:
        reasons = {}
    raw_cards = read_app("jra", "today_races").get("days", {}).get(day)
    if not raw_cards:
        return None
    targets = {f"{v}-{card['rno']}": (v, card) for v, rows in sorted(raw_cards.items()) for card in rows
               if card["surf"] in ("芝", "ダート") and 5 <= len(card["horses"]) <= 18}
    reasons.update(dict.fromkeys(targets, "invalid_card"))
    hashes = verified_files("jra", ["data/today_races.json", "data/model_params.json", "data/jra_data.json",
                                    "race-model.mjs", "live-weights.mjs", "market-blend.mjs"], reasons)
    if not hashes:
        return iso_now(), None, hashes, {}, list(targets)
    history = read_app("jra", "jra_data")["meta"]["to"]
    model_end = read_app("jra", "model_params")["as_of"]
    work = []
    now = datetime.now(UTC)
    for key, (venue, card) in targets.items():
        reason = jra_exclusion(card, day, now, max(history, model_end))
        if reason:
            reasons[key] = reason
        else:
            work.append((key, venue, card))
    if not work:
        return iso_now(), history, hashes, {}, list(targets)

    feed = weight_feed(day, hashes)
    seen = iso_now()
    payload = {"cards": [card for _, _, card in work], "feed": feed, "day": day, "now": seen}
    out = subprocess.check_output(["node", "scripts/forecast_jra.mjs"], input=canonical(payload), cwd=ROOT)
    forecasts = {}
    for (key, venue, card), data in zip(work, json.loads(out), strict=True):
        if data is None:
            source = feed["races"].get(card["rid"]) if feed else None
            reasons[key] = "scratched" if isinstance(source, dict) and source.get("scratched") else "invalid_card"
            continue
        ids = [[h["u"], h["hid"]] for h in card["horses"]]
        proof = bool(data.get("deadline") and data.get("body"))
        data["feed_unavailable"] = feed is None
        evidence = [card["rid"], hashes, data["stamp"], data.get("body")]
        forecast = make_forecast(day, venue, card["rno"], ids, card["rid"], data, evidence, seen, proof)
        if forecast:
            forecasts[key] = forecast
            del reasons[key]
        else:
            reasons[key] = "late"
    return seen, history, hashes, forecasts, list(targets)


def capture(ledger, day, app, run_id, attempt):
    reasons = {}
    result = capture_boat(day, reasons) if app == "boatrace" else capture_jra(day, reasons)
    if result is None:
        print(f"{app}: no published racecard for {day}")
        return
    seen, history, hashes, forecasts, targets = result
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    path = ledger / "observations" / app / day / f"{run_id}-{attempt}.json"
    if path.exists():
        raise ValueError("Observation already exists")
    checked_write(path, {"day": day, "app": app, "commit": rev, "run": run_id, "attempt": attempt,
                         "seen": seen, "hashes": hashes, "history": history, "reasons": reasons,
                         "targets": sorted(set(targets)), "forecasts": forecasts})
    live = sum(f["mode"] == "live" for f in forecasts.values())
    print(f"{app}: {len(forecasts)}/{len(targets)} candidates, {live} LIVE, skipped={dict(Counter(reasons.values()))}")


def boat_outcomes(day):
    _, _, raw = load_boat_archive(("K", date.fromisoformat(day)), defer_unavailable=True)
    outcomes = {}
    for (venue, number), result in (raw or {}).items():
        source = f"https://www1.mbrace.or.jp/od2/K/{day[:7].replace('-', '')}/k{day[2:].replace('-', '')}.lzh"
        boats = result["boats"]
        ranks = [row[2] for row in boats]
        special = sorted(p for p in ranks if isinstance(p, int)) != list(range(1, 7))
        # K records a hyphenated three-frame combination followed by the yen amount.
        payout_fields = result["payouts"].get("3連単", [])
        pays = {}
        if len(payout_fields) in (2, 4) and re.fullmatch(r"[1-6]-[1-6]-[1-6]", payout_fields[0]):
            amount = payout_fields[1].replace(",", "")
            if amount.isdecimal() and int(amount) > 0:
                pays[payout_fields[0]] = int(amount)
        podium = sorted([p, u] for u, _, p, *_ in boats if isinstance(p, int) and 1 <= p <= 3)
        outcomes[f"{venue}-{number}"] = {"ids": sorted([u, i] for u, i, *_ in boats), "special": special,
                                         "podium": podium, "pays": pays, "source": source}
    return outcomes


def boat_cancelled(targets, outcomes):
    """Races of a finished day which the official K file omits.

    It has no row for a cancelled race. Racing stops for the rest of the day, so only the races after the last
    listed one of a venue count, or all of its races. A gap before a listed race stays unexplained.
    """
    if not outcomes:
        return set()
    last = {}
    for key in outcomes:
        venue, number = key.rsplit("-", 1)
        last[venue] = max(last.get(venue, 0), int(number))
    return {key for key in targets
            if key not in outcomes and int(key.rsplit("-", 1)[1]) > last.get(key.rsplit("-", 1)[0], 0)}


def jra_outcomes(day, races=None):
    from jra.fetch_jra import cname_to_race_id

    outcomes = {}
    if races is None:
        races = read_app("jra", "today_races").get("days", {}).get(day, {})
    for venue, rows in races.items():
        for card in rows:
            result = card.get("result")
            if not result or not result.get("starters") or not result.get("time"):
                continue
            source = result.get("result_cname") or ""
            identity = cname_to_race_id(source)
            if (not source.startswith("pw01sde") or not identity or
                    identity[:3] != (card["rid"], day, venue) or identity[-1] != card["rno"]):
                print(f"::warning::JRA result identity mismatch: {day} {venue}-{card['rno']}")
                continue
            payouts = (result.get("payouts") or {}).get("3連単") or []
            # Normal settlements require a unique amount. A dict alone would hide duplicates.
            pays = {}
            if len(payouts) == 1:
                payout = payouts[0]
                if payout.get("c") and type(payout.get("p")) is int and payout["p"] > 0:
                    pays[payout["c"]] = payout["p"]
            outcomes[f"{venue}-{card['rno']}"] = {
                "rid": card["rid"], "ids": sorted(result["starters"]), "special": result["exception"],
                "start": at(day, result["time"]).isoformat(),
                "podium": sorted([p["fin"], p["u"]] for p in result["podium"]),
                "pays": pays, "source": source, "result_sha256": sha(canonical(result)),
                "seen_at": card.get("result_fetched_at") or card.get("fetched_at") or iso_now(),
            }
    return outcomes


def verified_payout(outcome):
    """A unique positive 100-yen trifecta payout for the official podium."""
    podium = outcome["podium"]
    if outcome["special"] or [p for p, _ in podium] != [1, 2, 3]:
        return None
    numbers = {u for _, u in podium}
    if len(numbers) != 3 or not numbers <= {u for u, _ in outcome["ids"]}:
        return None
    actual = "-".join(str(u) for _, u in podium)
    pays = outcome.get("pays") or {}
    amount = pays.get(actual)
    return amount if len(pays) == 1 and type(amount) is int and amount > 0 else None


def merge_outcomes(previous, incoming):
    """Keep older evidence through partial refreshes and record official changes."""
    merged = dict(previous)
    for key, new in incoming.items():
        old = previous.get(key)
        if not old:
            merged[key] = new
            continue
        if old.get("seen_at") and new.get("seen_at") and instant(new["seen_at"]) < instant(old["seen_at"]):
            continue  # A cached observation cannot roll back a newer correction.
        same_result = all(old.get(k) == new.get(k) for k in ("rid", "ids", "start", "podium", "special"))
        if same_result and (old.get("pays") == new.get("pays") or
                            (verified_payout(old) is not None and verified_payout(new) is None)):
            continue
        if same_result and verified_payout(old) is None:
            # First confirmation of a previously unknown payout.
            merged[key] = {**old, **new}
            continue
        changes = list(old.get("changes", []))
        if new.get("changes") and new["changes"][:len(changes)] == changes and len(new["changes"]) > len(changes):
            # An archived correction already includes its evidence and time.
            merged[key] = new
            continue
        changes.append({"at": iso_now(), "reason": "payout_corrected" if same_result else "result_changed",
                        "previous": {k: v for k, v in old.items() if k != "changes"}})
        merged[key] = {**new, "changes": changes}
    return merged


def verified_live_results(day, venues, feed):
    """Read the post-race channel only in the settlement process."""
    from jra.live_results import valid_result

    verified = {}
    if feed.get("date") != day or not isinstance(feed.get("races"), dict):
        return {}
    for venue, cards in venues.items():
        for card in cards:
            row = feed["races"].get(card["rid"])
            if not row:
                continue
            try:
                result = row["result"]
                stamp = row["fetched_at"]
                if (row["venue"] != venue or row["number"] != card["rno"]
                        or not valid_result(day, venue, card, result)
                        or not at(day, result["time"]) <= instant(stamp) <= datetime.now(UTC)
                        or not re.fullmatch(r"[a-f0-9]{64}", row["body_sha256"])):
                    continue
                fresh = jra_outcomes(day, {venue: [{**card, "result": result, "result_fetched_at": stamp}]})
                for key, data in fresh.items():
                    verified[key] = {**data, "body_sha256": row["body_sha256"]}
            except (KeyError, AttributeError, TypeError, ValueError, IndexError):
                print("::warning::Ignoring invalid result for", card["rid"])
    return verified


def cache_jra_outcomes(ledger, feed=None):
    """Retain official results even after a date rolls off the public racecard."""
    for day, venues in read_app("jra", "today_races").get("days", {}).items():
        day = date.fromisoformat(day).isoformat()
        fresh = jra_outcomes(day, venues)
        if feed:
            fresh = merge_outcomes(fresh, verified_live_results(day, venues, feed))
        if not fresh:
            continue
        path = ledger / "results" / "jra" / f"{day}.json"
        old = json.loads(path.read_bytes())["outcomes"] if path.is_file() else {}
        outcomes = merge_outcomes(old, fresh)
        if outcomes != old:
            checked_write(path, {"day": day, "updated_at": iso_now(), "outcomes": outcomes})
            print(f"Stored JRA results: {day}, {len(outcomes)} races")


def grade(forecast, outcome, cancelled=False):
    if not outcome:
        return {"status": "cancelled" if cancelled else "pending"}
    if (forecast["rid"] != outcome.get("rid") or sorted(forecast["ids"]) != outcome["ids"]):
        return {"status": "field_changed", "source": outcome["source"]}
    if outcome.get("start") and instant(outcome["start"]) != instant(forecast["start"]):
        return {"status": "field_changed", "source": outcome["source"]}
    podium = outcome["podium"]
    # Until there is official structured refund coverage, do not assign stakes for special finishes.
    if outcome["special"] or [p for p, _ in podium] != [1, 2, 3]:
        return {"status": "special_result", "source": outcome["source"]}
    actual = "-".join(str(u) for _, u in podium)
    tickets = [code for code, _ in forecast["top15"]]
    rank = tickets.index(actual) + 1 if actual in tickets else None
    verified = verified_payout(outcome)
    return {"status": "graded", "source": outcome["source"], "actual": actual,
            "win": forecast["top1"][0] == podium[0][1], "rank": rank,
            "official_pay": verified, "return": (verified if rank else 0) if verified is not None else None}


def grade_blend(forecast, v3_result, outcome):
    """Grade the optional market-blended forecast on the exact same outcome without affecting v3 tallies."""
    blend = forecast.get("blend")
    if not isinstance(blend, dict) or not blend.get("top1") or not blend.get("top15"):
        return None
    if v3_result["status"] != "graded":
        return {"status": v3_result["status"]}
    podium = outcome["podium"]
    actual = v3_result["actual"]
    tickets = [code for code, _ in blend["top15"]]
    rank = tickets.index(actual) + 1 if actual in tickets else None
    verified = v3_result["official_pay"]
    return {
        "status": "graded",
        "actual": actual,
        "win": blend["top1"][0] == podium[0][1],
        "rank": rank,
        "official_pay": verified,
        "return": (verified if rank else 0) if verified is not None else None,
    }


def qualifies(meta, forecast, completed):
    return bool(completed and instant(forecast["fetched"]) <= instant(meta["seen"])
                <= instant(forecast["predicted"]) <= instant(completed) <= instant(forecast["cutoff"]))


def _github_api_json(url, headers, attempts=3):
    for attempt in range(attempts):
        try:
            return json.loads(url_bytes(url, headers))
        except HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                raise
        except OSError:
            if attempt == attempts - 1:
                raise
        time.sleep(1.5 * (attempt + 1))
    return None


def proof_time(meta, cache):
    key = (meta["run"], meta["attempt"])
    if key not in cache:
        endpoint = f"https://api.github.com/repos/{REPO}/actions/runs/{key[0]}/attempts/{key[1]}"
        headers = {"Authorization": "Bearer " + os.environ["GH_TOKEN"]}
        run = _github_api_json(endpoint, headers)
        if run is None:
            return None
        expected_path = ".github/workflows/race-records.yml"
        matches = (run["head_branch"] == "main" and run["path"].split("@")[0] == expected_path
                   and (run.get("head_repository") or {}).get("full_name") == REPO)
        cache[key] = None
        if matches:
            for page in range(1, 6):
                payload = _github_api_json(f"{endpoint}/jobs?per_page=100&page={page}", headers)
                jobs = (payload or {}).get("jobs") or []
                record = next((j for j in jobs if j["name"] == "record" and j["conclusion"] == "success"), None)
                if record:
                    cache[key] = record["completed_at"]
                    break
                if len(jobs) < 100:
                    break
    return cache[key]


def tally(rows):
    states = Counter(row["result"]["status"] for row in rows)
    scored = [row for row in rows if row["result"]["status"] == "graded"]
    graded = [row["result"] for row in scored]
    returns = sum(r["return"] or 0 for r in graded)
    return {"recorded": len(rows), "graded": len(graded), "win": sum(r["win"] for r in graded),
            "top15": sum(r["rank"] is not None for r in graded), "stake": 1500 * len(graded),
            "predicted_mass": math.fsum(row.get("forecast", {}).get("mass", 0) for row in scored),
            "confirmed_return": returns, "missing_pay": sum(r["return"] is None for r in graded),
            "pending": states["pending"], "field_changed": states["field_changed"],
            "special_result": states["special_result"], "cancelled": states["cancelled"]}


def receipt(file, raw, meta, receipts, cache):
    if file.stem != f"{meta['run']}-{meta['attempt']}":
        raise ValueError(f"Run identity mismatch: {file}")
    digest = sha(raw)
    verified = receipts.get(file.stem)
    if verified:
        if verified["sha256"] != digest:
            raise ValueError(f"Published observation changed: {file}")
        return verified["completed_at"]
    try:
        completed = proof_time(meta, cache)
    except (OSError, ValueError) as exc:
        print(f"::warning::Cannot confirm server time for {file.stem}: {exc}")
        return None
    if completed:
        receipts[file.stem] = {"sha256": digest, "completed_at": completed}
    return completed


def settle_day(ledger, app, path, cache, *, quick=False):
    targets, selected, failures = set(), {}, {}
    day = path.name
    latest = None
    proofs = ledger / "proofs" / app / f"{day}.json"
    receipts = json.loads(proofs.read_bytes()) if proofs.is_file() else {}
    old_count = len(receipts)
    for file in sorted(path.glob("*.json")):
        raw = file.read_bytes()
        meta = json.loads(raw)
        if meta.get("day", day) != day or meta.get("app", app) != app:
            raise ValueError(f"Observation identity mismatch: {file}")
        seen = instant(meta["seen"])
        latest = max(latest or seen, seen)
        targets.update(meta["targets"])
        completed = receipt(file, raw, meta, receipts, cache) if meta["forecasts"] else None
        reasons = meta.get("reasons", {}).copy()
        for key, forecast in meta["forecasts"].items():
            if not qualifies(meta, forecast, completed):
                reasons[key] = "record_late" if completed else "proof_missing"
                continue
            group = "official" if forecast["official"] else "reference"
            prev = selected.get(key)
            # For the same field do not regress from a complete LIVE observation to missing weights.
            choice = (group == "official", instant(completed), meta["run"], meta["attempt"])
            if (prev and choice[0] == prev[0][0] and forecast["ids"] == prev[2]["ids"]
                    and forecast["start"] == prev[2]["start"] and forecast["mode"] != prev[2]["mode"]):
                prefer = forecast["mode"] == "live"
            else:
                prefer = not prev or choice > prev[0]
            if prefer:
                selected[key] = (choice, group, forecast, meta, completed)
        for key, reason in reasons.items():
            # Preserve the first observed blocker. A network outage after a race has
            # closed cannot have caused the miss. Proof failures take precedence.
            priority = 2 if reason in ("record_late", "proof_missing") else 1
            failures[key] = max(failures.get(key, (0,)), (priority, -seen.timestamp(), -meta["run"], -meta["attempt"], reason))
    if old_count != len(receipts):
        checked_write(proofs, receipts)
    outcomes, cancelled = {}, None
    past = day < datetime.now(JST).date().isoformat()
    closed = datetime.now(JST).hour >= 22 or past
    if selected and app == "boatrace" and closed and not quick:
        outcomes = boat_outcomes(day)
        if past and outcomes:  # The file of today can still be incomplete.
            cancelled = boat_cancelled(selected, outcomes)
    elif selected and app == "jra":
        outcomes = jra_outcomes(day)
        archive = ledger / "results" / "jra" / f"{day}.json"
        if archive.is_file():
            cached = json.loads(archive.read_bytes())
            if cached["day"] != day:
                raise ValueError(f"JRA result archive date mismatch: {day}")
            outcomes = merge_outcomes(cached["outcomes"], outcomes)
    daily_path = ledger / app / f"{day}.json"
    if daily_path.is_file():
        old = json.loads(daily_path.read_bytes())
        outcomes = merge_outcomes(old["outcomes"], outcomes)
        if cancelled is None:  # The archive was not read this time.
            cancelled = {f"{r['forecast']['venue']}-{r['forecast']['number']}" for r in old["races"]
                         if r["result"]["status"] == "cancelled"}
    rows = []
    for key, (_, group, forecast, meta, completed) in sorted(selected.items()):
        outcome = outcomes.get(key)
        res = grade(forecast, outcome, key in (cancelled or ()))
        row = {"group": group, "forecast": forecast, "source_commit": meta["commit"],
               "history": meta["history"], "model": meta["hashes"]["data/model_params.json"],
               "run": meta["run"], "attempt": meta["attempt"], "proof_time": completed,
               "result": res}
        if app == "jra":
            blend_res = grade_blend(forecast, res, outcome)
            if blend_res is not None:
                row["blend_result"] = blend_res
        rows.append(row)
    missing = []
    for key in sorted(targets - selected.keys()):
        venue, number = key.rsplit("-", 1)
        # First production run at 22:47 JST was after both last starts (20:40 & 16:20).
        default = "before_launch" if day == "2026-12-19" else "unknown"
        reason = failures[key][-1] if key in failures else default
        missing.append({"venue": venue, "number": int(number), "reason": reason})
    index = {"day": day, "target": len(targets), "latest_observation": latest.isoformat() if latest else None,
             "reasons": dict(Counter(r["reason"] for r in missing)),
             "weight_feed_unavailable": sum(bool(r["forecast"].get("feed_unavailable")) for r in rows),
             "deadline_unconfirmed": sum(r["group"] == "reference" for r in rows)}
    for group in ("official", "reference"):
        grouped = [r for r in rows if r["group"] == group]
        index[group] = tally(grouped)
        modes = {m: tally([r for r in grouped if r["forecast"]["mode"] == m]) for m in ("pre", "live")}
        index[group]["modes"] = modes
        for mode in modes:
            index[group][mode] = modes[mode]["recorded"]
    if app == "jra":
        matched = [r for r in rows if "blend_result" in r]
        if matched:
            index["blend_compare"] = {
                "v3": tally(matched),
                "blend": tally([{"forecast": r["forecast"]["blend"], "result": r["blend_result"]} for r in matched]),
                "with_odds": sum(bool(r["forecast"]["blend"].get("odds_at")) for r in matched),
            }
    checked_write(daily_path, {**index, "races": rows, "missing": missing,
                               "outcomes": {k: v for k, v in outcomes.items() if k in selected}})
    return index


def has_unsettled(summary):
    """Return True when a day summary is missing or still has pending or unconfirmed payouts."""
    if not summary:
        return True
    return any(
        (summary.get(group) or {}).get("pending", 0) > 0
        or (summary.get(group) or {}).get("missing_pay", 0) > 0
        for group in ("official", "reference")
    )


def settle(ledger, day, *, quick=False, retry_day=None):
    cache = {}
    recent = (date.fromisoformat(day) - timedelta(days=7)).isoformat()
    unsettled_lookback = (date.fromisoformat(day) - timedelta(days=14)).isoformat()
    for app in APPS:
        folder = ledger / "observations" / app
        if not folder.is_dir():
            continue
        index_path = ledger / app / "index.json"
        index = json.loads(index_path.read_bytes()) if index_path.is_file() else {}
        prior = index.get("days", [])
        summaries = {row["day"]: row for row in prior}
        for path in sorted(folder.iterdir()):
            if not path.is_dir() or path.name > day:
                continue
            is_past = path.name < day
            past_unsettled = is_past and path.name >= unsettled_lookback and has_unsettled(summaries.get(path.name))
            should_settle = (
                path.name == day
                or path.name == retry_day
                or past_unsettled
                or (not quick and (path.name >= recent or path.name not in summaries))
            )
            if should_settle:
                # Always fetch official outcomes for unsettled past days or explicit retries.
                day_quick = quick and not past_unsettled and path.name != retry_day
                summaries[path.name] = settle_day(ledger, app, path, cache, quick=day_quick)
        days = [summaries[d] for d in sorted(summaries, reverse=True)]
        if days != prior or not index.get("updated_at"):
            checked_write(index_path, {"updated_at": iso_now(), "days": days})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["capture", "settle", "outcomes"])
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--app", choices=APPS)
    parser.add_argument("--results", type=Path, help="Official JRA feed, only used during settlement")
    extra = parser.add_mutually_exclusive_group()
    extra.add_argument("--quick", action="store_true", help="Today only, reuse any archived BOAT results")
    extra.add_argument("--retry-day", type=date.fromisoformat, help="Also reconcile an older observation date")
    args = parser.parse_args()
    day = datetime.now(JST).date().isoformat()
    if args.mode == "settle":
        if args.results:
            cache_jra_outcomes(args.ledger, json.loads(args.results.read_bytes()))
        settle(args.ledger, day, quick=args.quick, retry_day=str(args.retry_day) if args.retry_day else None)
    elif args.mode == "outcomes":
        cache_jra_outcomes(args.ledger)
    elif not args.app:
        parser.error("capture requires --app")
    else:
        try:
            capture(args.ledger, day, args.app, int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"]))
        except (OSError, ValueError) as exc:
            print(f"::warning::Forecast capture deferred: {exc}", flush=True)
            raise SystemExit(75) from exc


if __name__ == "__main__":
    main()
