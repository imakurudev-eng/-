"""Refetch missing JRA payouts for explicit race dates. Dry run by default."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date
import hashlib
from itertools import permutations
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fetch_jra import JYO_MAP, UA, _utc_now_iso, cname_to_race_id, parse_jra_result, strip_tags, write_json

RESULT_URL = "https://www.jra.go.jp/JRADB/accessS.html"


def official_payouts(raw: bytes, cname: str, day: str, race_id: str, podium: list[tuple[int, int]]) -> dict:
    identity = cname_to_race_id(cname)
    if not identity or identity[:2] != (race_id, day):
        raise ValueError("stored race/source mismatch")
    _, _, venue, meeting, meeting_day, number = identity
    page = raw.decode("cp932")
    header = re.search(r'<div class="race_header">(.*?)</caption>', page, re.S)
    if not header:
        # The official result header is followed by the results table.
        header = re.search(r'<div class="race_header">(.*?)<table', page, re.S)
    if not header:
        raise ValueError("official race header missing")
    event = date.fromisoformat(day)
    meeting_label = f"{meeting}回{JYO_MAP[venue][0]}{meeting_day}日"
    if (f"{event.year}年{event.month}月{event.day}日" not in strip_tags(header[1])
        or meeting_label not in strip_tags(header[1])
        or not re.search(rf'race_num_{number}\.png"', header[1])):
        raise ValueError("official page race identity mismatch")
    result = parse_jra_result(cname, page)
    if not result:
        raise ValueError("official result unavailable")
    actual = sorted((e["finish"], e["umaban"]) for e in result[1] if 1 <= (e["finish"] or 99) <= 3)
    if actual != sorted(podium) or len(actual) < 3:
        raise ValueError("official podium mismatch")
    expected = {"-".join(str(n) for _, n in three) for three in permutations(actual, 3)
                if [rank for rank, _ in three] == [rank for rank, _ in actual[:3]]}
    pays = json.loads(result[0]["payload"])["payouts"]
    codes = [p["c"] for p in pays.get("3連単", [])]
    if set(codes) != expected or len(codes) != len(expected):
        raise ValueError("incomplete or inconsistent official trifecta payouts")
    return pays


def verify_trifectas(db, dates, expected):
    """Check all races on the requested dates, including previously populated rows."""
    records = []
    for day in sorted(dates):
        rows = db.execute("SELECT race_id,payload FROM races WHERE race_date=? ORDER BY race_id", (day,))
        for rid, payload in rows:
            tickets = json.loads(payload).get("payouts", {}).get("3連単")
            if not tickets:
                raise RuntimeError(f"Missing trifecta for {rid}")
            records.append([day, rid, tickets])
    encoded = json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
    actual = hashlib.sha256(encoded).hexdigest()
    if not records or actual != expected:
        raise RuntimeError(f"Official trifecta digest mismatch: {len(records)} races, sha256={actual}")
    print(f"Verified {len(records)} races, trifectas sha256={actual}", flush=True)


def repair(args, db):
    cards = json.loads(args.cards.read_bytes()) if args.cards else None
    targets = []
    for day in args.date:
        if cards:
            for races in cards.get("days", {}).get(day, {}).values():
                for race in races:
                    result = race.get("result")
                    if result and not result.get("payouts", {}).get("3連単"):
                        podium = [(p["fin"], p["u"]) for p in result["podium"]]
                        targets.append((day, race["rid"], result, podium, None))
        if db:
            rows = db.execute("SELECT race_id,payload FROM races WHERE race_date=? ORDER BY race_id", (day,))
            for rid, payload in rows:
                result = json.loads(payload)
                if not result.get("payouts", {}).get("3連単"):
                    podium = db.execute("SELECT finish,umaban FROM entries WHERE race_id=? AND finish BETWEEN 1 AND 3",
                                        (rid,)).fetchall()
                    targets.append((day, rid, result, podium, payload))

    if args.race_id:
        targets = [t for t in targets if t[1] in args.race_id]
    if args.expected_trifectas_sha256 and len(targets) > args.limit:
        raise RuntimeError("Missing races exceed the approved repair limit.")
    distinct = sorted({(t[0], t[1]) for t in targets})[:args.limit]
    db_updates = []
    cards_changed = 0
    unresolved = 0
    for index, (day, rid) in enumerate(distinct):
        found = [t for t in targets if t[:2] == (day, rid)]
        cname = next((r.get("result_cname") for _, _, r, _, _ in found if r.get("result_cname")), "")
        try:
            if not cname.startswith("pw01sde") or (cname_to_race_id(cname) or ())[:2] != (rid, day):
                raise ValueError("missing official result reference")
            if args.pause:
                time.sleep(args.pause)
            request = Request(RESULT_URL, data=urlencode({"cname": cname}).encode(),
                              headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded"})
            with urlopen(request, timeout=15) as response:
                if response.url != RESULT_URL:
                    raise ValueError("unexpected official result URL")
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("oversized official response")
            for _, _, target, podium, original in found:
                pays = official_payouts(raw, cname, day, rid, podium)
                # Use official values for absent ticket types. Existing values remain intact.
                merged = {**pays, **{k: v for k, v in target.get("payouts", {}).items() if v}}
                target["payouts"] = merged
                if original is None:
                    cards_changed += 1
                else:
                    db_updates.append((json.dumps(target, ensure_ascii=False, separators=(",", ":")), rid, original))
            print(json.dumps({"race_id": rid, "date": day, "cname": cname, "url": RESULT_URL,
                              "fetched_at": _utc_now_iso(), "sha256": hashlib.sha256(raw).hexdigest(),
                              "trifecta": pays["3連単"]}, ensure_ascii=False), flush=True)
        except OSError as exc:
            unresolved += len(distinct) - index
            print(f"Stopped after request failure for {rid}: {exc}", flush=True)
            break
        except (ValueError, KeyError) as exc:
            unresolved += 1
            print(f"Unresolved {rid}: {exc}", flush=True)
    if args.apply and db is not None:
        if args.expected_trifectas_sha256 and len(db_updates) != len(targets):
            raise RuntimeError("Incomplete official responses. No history changes applied.")
        with db:
            for update in db_updates:
                if db.execute("UPDATE races SET payload=? WHERE race_id=? AND payload=?", update).rowcount != 1:
                    raise RuntimeError("History changed concurrently. No history changes applied.")
            # Verify before committing; a missing row or a changed payout rolls back the entire batch.
            if args.expected_trifectas_sha256:
                verify_trifectas(db, args.date, args.expected_trifectas_sha256)
    if args.apply and cards_changed:
        if args.cards.read_bytes() != args.initial_cards:
            raise RuntimeError("Racecard changed concurrently. No racecard changes applied.")
        write_json(args.cards, cards)
    print(f"{'Applied' if args.apply else 'Dry run'}: cards={cards_changed}; history={len(db_updates)}; "
          f"unresolved={unresolved}; targeted_races={len(distinct)}", flush=True)
    return len(db_updates)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    store = parser.add_mutually_exclusive_group(required=True)
    store.add_argument("--cards", type=Path, help="Existing racecard JSON")
    store.add_argument("--db", type=Path, help="Existing SQLite history")
    parser.add_argument("--date", action="append", required=True, type=lambda s: date.fromisoformat(s).isoformat())
    parser.add_argument("--race-id", action="append", help="Further restrict repair to these race IDs")
    parser.add_argument("--limit", type=int, default=36)
    parser.add_argument("--pause", type=float, default=1.0)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-trifectas-sha256",
                        help="Require all official trifectas on the specified dates to match before committing")
    args = parser.parse_args()
    args.date = sorted(set(args.date))
    if not 1 <= args.limit <= 120 or args.pause < 1:
        parser.error("limit must be 1–120 and pause at least one second")
    if args.expected_trifectas_sha256 is not None and (
        not args.db or not args.apply or args.race_id or not re.fullmatch("[0-9a-f]{64}", args.expected_trifectas_sha256)
    ):
        parser.error("expected digest requires --db --apply, whole dates and 64 lowercase hex characters")
    if args.db:
        with closing(sqlite3.connect(args.db.resolve().as_uri() + ("?mode=rw" if args.apply else "?mode=ro"), uri=True)) as db:
            changed = repair(args, db)
        if args.expected_trifectas_sha256 and os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print(f"updated={changed}", file=output)
    else:
        args.initial_cards = args.cards.read_bytes()
        repair(args, None)


if __name__ == "__main__":
    main()
