"""Publish today's official program from the evening run, because the morning crons run hours late."""
import json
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


def score():
    """Forecast the program in the checkout and stage it. Without the long-run forecast the board does without it."""
    if run(sys.executable, "scripts/boat_long.py", check=False):
        print("::warning::Long-run forecast not updated. The board and the page do without it for this day")
    run(sys.executable, "scripts/shadow/export_board.py", "--directory", "boatrace/data")
    run(sys.executable, "scripts/check_web_size.py")
    run("git", "add", *(f"boatrace/data/{name}.json" for name in ("today_races", "program_scores", "long_forecast")))


def publish(day):
    """Return True after pushing the day's program and its scores."""
    run("git", "fetch", "origin", "main")
    run("git", "merge", "--ff-only", "FETCH_HEAD")
    state = action(ROOT / "boatrace/data", day)
    if state == "program":
        for attempt in range(4):
            if attempt:
                time.sleep(120)
            status = run(sys.executable, "scripts/fetch_results_and_programs.py", "morning",
                         "--output", "boatrace/data/today_races.json", check=False)
            if status != PENDING:
                break
        if status:
            print(f"::warning::{day}: official program not published by the evening run (exit {status})")
            return False
    elif state != "board":  # "board": the program came out before this run's results, so score it again.
        print(f"{day}: nothing to publish ({state})")
        return False
    score()
    if run("git", "diff", "--cached", "--quiet", check=False) == 0:
        return False
    run("git", "commit", "-m", "Update BOAT RACE morning data [skip ci]")
    push_status = run("bash", "scripts/push_data.sh", "jra/data", "morning", check=False)
    if push_status == PENDING:
        local_card = (ROOT / "boatrace/data/today_races.json").read_bytes()
        for _ in range(3):
            run("git", "reset", "--hard", "origin/main")
            remote_path = ROOT / "boatrace/data/today_races.json"
            try:
                remote_obj = json.loads(remote_path.read_bytes())
                local_obj = json.loads(local_card)
                remote_rev = (remote_obj.get("date", ""), remote_obj.get("fetched_at", ""))
                local_rev = (local_obj.get("date", ""), local_obj.get("fetched_at", ""))
                if local_rev > remote_rev:
                    remote_path.write_bytes(local_card)
            except (OSError, ValueError):
                remote_path.write_bytes(local_card)
            score()
            if run("git", "diff", "--cached", "--quiet", check=False) == 0:
                return False
            run("git", "commit", "-m", "Update BOAT RACE morning data [skip ci]")
            push_status = run("bash", "scripts/push_data.sh", "jra/data", "morning", check=False)
            if push_status != PENDING:
                break
    if push_status != 0:
        raise subprocess.CalledProcessError(push_status, ["bash", "scripts/push_data.sh", "jra/data", "morning"])
    return True


if __name__ == "__main__":
    time.sleep(wait_seconds(datetime.now(JST)))
    publish(datetime.now(JST).date().isoformat())
