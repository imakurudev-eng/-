"""Push collected files to their dedicated data branch without rewriting its history."""
from datetime import datetime
import gzip
import json
from pathlib import Path
import subprocess
import time

from official import JST, write_json

GIT_TIMEOUT_SEC = 90
MAX_GZIP_BYTES = 500 * 1024
EARLY_WINDOW_SEC = 270  # A capture with a longer lead was taken before the deadline moved.


def warn(message):
    print(f"::warning::{message}", flush=True)


def git(folder, *args, **options):
    try:
        return subprocess.run(["git", "-C", str(folder), *args], timeout=GIT_TIMEOUT_SEC, **options)
    except subprocess.TimeoutExpired:
        warn(f"git {args[0]} timed out")
        # The killed process cannot remove its own lock, which would block every later commit.
        (Path(folder) / ".git" / "index.lock").unlink(missing_ok=True)
        return subprocess.CompletedProcess(args, 124, b"", b"")


def push_commit(folder, branch, attempts=3):
    """Push HEAD. A brief outage must not end a watch that runs for hours."""
    for attempt in range(1, attempts + 1):
        try:
            subprocess.run(["git", "-C", str(folder), "push", "origin", f"HEAD:refs/heads/{branch}"],
                           check=True, timeout=GIT_TIMEOUT_SEC)
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if attempt == attempts:
                raise
            warn(f"Push to {branch} refused ({attempt}/{attempts}); trying again.")
            time.sleep(5 * attempt)


def timestamp(value):
    """ISO time as a number. An unreadable time is older than any other."""
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return float("-inf")
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=JST)).timestamp()


def read_remote(folder, remote):
    """Return odds.json of the remote commit, {} if that commit has none, or None if it cannot be read."""
    shown = git(folder, "show", f"{remote}:odds.json", capture_output=True)
    if shown.returncode:
        listed = git(folder, "ls-tree", "--name-only", remote, "--", "odds.json", capture_output=True)
        return {} if listed.returncode == 0 and not listed.stdout.strip() else None
    try:
        feed = json.loads(shown.stdout)
    except ValueError:
        return None
    if not isinstance(feed, dict) or feed.get("date") and not isinstance(feed.get("races"), dict):
        return None
    return feed


def settled(shift, row):
    """Whether a regular capture makes a noted deadline change obsolete."""
    if not row or row.get("lead_sec") is None or row["lead_sec"] > EARLY_WINDOW_SEC:
        return False
    return (row.get("deadline") == shift.get("deadline")
            or timestamp(row.get("fetched_at")) >= timestamp(shift.get("updated_at")))


def merge(mine, theirs):
    """Combine two feeds of one day. Return the result and the races taken from the remote."""
    races = dict(mine["races"])
    feed = {**mine, "races": races}
    taken = set()
    for key, row in theirs["races"].items():
        # At equal times both hold the same capture, and the remote detail file is complete.
        if key not in races or timestamp(row.get("fetched_at")) >= timestamp(races[key].get("fetched_at")):
            races[key] = row
            taken.add(key)
    # Browsers discard a feed whose time is older than the one on display.
    feed["updated_at"] = max(
        (mine.get("updated_at"), theirs.get("updated_at"), *(row.get("fetched_at") for row in races.values())),
        key=timestamp)
    shifts = dict(mine.get("shifted_deadlines") or {})
    for key, shift in (theirs.get("shifted_deadlines") or {}).items():
        if key not in shifts or timestamp(shift.get("updated_at")) > timestamp(shifts[key].get("updated_at")):
            shifts[key] = shift
    shifts = {key: shift for key, shift in shifts.items() if not settled(shift, races.get(key))}
    feed.pop("shifted_deadlines", None)
    if shifts:
        feed["shifted_deadlines"] = shifts
    return feed, taken


