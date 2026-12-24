"""Publish today's official program from the evening run, because the morning crons run hours late."""
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from board_recovery import action

ROOT = Path(__file__).resolve().parents[1]
JST = timezone(timedelta(hours=9))
PENDING = 75  # fetch_results_and_programs.py: the official file is not out yet


def wait_seconds(now):
    """An evening run that is on time waits for the next day's program (seen out by 00:43 JST)."""
    if now.hour < 23:
        return 0
    ready = (now + timedelta(days=1)).replace(hour=0, minute=45, second=0, microsecond=0)
    return (ready - now).total_seconds()


def run(*args, check=True):
    return subprocess.run(args, cwd=ROOT, check=check).returncode


def publish(day):
    """Return True after pushing the day's program and its scores."""
    run("git", "fetch", "origin", "main")
    run("git", "merge", "--ff-only", "FETCH_HEAD")
    state = action(ROOT / "boatrace/data", day)
    if state != "program":
        print(f"{day}: nothing to publish ({state})")
        return False
    for attempt in range(4):
        if attempt:
            time.sleep(120)
        status = run(sys.executable, "scripts/fetch_results_and_programs.py", "morning",
                     "--output", ".work/morning/today_races.json", check=False)
        if status != PENDING:
            break
    if status:
        print(f"::warning::{day}: official program not published by the evening run (exit {status})")
        return False
    run(sys.executable, "scripts/shadow/export_board.py", "--directory", ".work/morning")
    names = ["today_races.json", "program_scores.json"]
    for name in names:
        (ROOT / "boatrace/data" / name).write_bytes((ROOT / ".work/morning" / name).read_bytes())
    run(sys.executable, "scripts/check_web_size.py")
    run("git", "add", *(f"boatrace/data/{name}" for name in names))
    run("git", "commit", "-m", "Update BOAT RACE morning data [skip ci]")
    run("bash", "scripts/push_data.sh", "jra/data", "morning")
    return True


if __name__ == "__main__":
    time.sleep(wait_seconds(datetime.now(JST)))
    publish(datetime.now(JST).date().isoformat())
