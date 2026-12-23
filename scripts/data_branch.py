"""Push collected files to their dedicated data branch without rewriting its history."""
import json
import subprocess
import time

from official import write_json


def git(folder, *args, **options):
    try:
        return subprocess.run(["git", "-C", str(folder), *args], timeout=90, **options)
    except subprocess.TimeoutExpired:
        print(f"::warning::git {args[0]} timed out", flush=True)
        return subprocess.CompletedProcess(args, 124, b"", b"")


def push_commit(folder, branch, attempts=3):
    """Push HEAD. A brief outage must not end a watch that runs for hours."""
    for attempt in range(1, attempts + 1):
        try:
            subprocess.run(["git", "-C", str(folder), "push", "origin", f"HEAD:refs/heads/{branch}"], check=True)
            return
        except subprocess.CalledProcessError:
            if attempt == attempts:
                raise
            print(f"::warning::Push to {branch} refused ({attempt}/{attempts}); trying again.", flush=True)
            time.sleep(5 * attempt)


def rebuild(folder, remote, feed, message):
    """Commit the captures of both runs on top of the remote history. The newer capture of a race wins."""
    theirs = json.loads(git(folder, "show", f"{remote}:odds.json", capture_output=True).stdout or b"{}")
    if theirs.get("date", "") > feed["date"]:
        print(f"::warning::{remote} already holds {theirs['date']}; keeping it.", flush=True)
        return False
    mine = {path.name: path.read_bytes() for path in (folder / "odds").glob("*.json")}
    if theirs.get("date") == feed["date"]:
        for key, row in theirs["races"].items():
            if key not in feed["races"] or row["fetched_at"] > feed["races"][key]["fetched_at"]:
                feed["races"][key] = row
                mine.pop(f"{key}.json", None)
    git(folder, "reset", "--hard", remote, check=True)
    write_json(folder / "odds.json", feed)
    for name, raw in mine.items():
        (folder / "odds").mkdir(exist_ok=True)
        (folder / "odds" / name).write_bytes(raw)
    for path in (folder / "odds").glob("*.json"):
        if path.stem not in feed["races"]:
            path.unlink()
    git(folder, "add", "-A", ".", check=True)
    if git(folder, "diff", "--cached", "--quiet").returncode:
        git(folder, "commit", "-m", message, check=True)
    return True


def push_odds(folder, branch, feed, message):
    """Push HEAD, once more after a pause if refused. Return whether the branch holds the captures."""
    def push():
        return git(folder, "push", "origin", f"HEAD:refs/heads/{branch}").returncode == 0

    if push():
        return True
    time.sleep(2.0)
    git(folder, "fetch", "origin", branch)
    # The index is one line of JSON, so a rebase over another capture always conflicts.
    moved = git(folder, "merge-base", "--is-ancestor", f"origin/{branch}", "HEAD").returncode == 1
    if moved and not rebuild(folder, f"origin/{branch}", feed, message):
        return False
    return push()
