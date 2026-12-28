"""割安な複勝: settle the place bets that the page lists, with the odds saved about 4 minutes before the close.

The rule is the one of jra/place-bets.mjs (docs/turfrate-market.md): the win odds give the chance of a place, the place
odds give the payout, and a bet is listed when the product is at least 1 and the win odds are below 20. The collector
(live_odds.py) keeps both odds of every race in odds.json, and the history of the jra-odds branch holds past days.
For each day whose results are on the racecards, this adds one line to jra/data/place_record.json.

    git fetch origin jra-odds
    python3 scripts/jra/place_bets.py --output jra/data/place_record.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from official import write_json

# Keep in step with jra/place-bets.mjs.
POWER = 1.04
SECOND, THIRD = 0.83, 0.71
PAYOUT_AT = 0.269
MIN_VALUE = 1
MAX_WIN_ODDS = 20


def place_chances(win: list[float], paid: int) -> list[float]:
    """Chance of each horse to finish in the first `paid` places (2 or 3), from the win chances."""
    second, third = [p ** SECOND for p in win], [p ** THIRD for p in win]
    all_second, all_third = sum(second), sum(third)
    out = list(win)
    for i, p in enumerate(win):
        for j in range(len(win)):
            if j == i:
                continue
            both = p * second[j] / (all_second - second[i])
            out[j] += both
            if paid == 3:
                for k in range(len(win)):
                    if k not in (i, j):
                        out[k] += both * third[k] / (all_third - third[i] - third[j])
    return out


def place_values(row: dict) -> list[dict] | None:
    """Chance and value of a place bet on each horse of an index row. None unless every horse has win and place odds."""
    horses, odds = row.get("horses") or [], row.get("win_place") or {}
    win, place, paid = odds.get("win") or [], odds.get("place") or [], odds.get("paid")
    if len(horses) < 3 or len(win) != len(horses) or len(place) != 2 * len(horses) or paid not in (2, 3):
        return None
    if any(type(x) is not int or x < 10 for x in [*win, *place]):
        return None
    strength = [(10 / x) ** POWER for x in win]
    total = sum(strength)
    chances = place_chances([x / total for x in strength], paid)
    out = []
    for i, u in enumerate(horses):
        low, high = place[2 * i] / 10, place[2 * i + 1] / 10
        value = chances[i] * (low + PAYOUT_AT * (high - low))
        out.append({"u": u, "win": win[i] / 10, "low": low, "high": high, "chance": chances[i], "value": value,
                    "listed": value >= MIN_VALUE and win[i] / 10 < MAX_WIN_ODDS})
    return out


def settle(feed: dict, venues: dict) -> dict | None:
    """One day: races with odds and result, listed bets, hits and the payouts for 100 yen each. None before results."""
    races = bets = hits = back = 0
    for rid, row in feed["races"].items():
        values = place_values(row)
        card = next((r for r in venues.get(row["venue"]) or [] if r["rid"] == rid), None)
        result = (card or {}).get("result") or {}
        paid = {p["c"]: p["p"] for p in (result.get("payouts") or {}).get("複勝") or []}
        ran = {u for u, _ in result.get("starters") or []}  # Bets on a horse that did not start are refunded.
        if not values or not paid or not ran:
            continue
        races += 1
        for u in (str(v["u"]) for v in values if v["listed"] and v["u"] in ran):
            bets += 1
            hits += u in paid
            back += paid.get(u, 0)
    return {"day": feed["date"], "races": races, "bets": bets, "hits": hits, "paid": back} if races else None


def saved_days(branch: str = "origin/jra-odds") -> dict[str, dict]:
    """The last odds.json of every day in the history of the branch that is present here."""
    def git(*args):
        return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True).stdout

    days: dict[str, dict] = {}
    seen = set()
    for line in git("log", "--format=%H %s", branch, "--", "odds.json").decode().splitlines():
        commit, subject = line.split(" ", 1)
        day = re.search(r"\d{4}-\d\d-\d\d", subject)  # Every capture commits, so read one file for each day.
        if day and day[0] not in seen:
            seen.add(day[0])
            feed = json.loads(git("show", f"{commit}:odds.json"))
            days[feed["date"]] = feed
    return days


def update(record: dict, days: dict[str, dict], program: dict) -> dict:
    """Add the days whose results are known. A later run replaces a day, so late results and corrections come in."""
    kept = {d["day"]: d for d in record.get("days") or []}
    for day, feed in days.items():
        settled = settle(feed, (program.get("days") or {}).get(day) or {})
        if settled and settled["races"] >= kept.get(day, {}).get("races", 0):
            kept[day] = settled
    return {"days": [kept[day] for day in sorted(kept)]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=ROOT / "jra/data/place_record.json")
    parser.add_argument("--program", type=Path, default=ROOT / "jra/data/today_races.json")
    parser.add_argument("--branch", default="origin/jra-odds")
    args = parser.parse_args()
    before = json.loads(args.output.read_bytes()) if args.output.is_file() else {"days": []}
    after = update(before, saved_days(args.branch), json.loads(args.program.read_bytes()))
    if after != before:
        write_json(args.output, after)
    bets, hits, paid = (sum(d[key] for d in after["days"]) for key in ("bets", "hits", "paid"))
    print(f"割安な複勝: {len(after['days'])} days, {bets} bets, {hits} hits, "
          f"return {paid / bets:.1f}%" if bets else f"割安な複勝: {len(after['days'])} days, no bets yet", flush=True)


if __name__ == "__main__":
    main()
