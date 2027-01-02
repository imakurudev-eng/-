"""Read the venues' own exhibition times (lap, turn, straight) before the deadline, every day until LAST_DAY.

The nightly job reads these pages after the races (fetch_original_exh.py). On 2026-12-31 the numbers of 91 of 94 races were
out in time. The odds watch (boat_live_odds.py) runs this beside its own work. The record of the day goes to
exhibition_trial.json of the branch boat-odds, whose history keeps the earlier days. The page gets the numbers of a race
with its odds and uses them in its second forecast only (boatrace/site-exhibition.mjs).
"""
from datetime import datetime
import json
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from fetch_original_exh import KNOWN, STADIUM_TEMPLATES, parse_original_exh
from official import JST

FILE = "exhibition_trial.json"
LAST_DAY = "2027-03-31"  # by then it is to be judged whether the numbers help the forecast
LEADS = (420, 315)  # seconds before the deadline: the second reading only where the first found nothing
LAST_LEAD = 270  # then the odds of the race are due
MAX_REQUESTS = 110
GIVE_UP = 3  # races without any numbers, one after the other, after which a venue is left alone. An untimed lap counts as numbers.
PAUSE = .5


def read_page(url):
    """HTTP status and text. Status 0: no answer."""
    try:
        with urlopen(Request(url, headers={"User-Agent": "BOATRATE-Research/1.0"}), timeout=7) as reply:
            return reply.status, reply.read().decode("utf-8", errors="ignore")
    except HTTPError as exc:
        return exc.code, ""
    except Exception:
        return 0, ""


class Trial:
    def __init__(self, day, saved=None, *, read=read_page, now=lambda: datetime.now(JST), sleep=time.sleep):
        self.day, self.read, self.now, self.sleep, self.lock = day, read, now, sleep, threading.Lock()
        same = isinstance(saved, dict) and saved.get("date") == day and isinstance(saved.get("races"), dict)
        self.record = saved if same else {"date": day, "updated_at": None, "requests": 0, "races": {}}

    def repeated(self, card, values):
        """The other race of the venue that gave the same numbers: a page can still show the race before."""
        return next((key for key, row in self.record["races"].items() if key != card["key"] and row["venue"] == card["venue"]
                     and any(r["values"] == values for r in row["readings"])), None) if values else None

    def readings(self, venue):
        """What each race of the venue gave so far, in order of time: whether numbers were found."""
        rows = [row for row in self.record["races"].values() if row["venue"] == venue]
        return [any(r["values"] for r in row["readings"]) for row in sorted(rows, key=lambda row: row["readings"][0]["at"])]

    def due(self, card):
        """Whether the race is to be read now."""
        venue, lead = card["venue"], self.lead(card)
        row = self.record["races"].get(card["key"])
        if venue not in KNOWN or not LAST_LEAD < lead <= LEADS[0]:
            return False
        if row:
            if any(r["values"] for r in row["readings"]):
                return False
            if row.get("deadline") != card["deadline"]:  # put back: read again for the new deadline
                return True
            return lead <= LEADS[1] and row["readings"][-1]["lead_sec"] > LEADS[1]
        seen = self.readings(venue)
        return len(seen) < GIVE_UP or any(seen[-GIVE_UP:])

    def lead(self, card):
        deadline = datetime.fromisoformat(f"{self.day}T{card['deadline']}:00+09:00")
        return round((deadline - self.now()).total_seconds())

    def step(self, cards):
        """Read every race that is due."""
        for card in cards:
            if not self.due(card):
                continue
            if self.record["requests"] >= MAX_REQUESTS:
                return
            base, templates = STADIUM_TEMPLATES[card["venue"]]
            url = base + templates[0].format(ymd=self.day.replace("-", ""), r=card["number"], r2=f"{card['number']:02d}")
            lead, at = self.lead(card), self.now().isoformat(timespec="seconds")
            status, html = self.read(url)
            values = parse_original_exh(html) if html else None
            with self.lock:
                self.record["requests"] += 1
                self.record["updated_at"] = at
                row = self.record["races"].setdefault(card["key"], {"venue": card["venue"], "number": card["number"], "readings": []})
                row["deadline"] = card["deadline"]
                reading = {"at": at, "lead_sec": lead, "status": status, "size": len(html),
                           "named": any(word in html for word in ("まわり足", "回り足", "一周")), "values": values}
                if other := self.repeated(card, values):
                    reading.update(values=None, same_as=other)
                row["readings"].append(reading)
            print(f"{card['key']}: venue page, status {status}, {'numbers' if reading['values'] else 'no numbers'}, lead {lead}s", flush=True)
            self.sleep(PAUSE)

    def attach(self, feed):
        """Give the races with odds their numbers, if all of them are known. The forecast has weights for all three."""
        with self.lock:
            for key, row in feed["races"].items():
                for reading in self.record["races"].get(key, {}).get("readings", ()):
                    if reading["values"] and all(boat and None not in boat for boat in reading["values"]):
                        row["site"] = reading["values"]

    def text(self):
        with self.lock:
            return json.dumps(self.record, ensure_ascii=False, separators=(",", ":")) if self.record["races"] else None

    def watch(self, cards):
        while True:
            try:
                self.step(cards)
            except Exception as exc:  # The odds matter more.
                print(f"::warning::Exhibition trial: {exc!r}", flush=True)
            self.sleep(10)


def start(day, folder, cards):
    """The running trial, or None after its last day."""
    if day > LAST_DAY:
        return None
    try:
        saved = json.loads((folder / FILE).read_bytes())
    except (OSError, ValueError):
        saved = None
    trial = Trial(day, saved)
    threading.Thread(target=trial.watch, args=(cards,), daemon=True).start()
    print(f"Exhibition trial started ({trial.record['requests']} pages read so far)", flush=True)
    return trial
