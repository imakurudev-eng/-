"""Temporary: read the live JRA odds pages with the repaired code. Reads only."""
import base64, gzip, json, sys, time
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import fetch_jra as jra
import live_odds as odds
program = json.loads(Path("jra/data/today_races.json").read_bytes())
for day in ("2026-12-26", "2026-12-27"):
    cards = odds.build_race_cards(program, day)
    found = odds.discover_odds3t_cnames(day, cards)
    print("discover", day, len(found), "/", len(cards), sorted(set(c["rid"] for c in cards) - set(found)))
    for card in [c for c in cards if c["number"] in ((11,) if day.endswith("26") else (1, 11))]:
        name = found.get(card["rid"])
        if not name:
            continue
        time.sleep(1)
        page, at = odds.fetch_odds3t(name)
        parsed = odds.parse_jra_odds3t(page, cname=name)
        print("PAGE", card["rid"], card["venue"], card["number"], name, len(page or ""), at.isoformat())
        print("  parsed", parsed and {k: v for k, v in parsed.items() if k not in ("t", "names")}, "lineup", odds.lineup_matches(card, parsed or {}), "card", card["start_time"], card["deadline"])
        blob = base64.b64encode(gzip.compress((page or "").encode())).decode()
        for i in range(0, len(blob), 8000):
            print("BLOB", card["rid"], blob[i:i + 8000])
