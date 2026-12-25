"""Run the odds watch and start a v7 capture every 20 minutes, both from one waiting job.

GitHub drops most scheduled runs, so a job that is already up starts the captures. They end with the
window in v7-protocol.json; then boat-odds.yml can call scripts/boat_live_odds.py itself again.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parents[2]
CONFIG = json.loads(Path(__file__).with_name("v7-protocol.json").read_bytes())
PROGRAM = "boatrace/data/today_races.json"
ODDS = ".work/boat-odds"
MINUTES = (12, 32, 52)
FIRST, LAST = "08:12", "22:32"
CUTOFF = timedelta(minutes=2)  # LIVE_MINUTES in v7_protocol.py: a later forecast is not recorded
SHIFT = timedelta(hours=5.2)


def capture_times(now, config=CONFIG):
    """The day's capture times (JST), none outside the locked window."""
    day = now.astimezone(JST).replace(hour=0, minute=0, second=0, microsecond=0)
    if not config["start"] <= day.date().isoformat() <= config["end"]:
        return []
    times = [day + timedelta(hours=h, minutes=m) for h in range(24) for m in MINUTES]
    return [t for t in times if FIRST <= t.strftime("%H:%M") <= LAST]


def pace(now, sleep, dispatch, last_deadline, captured_since, ready, stop, config=CONFIG):
    """Start the day's captures until `stop`. Return whether the next shift has any left."""
    times = capture_times(now(), config)
    due = [t for t in times if t > now()]
    passed = [t for t in times if t <= now()]
    if passed and not captured_since(passed[-1]):  # It fell between two shifts.
        due.insert(0, passed[-1])
    end, ask, asked = None, now(), False
    while due and not (end := last_deadline()):
        at = now()
        due = [t for t in due if t > at]  # A capture without a program would be empty.
        if not due or at >= stop:
            return bool(due)
        if at >= ask:
            print("::warning::Today's BOAT RACE program is not published. Requesting the morning run", flush=True)
            dispatch("daily-pipeline.yml", "-f", "phase=morning")
            asked, ask = True, due[0]
        sleep(max(1, min(300, (min(ask, stop) - now()).total_seconds() + 1)))
    ready()
    if asked:
        # A run dispatched with GITHUB_TOKEN starts no workflow_run, so start its follower here.
        dispatch("race-records.yml")
    for t in due:
        if max(t, now()) > end - CUTOFF:
            return False
        if t > stop:
            return True
        sleep(max(0, (t - now()).total_seconds()) + 1)
        dispatch("race-shadow.yml", "-f", "mode=boat")
    return False


def keep(task, now, sleep, stop):
    """Run a task, again a minute after each failure. Return its result, or None if the shift ends on a failure."""
    while True:
        try:
            return task()
        except Exception as exc:
            traceback.print_exc()
            print(f"::error::{exc!r}", flush=True)
            if now() + timedelta(minutes=1) >= stop:
                return None
            sleep(60)


def run_odds(hours):
    """Run the odds watch on the newest published odds. Return whether it has finished the day."""
    subprocess.run("rm -f .git/index.lock && timeout 90 git fetch -q origin boat-odds && git reset -q --hard FETCH_HEAD",
                   shell=True, cwd=ROOT / ODDS)
    with tempfile.NamedTemporaryFile() as output:
        subprocess.run(
            [sys.executable, "-u", "scripts/boat_live_odds.py", "--publish", ODDS, "--max-hours", f"{hours:.4f}"],
            cwd=ROOT, env={**os.environ, "GITHUB_OUTPUT": output.name}, timeout=hours * 3600 + 600, check=True)
        return b"finished=true" in output.read()


def last_deadline():
    """Last deadline of today's program in this checkout or on main. None while it is not published."""
    today = datetime.now(JST).date().isoformat()

    def read(raw):
        program = json.loads(raw)
        if program["date"] != today:
            return None
        clocks = [race[1] for races in program["venues"].values() for race in races if race[1]]
        return datetime.fromisoformat(f"{today}T{max(clocks)}:00+09:00")

    try:
        if end := read((ROOT / PROGRAM).read_bytes()):
            return end
        raw = subprocess.check_output(["gh", "api", "-H", "Accept: application/vnd.github.raw+json",
                                       f"repos/{{owner}}/{{repo}}/contents/{PROGRAM}?ref=main"], timeout=30)
        if end := read(raw):
            (ROOT / PROGRAM).write_bytes(raw)  # The odds watch reads this file.
        return end
    except Exception as exc:
        print(f"::warning::Could not read the published program: {exc}", flush=True)
        return None


def captured_since(t):
    """Whether a capture was started after `t`. When unknown, start one: the last forecast of a race counts."""
    try:
        latest = subprocess.check_output(
            ["gh", "api", "repos/{owner}/{repo}/actions/workflows/race-shadow.yml/runs?event=workflow_dispatch&per_page=1",
             "--jq", ".workflow_runs[0].created_at"], timeout=30, text=True)
        return datetime.fromisoformat(latest.strip()) >= t
    except Exception as exc:
        print(f"::warning::Could not read the latest capture: {exc}", flush=True)
        return False


def dispatch(workflow, *args):
    print(datetime.now(JST).strftime("%H:%M"), workflow, flush=True)
    try:
        sent = subprocess.run(["gh", "workflow", "run", workflow, "--ref", "main", *args], timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        sent = False
    if not sent:
        print(f"::warning::Could not dispatch {workflow}", flush=True)


def main():
    def now():
        return datetime.now(UTC)

    def captures():
        try:
            return pace(now, time.sleep, dispatch, last_deadline, captured_since, ready.set, stop)
        finally:
            ready.set()

    def odds():
        hours = (stop - now()).total_seconds() / 3600
        return hours > 0 and run_odds(hours)

    stop = now() + SHIFT
    ready = threading.Event()  # today's program is published, or it cannot be awaited
    left = []
    clock = threading.Thread(target=lambda: left.append(keep(captures, now, time.sleep, stop)), daemon=True)
    clock.start()
    ready.wait()
    finished = keep(odds, now, time.sleep, stop)
    clock.join()
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"finished={str(finished is True and left == [False]).lower()}", file=output)
    if None in (finished, *left):  # Show the failure on the run. No job follows a failed window 3, so ask for one.
        dispatch("boat-odds.yml", "-f", "watch=true")
        sys.exit(1)


if __name__ == "__main__":
    main()
