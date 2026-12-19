"""Publish standard pre-race predictions and reconcile them with official outcomes."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, date, datetime, timedelta
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError, URLError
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
    if len(gzip.compress(canonical(value) + b"\n", mtime=0)) >= 500 * 1024:
        raise ValueError(f"Publication exceeds gzip limit: {path}")
    write_json(path, value)


def url_bytes(url, headers=None):
    with urlopen(Request(url, headers=headers or {}), timeout=15) as response:
        if response.url != url:
            raise ValueError(f"Unexpected redirect: {url}")
        return response.read(12_000_001)


def matching_pages(app, names):
    hashes = {}
    for name in names:
        local = (ROOT / app / name).read_bytes()
        if url_bytes(PAGES + app + "/" + name) != local:
            raise ValueError(f"{app}/{name}: waiting for matching Pages publication")
        hashes[name] = sha(local)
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
        if len(legs) != 3 or not legs <= numbers or code in seen or not 0 <= p <= last:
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
    if data.get("deadline"):
        deadline = at(day, data["deadline"])
        if limit >= deadline:
            return None
    if not instant(data["stamp"]) <= instant(seen) <= instant(iso_now()) <= limit:
        return None
    return {
        "venue": venue, "number": number, "rid": rid, "ids": ids,
        "start": scheduled.isoformat(), "deadline": at(day, data["deadline"]).isoformat() if data.get("deadline") else None,
        "cutoff": limit.isoformat(), "fetched": data["stamp"], "predicted": iso_now(), "mode": data["mode"],
        "weights": data.get("weights"), "official": official, "body_sha": data.get("body"),
        "input_sha": sha(canonical(evidence)), "top1": number_one(data["win"], data["top"], ids),
        "top15": data["top"], "mass": sum(p for _, p in data["top"]),
    }


def capture_boat(day):
    program = read_app("boatrace", "today_races")
    if program["date"] != day:
        return None
    board = read_app("boatrace", "program_scores")
    names = ["data/today_races.json", "data/program_scores.json", "data/model_params.json",
             "data/boatrace_data.json", "data/local_affinity.json", "data/local_course_counts.json",
             "data/racer_features.json", "race-model.mjs"]
    hashes = matching_pages("boatrace", names)
    seen = iso_now()
    history = max(read_app("boatrace", "boatrace_data")["meta"]["to"], read_app("boatrace", "local_affinity")["_as_of"],
                  read_app("boatrace", "local_course_counts")["as_of"], read_app("boatrace", "racer_features")["as_of"])
    cards = {(v, r[0]): r for v, rows in program["venues"].items() for r in rows}
    forecasts = {}
    if (board["date"] == day and program["fetched_at"] == board["fetched_at"]
        and board["model_sha256"] == hashes["data/model_params.json"]
        and history == board["features_as_of"] and history < day and board["model_as_of"] < day
        and instant(program["fetched_at"]) <= instant(board["generated_at"]) <= instant(seen)):
        for row in board["races"]:
            venue, number = row["venue"], row["number"]
            card = cards.get((venue, number))
            if not card or not card[1] or [e[1] for e in card[3]] != row["ids"]:
                continue
            ids = [[e[0], e[1]] for e in card[3]]
            data = {**row, "time": card[1], "deadline": card[1], "stamp": program["fetched_at"], "mode": "pre"}
            forecast = make_forecast(day, venue, number, ids, None, data, card, seen, True)
            if forecast:
                forecasts[f"{venue}-{number}"] = forecast
    return seen, history, hashes, forecasts, [f"{v}-{n}" for v, n in sorted(cards)]


def capture_jra(day):
    raw_cards = read_app("jra", "today_races").get("days", {}).get(day)
    if not raw_cards:
        return None
    hashes = matching_pages("jra", ["data/today_races.json", "data/model_params.json", "data/jra_data.json",
                                   "race-model.mjs", "live-weights.mjs"])
    history = read_app("jra", "jra_data")["meta"]["to"]
    model_end = read_app("jra", "model_params")["as_of"]
    targets, work = [], []
    now = datetime.now(UTC)
    for venue, rows in sorted(raw_cards.items()):
        for card in rows:
            if card["surf"] not in ("芝", "ダート") or not 5 <= len(card["horses"]) <= 18:
                continue
            key = f"{venue}-{card['rno']}"
            targets.append(key)
            if (history >= day or model_end >= day or card.get("scratched")
                or card.get("result") or not card.get("time") or not card.get("fetched_at")
                or not card.get("biases") or not card.get("history_before") or card["history_before"] > day
                or not all(h.get("snap") and h.get("hid") for h in card["horses"])
                or now > at(day, card["time"]) - timedelta(minutes=15)):
                continue
            if len({h["hid"] for h in card["horses"]}) == len(card["horses"]):
                work.append((key, venue, card))
    seen = iso_now()
    if not work:
        return seen, history, hashes, {}, targets

    try:
        feed_bytes = url_bytes(WEIGHTS)
        feed = json.loads(feed_bytes)
        hashes["weights.json"] = sha(feed_bytes)
    except (OSError, ValueError) as exc:
        print(f"::warning::JRA weight feed unavailable: {exc}", flush=True)
        return seen, history, hashes, {}, targets
    seen = iso_now()
    cards = [card for _, _, card in work]
    payload = {"cards": cards, "feed": feed, "day": day, "now": seen}
    out = subprocess.check_output(["node", "scripts/forecast_jra.mjs"], input=canonical(payload), cwd=ROOT)
    forecasts = {}
    for (key, venue, card), data in zip(work, json.loads(out), strict=True):
        if data is None:
            continue
        ids = [[h["u"], h["hid"]] for h in card["horses"]]
        proof = bool(data["deadline"] and data["body"])
        evidence = [card["rid"], hashes, data["stamp"], data["body"]]
        forecast = make_forecast(day, venue, card["rno"], ids, card["rid"], data, evidence, seen, proof)
        if forecast:
            forecasts[key] = forecast
    return seen, history, hashes, forecasts, targets


def capture(ledger, day, app, run_id, attempt):
    result = capture_boat(day) if app == "boatrace" else capture_jra(day)
    if result is None:
        return
    seen, history, hashes, forecasts, targets = result
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    path = ledger / "observations" / app / day / f"{run_id}-{attempt}.json"
    if path.exists():
        raise ValueError("Observation already exists")
    checked_write(path, {"day": day, "app": app, "commit": rev, "run": run_id, "attempt": attempt,
                         "seen": seen, "hashes": hashes, "history": history,
                         "targets": sorted(set(targets)), "forecasts": forecasts})
    print(f"{app}: {len(forecasts)}/{len(targets)} observed in time")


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


def jra_outcomes(day):
    outcomes = {}
    races = read_app("jra", "today_races").get("days", {}).get(day, {})
    for venue, rows in races.items():
        for card in rows:
            result = card.get("result")
            if not result or "starters" not in result:
                continue
            payouts = result["payouts"].get("3連単", [])
            outcomes[f"{venue}-{card['rno']}"] = {
                "rid": card["rid"], "ids": result["starters"], "special": result["exception"],
                "start": at(day, result["time"]).isoformat() if result.get("time") else None,
                "podium": sorted([p["fin"], p["u"]] for p in result["podium"]),
                "pays": {p["c"]: p["p"] for p in payouts if type(p["p"]) is int and p["p"] > 0},
                "source": result["result_cname"],
            }
    return outcomes


def grade(forecast, outcome):
    if not outcome:
        return {"status": "pending"}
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
    verified = outcome["pays"].get(actual) if len(outcome["pays"]) == 1 else None
    return {"status": "graded", "source": outcome["source"], "actual": actual,
            "win": forecast["top1"][0] == podium[0][1], "rank": rank,
            "official_pay": verified, "return": (verified if rank else 0) if verified is not None else None}


def qualifies(meta, forecast, completed):
    return bool(completed and instant(forecast["fetched"]) <= instant(meta["seen"])
                <= instant(forecast["predicted"]) <= instant(completed) <= instant(forecast["cutoff"]))


def proof_time(meta, cache):
    key = (meta["run"], meta["attempt"])
    if key not in cache:
        endpoint = f"https://api.github.com/repos/{REPO}/actions/runs/{key[0]}/attempts/{key[1]}"
        headers = {"Authorization": "Bearer " + os.environ["GH_TOKEN"]}
        try:
            run = json.loads(url_bytes(endpoint, headers))
        except HTTPError as exc:
            if exc.code != 404:
                raise
            return None
        expected_path = ".github/workflows/race-records.yml"
        matches = (run["head_branch"] == "main" and run["path"].split("@")[0] == expected_path
                   and (run.get("head_repository") or {}).get("full_name") == REPO)
        cache[key] = None
        if matches:
            jobs = json.loads(url_bytes(f"{endpoint}/jobs", headers))["jobs"]
            record = next((j for j in jobs if j["name"] == "record" and j["conclusion"] == "success"), None)
            if record:
                cache[key] = record["completed_at"]
    return cache[key]


def tally(rows):
    states = Counter(row["result"]["status"] for row in rows)
    graded = [row["result"] for row in rows if row["result"]["status"] == "graded"]
    returns = sum(r["return"] or 0 for r in graded)
    return {"recorded": len(rows), "graded": len(graded), "win": sum(r["win"] for r in graded),
            "top15": sum(r["rank"] is not None for r in graded), "stake": 1500 * len(graded),
            "confirmed_return": returns, "missing_pay": sum(r["return"] is None for r in graded),
            "pending": states["pending"], "field_changed": states["field_changed"],
            "special_result": states["special_result"]}


def settle_day(ledger, app, path, cache):
    targets, selected = set(), {}
    day = path.name
    for file in sorted(path.glob("*.json")):
        meta = json.loads(file.read_bytes())
        targets.update(meta["targets"])
        if not meta["forecasts"]:
            continue
        completed = proof_time(meta, cache)
        for key, forecast in meta["forecasts"].items():
            if not qualifies(meta, forecast, completed):
                continue
            group = "official" if forecast["official"] else "reference"
            prev = selected.get(key)
            # Prefer verifiable official timing. Within it use the latest completed record.
            choice = (group == "official", instant(completed), meta["run"], meta["attempt"])
            if not prev or choice > prev[0]:
                selected[key] = (choice, group, forecast, meta, completed)
    outcomes = {}
    closed = datetime.now(JST).hour >= 22 or day < datetime.now(JST).date().isoformat()
    if selected and app == "boatrace" and closed:
        outcomes = boat_outcomes(day)
    elif selected and app == "jra":
        outcomes = jra_outcomes(day)
    daily_path = ledger / app / f"{day}.json"
    if daily_path.is_file():
        # Later racecards may no longer include a settled race. Preserve its official outcome.
        old = json.loads(daily_path.read_bytes())
        outcomes = {**old["outcomes"], **outcomes}
    rows = []
    for key, (_, group, forecast, meta, completed) in sorted(selected.items()):
        rows.append({"group": group, "forecast": forecast, "source_commit": meta["commit"],
                     "history": meta["history"], "model": meta["hashes"]["data/model_params.json"],
                     "run": meta["run"], "attempt": meta["attempt"], "proof_time": completed,
                     "result": grade(forecast, outcomes.get(key))})
    index = {"day": day, "target": len(targets)}
    for group in ("official", "reference"):
        grouped = [r for r in rows if r["group"] == group]
        index[group] = tally(grouped)
        index[group]["pre"] = sum(r["forecast"]["mode"] == "pre" for r in grouped)
        index[group]["live"] = sum(r["forecast"]["mode"] == "live" for r in grouped)
    checked_write(daily_path, {**index, "races": rows, "outcomes": {k: v for k, v in outcomes.items() if k in selected}})
    return index


def settle(ledger, day):
    cache = {}
    recent = (date.fromisoformat(day) - timedelta(days=7)).isoformat()
    for app in APPS:
        folder = ledger / "observations" / app
        if not folder.is_dir():
            continue
        index_path = ledger / app / "index.json"
        prior = json.loads(index_path.read_bytes())["days"] if index_path.is_file() else []
        summaries = {row["day"]: row for row in prior}
        for path in sorted(folder.iterdir()):
            if recent <= path.name <= day and path.is_dir():
                summaries[path.name] = settle_day(ledger, app, path, cache)
        checked_write(index_path, {"days": [summaries[d] for d in sorted(summaries, reverse=True)]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["capture", "settle"])
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--app", choices=APPS)
    args = parser.parse_args()
    day = datetime.now(JST).date().isoformat()
    if args.mode == "settle":
        settle(args.ledger, day)
    else:
        try:
            capture(args.ledger, day, args.app, int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"]))
        except (OSError, ValueError) as exc:
            print(f"::warning::Forecast capture deferred: {exc}", flush=True)
            raise SystemExit(75) from exc


if __name__ == "__main__":
    main()
