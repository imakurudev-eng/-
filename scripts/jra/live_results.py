"""Refresh only completed JRA events. This branch is display/settlement data, never a model input."""
import argparse
from datetime import datetime, timedelta
import gzip
import json
import os
from pathlib import Path
import subprocess
import time

if __package__:
    from . import fetch_jra as jra
else:
    import fetch_jra as jra
from data_branch import push_json_feed, timestamp
from official import write_json

CARDS = Path("jra/data/today_races.json")
DEFAULT_MAX_HOURS = 3.0


def write_github_output(name, value):
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with Path(out_path).open("a", encoding="utf-8") as fh:
        fh.write(f"{name}={value}\n")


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
    first = datetime.fromisoformat(row.get("first_fetched_at") or row["fetched_at"])
    recheck_at = max(start + timedelta(minutes=35), first + timedelta(minutes=25))
    return fetched < recheck_at <= now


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
            prev_row = feed["races"].get(rid) or {}
            old = prev_row.get("result")
            result = jra.keep_verified_payouts(result, old)
            first_fetched = prev_row.get("first_fetched_at") or prev_row.get("fetched_at") or stamp
            feed["races"][rid] = {
                "result": result,
                "fetched_at": stamp,
                "first_fetched_at": first_fetched,
                "venue": venue,
                "number": card["rno"],
                "body_sha256": jra._TLS.result_body_sha,
            }
            print(f"Verified {day} {venue} {card['rno']}R at {stamp}", flush=True)
            changed = True
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            print(f"::warning::Skipping invalid result {rid}: {exc}")
    return changed


def _merge_result_row(mine, theirs):
    """Merge two verified result rows, preferring newer fetch while retaining verified payouts and first_fetched_at."""
    newer, older = (theirs, mine) if timestamp(theirs.get("fetched_at")) > timestamp(mine.get("fetched_at")) else (mine, theirs)
    merged_result = jra.keep_verified_payouts(newer["result"], older.get("result"))
    first_candidates = [
        s for s in (
            mine.get("first_fetched_at"), mine.get("fetched_at"),
            theirs.get("first_fetched_at"), theirs.get("fetched_at"),
        ) if s
    ]
    out = dict(newer, result=merged_result)
    if first_candidates:
        out["first_fetched_at"] = min(first_candidates, key=timestamp)
    return out


def publish(path, feed, *, force_push=False):
    raw = (json.dumps(feed, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if len(gzip.compress(raw, mtime=0)) >= 500 * 1024:
        raise ValueError("JRA results exceed the publication limit")
    write_json(path, feed)

    def git(*args, check=True):
        return subprocess.run(["git", "-C", str(path.parent), *args], check=check)

    message = f"Verified JRA results {feed['date']} [skip ci]"
    git("add", "results.json")
    diff = git("diff", "--cached", "--quiet", check=False)
    if diff.returncode != 0:
        git("commit", "-m", message)
    elif not force_push:
        return True

    if not push_json_feed(path.parent, "jra-results", "results.json", feed, message, merge_row=_merge_result_row):
        print("::warning::Failed to push jra-results snapshot; will retry on next cycle.", flush=True)
        return False
    return True


def _all_done(day, venues, feed, now, hard_end):
    if now >= hard_end or now.date().isoformat() != day:
        return True
    for cards in venues.values():
        for card in cards:
            if not card.get("time"):
                continue
            row = feed["races"].get(card["rid"])
            if not row or not row["result"].get("payouts", {}).get("3連単"):
                return False
            start = datetime.fromisoformat(day + "T" + card["time"] + "+09:00")
            first = datetime.fromisoformat(row.get("first_fetched_at") or row["fetched_at"])
            recheck_at = max(start + timedelta(minutes=35), first + timedelta(minutes=25))
            if datetime.fromisoformat(row["fetched_at"]) < recheck_at:
                return False
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", type=Path, required=True)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--max-hours", type=float, default=DEFAULT_MAX_HOURS)
    args = parser.parse_args()
    now = datetime.now(jra.JST)
    day = str(now.date())
    venues = json.loads(CARDS.read_bytes())["days"].get(day)
    if not venues:
        write_github_output("finished", "true")
        return
    starts = [datetime.fromisoformat(day + "T" + card["time"] + "+09:00")
              for cards in venues.values() for card in cards if card.get("time")]
    hard_end = max(starts) + timedelta(hours=1, minutes=30) if starts else now
    if not starts or (args.watch and (now < min(starts) - timedelta(hours=2) or now > hard_end)):
        write_github_output("finished", "true")
        return
    path = args.publish / "results.json"
    feed = json.loads(path.read_bytes()) if path.exists() else {}
    if feed.get("date") != day or not isinstance(feed.get("races"), dict):
        feed = {"date": day, "races": {}}
    end = min(now + timedelta(hours=args.max_hours), hard_end)
    pending_push = False
    while True:
        now = datetime.now(jra.JST)
        if now.date().isoformat() != day:
            break
        changed = collect(day, venues, feed, now)
        if changed or pending_push:
            if changed:
                feed["updated_at"] = jra._utc_now_iso()
            pending_push = not publish(path, feed, force_push=pending_push)
        if not args.watch:
            write_github_output("finished", "true")
            return
        if jra._RATE_BLOCKED:
            if pending_push:
                publish(path, feed, force_push=True)
            done = _all_done(day, venues, feed, datetime.now(jra.JST), hard_end)
            write_github_output("finished", "true" if done else "false")
            return
        if _all_done(day, venues, feed, now, hard_end):
            if pending_push:
                publish(path, feed, force_push=True)
            write_github_output("finished", "true")
            return
        if now >= end:
            break
        remaining = (end - datetime.now(jra.JST)).total_seconds()
        if remaining <= 0:
            break
        time.sleep(min(180, remaining))
    if pending_push:
        publish(path, feed, force_push=True)
    done = _all_done(day, venues, feed, datetime.now(jra.JST), hard_end)
    write_github_output("finished", "true" if done else "false")


if __name__ == "__main__":
    main()

