"""Refresh only completed JRA events. This branch is display/settlement data, never a model input."""
import argparse
from datetime import datetime, timedelta
import gzip
import json
from pathlib import Path
import subprocess
import time

if __package__:
    from . import fetch_jra as jra
else:
    import fetch_jra as jra
from data_branch import push_commit
from official import write_json

CARDS = Path("jra/data/today_races.json")


def valid_result(day, venue, card, result):
    if not result:
        return False
    source = result.get("result_cname") or ""
    identity = jra.cname_to_race_id(source)
    if (not identity or not source.startswith("pw01sde") or identity[:3] != (card["rid"], day, venue)
            or identity[-1] != card["rno"]):
        return False
    allowed = {h["u"]: h["hid"] for h in card["horses"]}
    starters = result.get("starters") or []
    ids = dict(starters)
    if len(ids) != len(starters) or any(not hid or allowed.get(n) != hid for n, hid in starters):
        return False
    podium = result["podium"]
    ranks = [p["fin"] for p in podium]
    numbers = {p["u"] for p in podium}
    return (len(numbers) == len(podium) >= 3 and numbers <= ids.keys() and ranks[0] == 1
            and all(r == ranks[i-1] or r == i + 1 for i, r in enumerate(ranks)) and max(ranks) <= 3)


def due(day, card, row, now):
    if not card.get("time"):
        return False
    start = datetime.fromisoformat(day + "T" + card["time"] + "+09:00")
    if now < start + timedelta(minutes=4):
        return False
    if not row:
        return True
    fetched = datetime.fromisoformat(row["fetched_at"])
    if not row["result"].get("payouts", {}).get("3連単"):
        return now - fetched >= timedelta(minutes=8)
    return fetched < start + timedelta(minutes=35) <= now


def collect(day, venues, feed, now):
    targets = {card["rid"]: (venue, card) for venue, cards in venues.items() for card in cards
               if due(day, card, feed["races"].get(card["rid"]), now)}
    if not targets:
        return False
    links = jra.result_links({day}, 1, 0.6)
    if not links:
        print("JRA results index pending. Retaining confirmed results.")
        return False
    changed = False
    for rid, (venue, card) in targets.items():
        if jra._RATE_BLOCKED:
            break
        source = links.get(rid)
        if not source:
            continue
        html = jra.jra_request("/JRADB/accessS.html", source, retries=2, pause=0.7)
        if not html:
            continue
        stamp = jra._utc_now_iso()
        try:
            parsed = jra.parse_jra_result(source, html)
            if not parsed:
                continue
            result, _ = jra.card_result(source, parsed)
            if not valid_result(day, venue, card, result):
                continue
            old = feed["races"].get(rid, {}).get("result")
            result = jra.keep_verified_payouts(result, old)
            feed["races"][rid] = {"result": result, "fetched_at": stamp, "venue": venue,
                                   "number": card["rno"], "body_sha256": jra._TLS.result_body_sha}
            print(f"Verified {day} {venue} {card['rno']}R at {stamp}", flush=True)
            changed = True
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            print(f"::warning::Skipping invalid result {rid}: {exc}")
    return changed


def publish(path, feed):
    raw = (json.dumps(feed, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if len(gzip.compress(raw)) >= 500 * 1024:
        raise ValueError("JRA results exceed the publication limit")
    write_json(path, feed)
    for command in (["add", "results.json"], ["commit", "-m", f"Verified JRA results {feed['date']} [skip ci]"]):
        subprocess.run(["git", "-C", str(path.parent), *command], check=True)
    push_commit(path.parent, "jra-results")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", type=Path, required=True)
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    now = datetime.now(jra.JST)
    day = str(now.date())
    venues = json.loads(CARDS.read_bytes())["days"].get(day)
    if not venues:
        return
    starts = [datetime.fromisoformat(day + "T" + card["time"] + "+09:00")
              for cards in venues.values() for card in cards if card.get("time")]
    if not starts or (args.watch and (now < min(starts) - timedelta(hours=2)
                                     or now > max(starts) + timedelta(hours=1))):
        return
    path = args.publish / "results.json"
    feed = json.loads(path.read_bytes()) if path.exists() else {}
    if feed.get("date") != day:
        feed = {"date": day, "races": {}}
    end = min(now + timedelta(hours=3), max(starts) + timedelta(hours=1))
    while True:
        now = datetime.now(jra.JST)
        if now.date().isoformat() != day:
            return
        if collect(day, venues, feed, now):
            feed["updated_at"] = jra._utc_now_iso()
            publish(path, feed)
        if not args.watch or jra._RATE_BLOCKED or now >= end:
            return
        remaining = (end - datetime.now(jra.JST)).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(180, remaining))


if __name__ == "__main__":
    main()
