"""One-day trial: do the venues show their own exhibition times (lap, turn, straight) before the deadline?

The nightly job reads these pages after the races (fetch_original_exh.py). A forecast could use them only if they are out in
time. The odds watch (boat_live_odds.py) runs this beside its own work on TRIAL_DAY alone. The record goes to
exhibition_trial.json of the branch boat-odds. No page and no forecast reads it.
"""
from datetime import datetime
import json
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from fetch_original_exh import STADIUM_TEMPLATES, parse_original_exh
from official import JST

FILE = "exhibition_trial.json"
TRIAL_DAY = "2026-12-31"
KNOWN = {"06", "08", "10", "11", "14", "19", "20", "21", "23", "24"}  # venues whose numbers the nightly job has found
LEADS = (420, 315)  # seconds before the deadline: the second reading only where the first found nothing
LAST_LEAD = 270  # then the odds of the race are due
MAX_REQUESTS = 110
GIVE_UP = 3  # races without numbers, one after the other, after which a venue is left alone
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

    def readings(self, venue):
        """What each race of the venue gave so far, in order of time: whether numbers were found."""
        rows = [row for row in self.record["races"].values() if row["venue"] == venue]
        return [any(r["values"] for r in row["readings"]) for row in sorted(rows, key=lambda row: row["readings"][0]["at"])]

    def due(self, card):
        """Whether the race is to be read now."""
        venue, lead = card["venue"], self.lead(card)
        row = self.record["races"].get(card["key"])
        if venue not in STADIUM_TEMPLATES or not LAST_LEAD < lead <= LEADS[0]:
            return False
        if row:
            found = any(r["values"] for r in row["readings"])
            return venue in KNOWN and not found and lead <= LEADS[1] and row["readings"][-1]["lead_sec"] > LEADS[1]
        seen = self.readings(venue)
        if venue not in KNOWN and seen:
            return seen[-1]  # one look at a venue that never gave numbers, unless there are some
        return len(seen) < GIVE_UP or any(seen[-GIVE_UP:])

    def lead(self, card):
        deadline = datetime.fromisoformat(f"{self.day}T{card['deadline']}:00+09:00")
        return round((deadline - self.now()).total_seconds())

    def step(self, cards):
        """Read every race that is due."""
        for card in cards:
            if not self.due(card):
                continue
            base, templates = STADIUM_TEMPLATES[card["venue"]]
            for number, template in enumerate(templates):
                if self.record["requests"] >= MAX_REQUESTS:
                    return
                url = base + template.format(ymd=self.day.replace("-", ""), r=card["number"], r2=f"{card['number']:02d}")
                lead, at = self.lead(card), self.now().isoformat(timespec="seconds")
                status, html = self.read(url)
                values = parse_original_exh(html) if html else None
                with self.lock:
                    self.record["requests"] += 1
                    self.record["updated_at"] = at
                    row = self.record["races"].setdefault(card["key"], {"venue": card["venue"], "number": card["number"], "readings": []})
                    row["deadline"] = card["deadline"]
                    row["readings"].append({"at": at, "lead_sec": lead, "page": number, "status": status, "size": len(html),
                                            "named": "まわり足" in html or "一周" in html, "values": values})
                print(f"{card['key']}: venue page {number}, status {status}, {'numbers' if values else 'no numbers'}, lead {lead}s", flush=True)
                self.sleep(PAUSE)
                if values or card["venue"] in KNOWN:
                    break  # the first address is the one that works at the known venues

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
    """The running trial, or None on any other day."""
    if day != TRIAL_DAY:
        return None
    try:
        saved = json.loads((folder / FILE).read_bytes())
    except (OSError, ValueError):
        saved = None
    trial = Trial(day, saved)
    threading.Thread(target=trial.watch, args=(cards,), daemon=True).start()
    print(f"Exhibition trial started ({trial.record['requests']} pages read so far)", flush=True)
    return trial
