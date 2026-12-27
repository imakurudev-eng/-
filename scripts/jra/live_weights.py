"""Collect JRA race-day weights and win odds from official racecards, without any result requests."""

import argparse
import gzip
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

import fetch_jra as jra
from data_branch import push_json_feed, timestamp
from official import write_json

CARDS = Path("jra/data/today_races.json")
INTERVAL = 300
LEAD = timedelta(minutes=75)
MAX_HOURS = 5.2
CARD_RELOAD_SEC = 30 * 60


def scheduled(day, card):
    return datetime.fromisoformat(f"{day}T{card['time']}+09:00")


def current_start(day, card, feed):
    row = feed["races"].get(card["rid"])
    if row and row.get("previous_time") == card["time"] and row["dcn"] == card["dcn"]:
        return scheduled(day, row)
    return scheduled(day, card)


def watch_from(day, cards):
    # The 07:23 JST job should cover the first 09:40 race even when it starts on time.
    return scheduled(day, cards[0]) - LEAD - timedelta(minutes=90)


def write_github_output(name, value):
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with Path(out_path).open("a", encoding="utf-8") as fh:
        fh.write(f"{name}={value}\n")


def load_cards(day, path=CARDS, *, latest=False):
    local = json.loads(path.read_bytes()) if path.is_file() else {}
    program = (local.get("days") or {}).get(day, {})
    if latest or not program:
        try:
            raw = subprocess.check_output(
                [
                    "gh", "api", "-H", "Accept: application/vnd.github.raw+json",
                    "repos/{owner}/{repo}/contents/jra/data/today_races.json?ref=main",
                ],
                timeout=15,
            )
            remote = json.loads(raw)
            remote_prog = (remote.get("days") or {}).get(day, {})
            if remote_prog:
                program = remote_prog
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return sorted((r for races in program.values() for r in races if r.get("time") and r.get("dcn")),
                  key=lambda r: r["time"])


