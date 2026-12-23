"""Dispatch a boat capture every 20 minutes, because GitHub drops most scheduled runs."""
import json
import subprocess
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
CONFIG = json.loads(Path(__file__).with_name("v7-protocol.json").read_bytes())
MINUTES = (12, 32, 52)
FIRST, LAST = "08:12", "22:32"
SHIFT = timedelta(hours=5.2)


def next_tick(now, config=CONFIG):
    """Next capture time (JST), or None once the locked window has no more."""
    t = now.astimezone(JST).replace(second=0, microsecond=0) + timedelta(minutes=1)
    while t.date().isoformat() <= config["end"]:
        if (t.minute in MINUTES and FIRST <= t.strftime("%H:%M") <= LAST
                and t.date().isoformat() >= config["start"]):
            return t
        t += timedelta(minutes=1)
    return None


def pace(now, sleep, dispatch, config=CONFIG):
    """Dispatch today's ticks for one shift, then hand over if any are left."""
    stop = now() + SHIFT
    while (t := next_tick(now(), config)) and t.date() == now().astimezone(JST).date():
        sleep(max(0, (min(t, stop) - now()).total_seconds() + 1))
        if t > stop:
            dispatch("race-shadow-pacer.yml")
            return
        dispatch("race-shadow.yml", "-f", "mode=boat")
    print("No more captures today")


def dispatch(workflow, *args):
    print(datetime.now(JST).strftime("%H:%M"), workflow, flush=True)
    done = subprocess.run(["gh", "workflow", "run", workflow, "--ref", "main", *args])
    if done.returncode:
        print(f"::warning::Could not dispatch {workflow}", flush=True)


if __name__ == "__main__":
    pace(lambda: datetime.now(UTC), time.sleep, dispatch)
