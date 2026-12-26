"""Temporary: print how the odds links look on the live JRA pages. Reads only."""
import collections
import json
import re
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import fetch_jra as jra
import live_odds as odds

O, D = odds.JRA_ODDS_PATH, odds.JRA_DENMA_PATH


def show(label, html, keep=8):
    print(f"\n=== {label}: {len(html) if html else html} chars")
    if not html:
        return
    title = re.search(r"<title>(.*?)</title>", html, re.S)
    print("title:", title and jra.strip_tags(title.group(1)))
    groups = collections.defaultdict(list)
    for m in re.finditer(r"pw\d+[A-Za-z]*[0-9A-Za-z]*(?:/|%2F|&#x2F;)[0-9A-Fa-f]{2}", html):
        if m.group(0) not in groups[m.group(0)[:7]]:
            groups[m.group(0)[:7]].append(m.group(0))
    for key, found in sorted(groups.items()):
        print(key, len(found), found[:keep])
    for m in list(re.finditer(r"accessO", html))[:4]:
        print("  accessO:", " ".join(html[max(0, m.start() - 120):m.end() + 160].split()))


index = jra.jra_request(O, odds.ODDS_INDEX_CNAME)
show("index " + odds.ODDS_INDEX_CNAME, index, 20)
program = json.loads(Path("jra/data/today_races.json").read_bytes())
day = program["dates"][-1]
cards = odds.build_race_cards(program, day)
card = next(c for c in cards if c["number"] == 11 and c["venue"] == "06")
print("card", day, card["rid"], card["dcn"])
top = jra.jra_request("/")
show("top page", top, 3)
denma = jra.jra_request(D, card["dcn"])
show("denma", denma, 20)
for name in dict.fromkeys(re.findall(r"pw15[0-9A-Za-z]+/[0-9A-F]{2}", (index or "") + (denma or ""))):
    if name != odds.ODDS_INDEX_CNAME and name[:7] not in {n[:7] for n in globals().setdefault("SEEN", [])}:
        SEEN.append(name)
        page = jra.jra_request(O, name, pause=1.0)
        show("follow " + name, page, 20)
found = odds.discover_odds3t_cnames(day, cards[:3] + [card])
print("\ndiscover", found)
for rid, name in list(found.items())[:4]:
    page = jra.jra_request(O, name, pause=1.0)
    head = page[page.find('class="race_header'):][:6000]
    print("header:", jra.strip_tags(head)[:700])
    parsed = odds.parse_jra_odds3t(page, cname=name)
    print("parsed", parsed and {k: v for k, v in parsed.items() if k not in ("t", "names")},
          "lineup", odds.lineup_matches(next(c for c in cards if c["rid"] == rid), parsed or {}))