def observation(day, card, parsed, fetched, body_sha):
    """Require the same race and the full set of runners or explicit withdrawals."""
    header, entries, _ = parsed
    if (header["race_date"] != day or header["race_id"] != card["rid"]
            or header["denma_cname"] != card["dcn"]
            or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", header["start_time"])):
        return None
    field = {h["u"]: h["hid"] for h in card["horses"]}
    scratches = [[h["u"], h["reason"]] for h in header.get("scratched", [])]
    runners = []
    for horse in entries:
        u, hid = horse["umaban"], horse["horse_id"]
        if not hid or field.get(u) != hid:
            return None
        hw = horse["horse_weight"]
        diff = horse["weight_diff"]
        if hw is not None and not 340 <= hw <= 640:
            return None
        if diff is not None and (hw is None or abs(diff) > 150):
            return None
        runners.append([u, hid, hw, diff])

    numbers = [r[0] for r in runners + scratches]
    expected = set(field) | {h["u"] for h in card.get("scratched", [])}
    if len(runners) < 2 or len(numbers) != len(expected) or set(numbers) != expected:
        return None
    row = {
        "dcn": card["dcn"], "time": header["start_time"], "fetched_at": fetched,
        "deadline": header.get("deadline"), "body_sha256": body_sha,
        "runners": runners, "scratched": scratches,
        "market": [[horse["odds"], horse["pop"]] for horse in entries],  # in the order of the runners
    }
    if row["time"] != card["time"]:
        row["previous_time"] = card["time"]
    return row


def request_card(day, card):
    page = jra.jra_request("/JRADB/accessD.html", card["dcn"], retries=2, pause=0.8)
    if not page:
        return None
    fetched = jra._utc_now_iso()
    parsed = jra.parse_jra_denma(card["dcn"], page)
    if not parsed:
        return None
    return observation(day, card, parsed, fetched, jra._TLS.denma_body_sha)


def due(start, now, previous):
    if not now < start <= now + LEAD:
        return False
    if not previous or any(row[2] is None for row in previous["runners"]):
        return True
    # Check corrections and late withdrawals without requesting each race every cycle.
    last = datetime.fromisoformat(previous["fetched_at"])
    return any(last < start - timedelta(minutes=m) <= now for m in (25, 8, 3))


def update(day, cards, feed):
    for card in cards:
        start = current_start(day, card, feed)
        previous = feed["races"].get(card["rid"])
        if card.get("result") or not due(start, datetime.now(jra.JST), previous):
            continue
        try:
            row = request_card(day, card)
            if row:
                cutoff = scheduled(day, row)
                if row["deadline"]:
                    cutoff = min(cutoff, scheduled(day, {"time": row["deadline"]}))
                if datetime.fromisoformat(row["fetched_at"]) >= cutoff:
                    continue
        except (ValueError, KeyError, IndexError) as exc:
            print(f"::warning::Invalid JRA card {card['rid']}: {exc}")
            continue
        if not row:
            print(f"::warning::No matching pre-race card for {card['rid']}")
            continue
        if previous:
            # Never resurrect a withdrawn runner or replace known weights with blanks.
            if not {r[0] for r in row["runners"]} <= {r[0] for r in previous["runners"]}:
                continue
            known = {r[0] for r in previous["runners"] if r[2] is not None}
            if row["scratched"] == previous["scratched"] and any(
                u in known and hw is None for u, _, hw, _ in row["runners"]
            ):
                continue
        feed["races"][card["rid"]] = row
        print(card["rid"], row["fetched_at"], sum(r[2] is not None for r in row["runners"]),
              "/", len(row["runners"]), flush=True)


def needs_record(day, previous, row, now):
    # A refresh of the same observation (including a new page hash) is not a new prediction.
    if previous and all(row.get(k) == previous.get(k) for k in ("runners", "time", "deadline")):
        return False
    runners = row["runners"]
    if row["scratched"] or not 5 <= len(runners) <= 18 or any(r[2] is None for r in runners):
        return False
    cutoff = scheduled(day, row) - timedelta(minutes=15)
    if row.get("deadline") and scheduled(day, {"time": row["deadline"]}) <= cutoff:
        return False
    return datetime.fromisoformat(row["fetched_at"]) <= now < cutoff


def _merge_weight_row(mine, theirs):
    """Keep the newer valid weight observation without resurrecting scratched runners or losing known weights."""
    newer, older = (theirs, mine) if timestamp(theirs.get("fetched_at")) > timestamp(mine.get("fetched_at")) else (mine, theirs)
    newer_u = {r[0] for r in newer.get("runners") or []}
    older_u = {r[0] for r in older.get("runners") or []}
    if not newer_u <= older_u:
        return older
    older_known = {r[0] for r in older.get("runners") or [] if r[2] is not None}
    if newer.get("scratched") == older.get("scratched") and any(
        u in older_known and hw is None for u, _, hw, _ in newer.get("runners") or []
    ):
        return older
    return newer


def publish(path, feed, before, notify, *, force_push=False):
    raw = (json.dumps(feed, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if len(gzip.compress(raw, mtime=0)) >= 500 * 1024:
        raise ValueError("Weight file exceeds the publication budget")
    write_json(path, feed)

    def git(*args, check=True):
        return subprocess.run(["git", "-C", str(path.parent), *args], check=check)

    message = f"JRA racecard weights {feed['date']} [skip ci]"
    git("add", "weights.json")
    diff = git("diff", "--cached", "--quiet", check=False)
    if diff.returncode != 0:
        git("commit", "-m", message)
    elif not force_push:
        return True

    if not push_json_feed(path.parent, "jra-weights", "weights.json", feed, message, merge_row=_merge_weight_row):
        print("::warning::Failed to push jra-weights snapshot; will retry on next cycle.", flush=True)
        return False

    # Check the clock after the push. A single capture covers every race in this batch.
    now = datetime.now(jra.JST)
    if notify and any(needs_record(feed["date"], before.get(rid), row, now)
                      for rid, row in feed["races"].items()):
        try:
            subprocess.run(["gh", "workflow", "run", "race-records.yml", "--ref", "main",
                            "-f", "trigger=weights"], check=True, timeout=20)
            print("Requested race records for updated JRA weights.", flush=True)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"::warning::JRA weights published but race-records dispatch failed: {exc}", flush=True)
    return True


def recovery_needed(published, jobs, now):
    """Allow a delayed card pipeline to finish, including recent no-op successes and queued runs."""
    stamp = datetime.strptime(published, "%Y-%m-%d %H:%M JST").replace(tzinfo=jra.JST)
    if now - stamp < timedelta(minutes=90):
        return False
    for job in jobs:
        if job.get("status") != "completed":
            return False
        created = datetime.fromisoformat(job["createdAt"])
        if now - created < timedelta(minutes=30):
            return False
        if job.get("conclusion") == "success":
            done_at = datetime.fromisoformat(job.get("updatedAt") or job["createdAt"])
            if now - done_at < timedelta(minutes=90):
                return False
    return True


def check_card_publication(day, now):
    """Check the current main branch, not the old checkout of a multi-hour weight collector."""
    try:
        def read(*args):
            return subprocess.check_output(["gh", *args], text=True, timeout=15).strip()

        stamp = read("api", "-H", "Accept: application/vnd.github.raw+json",
                     "repos/{owner}/{repo}/contents/jra/data/today_races.json?ref=main",
                     "--jq", ".updated_at")
        if not recovery_needed(stamp, [], now):
            return
        jobs = json.loads(read("run", "list", "--workflow", "jra-pipeline.yml", "--branch", "main",
                               "--limit", "5", "--json", "createdAt,updatedAt,status,conclusion"))
        if not recovery_needed(stamp, jobs, now):
            return
        subprocess.run(["gh", "workflow", "run", "jra-pipeline.yml", "--ref", "main",
                        "-f", "phase=racecard"], check=True, timeout=20)
        print(f"Requested JRA racecard recovery for {day}. Previous publication: {stamp}", flush=True)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"::warning::Could not verify or request the JRA racecard refresh: {exc}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", type=Path, required=True, help="Dedicated jra-weights checkout")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--notify", action="store_true", help="Dispatch race records after timely full-field changes")
    parser.add_argument("--max-hours", type=float, default=MAX_HOURS, help="Maximum watch duration in hours")
    args = parser.parse_args()
    path = args.publish / "weights.json"
    feed = json.loads(path.read_bytes()) if path.is_file() else {}
    day = datetime.now(jra.JST).date().isoformat()
    cards = load_cards(day)
    if not cards:
        print("No JRA races published for today.")
        write_github_output("finished", "true")
        return
    if feed.get("date") != day or not isinstance(feed.get("races"), dict):
        feed = {"date": day, "races": {}}
    now = datetime.now(jra.JST)
    if args.once and not any(due(current_start(day, r, feed), now, None) for r in cards):
        # A manually requested smoke check outside racing hours does not publish late data.
        row = request_card(day, cards[0])
        if not row:
            raise RuntimeError("JRA weight parser check failed")
        print("Official card check:", cards[0]["rid"], len(row["runners"]), "runners")
        write_github_output("finished", "true")
        return
    if now < watch_from(day, cards):
        write_github_output("finished", "true")
        return

    next_card_check = 0.0
    next_card_reload = time.monotonic() + CARD_RELOAD_SEC
    pending_push = False
    pending_before = None
    stop = time.monotonic() + args.max_hours * 3600
    while time.monotonic() < stop:
        now = datetime.now(jra.JST)
        if now.date().isoformat() != day:
            break
        remaining = [current_start(day, card, feed) for card in cards if not card.get("result")]
        if not remaining or now >= max(remaining):
            if pending_push:
                publish(path, feed, pending_before or {}, args.notify, force_push=True)
            write_github_output("finished", "true")
            return
        wait = (min(start for start in remaining if start > now) - LEAD - now).total_seconds()
        if wait > 0 and not args.once:
            sleep_for = max(0.0, min(wait, CARD_RELOAD_SEC, stop - time.monotonic()))
            if sleep_for > 0:
                time.sleep(sleep_for)
            if time.monotonic() >= next_card_reload:
                refreshed = load_cards(day, latest=True)
                if refreshed:
                    cards = refreshed
                next_card_reload = time.monotonic() + CARD_RELOAD_SEC
            continue
        cycle = time.monotonic()
        if cycle >= next_card_reload:
            refreshed = load_cards(day, latest=True)
            if refreshed:
                cards = refreshed
            next_card_reload = cycle + CARD_RELOAD_SEC
        before = feed["races"].copy()
        update(day, cards, feed)
        changed = feed["races"] != before
        if changed or pending_push:
            notify_before = pending_before if pending_push and pending_before is not None else before
            pushed = publish(path, feed, notify_before, args.notify, force_push=pending_push)
            if pushed:
                pending_push = False
                pending_before = None
            else:
                if not pending_push:
                    pending_before = before
                pending_push = True
        if args.once:
            write_github_output("finished", "true")
            return
        if jra._RATE_BLOCKED:
            if pending_push:
                publish(path, feed, pending_before or {}, args.notify, force_push=True)
            now = datetime.now(jra.JST)
            still_left = any(current_start(day, card, feed) > now for card in cards if not card.get("result"))
            write_github_output("finished", "false" if still_left else "true")
            return
        if args.notify and cycle >= next_card_check:
            check_card_publication(day, datetime.now(jra.JST))
            next_card_check = cycle + 15 * 60
        # Align the last check with T-3 even when a five-minute cycle would miss it.
        delay = cycle + INTERVAL - time.monotonic()
        now = datetime.now(jra.JST)
        for start in remaining:
            until_last = (start - now).total_seconds() - 180
            if 0 < until_last < delay:
                delay = until_last
        budget = stop - time.monotonic()
        if budget <= 1:
            break
        time.sleep(max(1.0, min(delay, budget)))

    if pending_push:
        publish(path, feed, pending_before or {}, args.notify, force_push=True)
    now = datetime.now(jra.JST)
    remaining = [current_start(day, card, feed) for card in cards if not card.get("result")]
    done = not remaining or now >= max(remaining) or now.date().isoformat() != day
    write_github_output("finished", "true" if done else "false")


if __name__ == "__main__":
    main()