def rebuild(folder, remote, feed, message):
    """Commit the captures of both runs on top of the remote history. The newer capture of a race wins.

    Return False, with nothing committed over the remote data, when any step fails.
    """
    theirs = read_remote(folder, remote)
    if theirs is None:
        warn(f"Cannot read odds.json of {remote}; keeping it.")
        return False
    if (theirs.get("date") or "") > feed["date"]:
        warn(f"{remote} already holds {theirs['date']}; keeping it.")
        return False
    merged, taken = merge(feed, theirs) if theirs.get("date") == feed["date"] else (feed, set())
    raw = json.dumps(merged, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    size = len(gzip.compress(raw, mtime=0))
    if size >= MAX_GZIP_BYTES:
        warn(f"Merged odds.json exceeds 500 KiB gzip budget ({size} bytes); keeping {remote}.")
        return False
    mine = {path.name: path.read_bytes() for path in (folder / "odds").glob("*.json") if path.stem not in taken}
    # From here on HEAD can stand on the remote commit, so a later publish must hold its races as well.
    feed.update(merged)
    if "shifted_deadlines" not in merged:
        feed.pop("shifted_deadlines", None)
    if git(folder, "reset", "--hard", remote).returncode:
        warn(f"Cannot reset to {remote}; will retry on next capture.")
        return False
    write_json(folder / "odds.json", feed)
    for name, content in mine.items():
        (folder / "odds").mkdir(exist_ok=True)
        (folder / "odds" / name).write_bytes(content)
    for path in (folder / "odds").glob("*.json"):
        if path.stem not in feed["races"]:
            path.unlink()
    if git(folder, "add", "-A", ".").returncode:
        warn("Cannot stage the merged odds; will retry on next capture.")
        return False
    staged = git(folder, "diff", "--cached", "--quiet").returncode
    if staged and (staged != 1 or git(folder, "commit", "-m", message).returncode):
        warn("Cannot commit the merged odds; will retry on next capture.")
        return False
    return True


def push_odds(folder, branch, feed, message):
    """Push HEAD, once more after a pause if refused. Return whether the branch holds the captures."""
    def push():
        return git(folder, "push", "origin", f"HEAD:refs/heads/{branch}").returncode == 0

    if push():
        return True
    time.sleep(2.0)
    if git(folder, "fetch", "origin", branch).returncode:
        warn(f"Cannot fetch {branch}; will retry on next capture.")
        return False
    # The index is one line of JSON, so a rebase over another capture always conflicts.
    moved = git(folder, "merge-base", "--is-ancestor", f"origin/{branch}", "HEAD").returncode == 1
    if moved and not rebuild(folder, f"origin/{branch}", feed, message):
        return False
    return push()


def read_remote_json(folder, remote, filename):
    """Return parsed JSON of remote:filename, {} if absent, or None if unreadable."""
    shown = git(folder, "show", f"{remote}:{filename}", capture_output=True)
    if shown.returncode:
        listed = git(folder, "ls-tree", "--name-only", remote, "--", filename, capture_output=True)
        return {} if listed.returncode == 0 and not listed.stdout.strip() else None
    try:
        feed = json.loads(shown.stdout)
    except ValueError:
        return None
    if not isinstance(feed, dict) or feed.get("date") and not isinstance(feed.get("races"), dict):
        return None
    return feed


def merge_json_feed(mine, theirs, *, merge_row=None):
    """Combine two single-file daily feeds (e.g. weights.json or results.json)."""
    races = dict(mine.get("races") or {})
    feed = {**mine, "races": races}
    for key, row in (theirs.get("races") or {}).items():
        if key not in races:
            races[key] = row
        elif merge_row is not None:
            races[key] = merge_row(races[key], row)
        elif timestamp(row.get("fetched_at")) > timestamp(races[key].get("fetched_at")):
            races[key] = row
    if "updated_at" in mine or "updated_at" in theirs:
        stamps = [s for s in (mine.get("updated_at"), theirs.get("updated_at"),
                              *(r.get("fetched_at") for r in races.values())) if s]
        if stamps:
            feed["updated_at"] = max(stamps, key=timestamp)
    return feed


def rebuild_json_feed(folder, remote, filename, feed, message, *, merge_row=None):
    """Merge remote and local single-file feeds on top of remote HEAD without losing captures."""
    theirs = read_remote_json(folder, remote, filename)
    if theirs is None:
        warn(f"Cannot read {filename} of {remote}; keeping it.")
        return False
    if (theirs.get("date") or "") > (feed.get("date") or ""):
        warn(f"{remote} already holds {theirs['date']}; keeping it.")
        return False
    merged = merge_json_feed(feed, theirs, merge_row=merge_row) if theirs.get("date") == feed.get("date") else dict(feed)
    raw = (json.dumps(merged, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
    size = len(gzip.compress(raw, mtime=0))
    if size >= MAX_GZIP_BYTES:
        warn(f"Merged {filename} exceeds 500 KiB gzip budget ({size} bytes); keeping {remote}.")
        return False
    feed.clear()
    feed.update(merged)
    if git(folder, "reset", "--hard", remote).returncode:
        warn(f"Cannot reset to {remote}; will retry on next cycle.")
        return False
    write_json(folder / filename, feed)
    if git(folder, "add", filename).returncode:
        warn(f"Cannot stage merged {filename}; will retry on next cycle.")
        return False
    staged = git(folder, "diff", "--cached", "--quiet").returncode
    if staged and (staged != 1 or git(folder, "commit", "-m", message).returncode):
        warn(f"Cannot commit merged {filename}; will retry on next cycle.")
        return False
    return True


def push_json_feed(folder, branch, filename, feed, message, *, merge_row=None):
    """Push a single-file JSON data branch, merging concurrent runs cleanly on non-fast-forward."""
    def push():
        return git(folder, "push", "origin", f"HEAD:refs/heads/{branch}").returncode == 0

    if push():
        return True
    time.sleep(2.0)
    if git(folder, "fetch", "origin", branch).returncode:
        warn(f"Cannot fetch {branch}; will retry on next cycle.")
        return False
    moved = git(folder, "merge-base", "--is-ancestor", f"origin/{branch}", "HEAD").returncode == 1
    if moved and not rebuild_json_feed(folder, f"origin/{branch}", filename, feed, message, merge_row=merge_row):
        return False
    return push()

