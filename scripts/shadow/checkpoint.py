"""Consolidate immutable workflow receipts before their artifact retention expires."""

import gzip
import json
import os
import subprocess
import tempfile
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from capture import encode, parsed, stamp
from v7_protocol import protocol, receipt_end, validate_v7


def stamp_verified_rows(contents, receipt, config=None):
    """Filter and stamp raw capture artifact JSONL with the GitHub server receipt timestamp."""
    cfg = config or protocol()
    verified = []
    for line in contents.splitlines(keepends=True):
        row = json.loads(line)
        if row.get("experiment"):
            if receipt_end(receipt) > parsed(row["race"]["cutoff"]):
                continue
            validate_v7(row, cfg, receipt=receipt)
            row["receipt"] = stamp(receipt)
            line = encode(row) + b"\n"
        verified.append(line)
    return b"".join(verified)


def consolidate(paths, output):
    # Keep one complete observation per race, selected without examining outcomes.
    latest = {}
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rb") as src:
            for line in src:
                row = json.loads(line)
                r = row["race"]
                key = row["app"], row.get("experiment", "legacy"), r["day"], r["venue"], r["number"], (row["pair"]["mode"] if row.get("experiment") else "")
                t = parsed(row["predicted"])
                if t > parsed(r["cutoff"]):
                    raise ValueError("Late prediction")
                if key not in latest or latest[key][0] < t:
                    latest[key] = (t, line)
    with gzip.open(output, "wb", compresslevel=3) as f:
        for k in sorted(latest):
            f.write(latest[k][1])
    return len(latest)


def api(path, tries=3):
    for left in reversed(range(tries)):
        try:
            return subprocess.check_output(["gh", "api", path])
        except subprocess.CalledProcessError:
            if not left:
                raise
            time.sleep(10)


def pages(path, key):
    """All items of a list. A filtered run query stops at 1,000 items without an error."""
    items = []
    for page in range(1, 100):
        batch = json.loads(api(f"{path}per_page=100&page={page}"))[key]
        items += batch
        if len(batch) < 100:
            return items
    raise RuntimeError(f"Too many {key} to checkpoint safely")


def is_checkpoint(run):
    return (
        run["display_title"] == "Prospective race audit checkpoint"
    )


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    root = f"repos/{repo}/actions"
    now = datetime.now(UTC)
    after = (now - timedelta(days=85)).date().isoformat()
    found = []
    day = now.date() + timedelta(days=1)
    # Read runs in five-day slices, newest first, to stay under the 1,000-item limit.
    while day.isoformat() >= after:
        since = day - timedelta(days=4)
        runs = pages(f"{root}/workflows/race-shadow.yml/runs?branch=main&created={since}..{day}&", "workflow_runs")
        if len(runs) >= 1000:
            raise RuntimeError("Too many runs to checkpoint safely")
        if any(r.get("head_repository", {}).get("full_name") != repo for r in runs):
            raise ValueError("Unexpected source repository")
        found.extend(r for r in runs if r["conclusion"] == "success")
        prev = next((r for r in found if is_checkpoint(r)), None)
        if prev and since < parsed(prev["created_at"]).date() - timedelta(days=2):
            break
        day = since - timedelta(days=1)
    previous = next((r for r in found if is_checkpoint(r)), None)
    threshold = (
        parsed(previous["created_at"]) - timedelta(days=2)
        if previous
        else parsed(after + "T00:00:00Z")
    )
    # List every artifact once: a request per run would exceed the token's 1,000 requests an hour.
    by_run = {}
    for a in pages(f"{root}/artifacts?", "artifacts"):
        by_run.setdefault(a["workflow_run"]["id"], {})[a["id"]] = a
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for run in found:
            if run != previous and (
                is_checkpoint(run) or parsed(run["created_at"]) < threshold
            ):
                continue
            assets = by_run.get(run["id"], {}).values()
            if run == previous and not any(
                a["name"].startswith("paired-ledger-") for a in assets
            ):
                raise RuntimeError("Previous checkpoint missing")
            for a in assets:
                if not a["name"].startswith(("race-pairs-", "paired-ledger-")):
                    continue
                archive = Path(tmp) / "artifact.zip"
                archive.write_bytes(api(f"{root}/artifacts/{a['id']}/zip"))
                with zipfile.ZipFile(archive) as z:
                    for item in z.namelist():
                        if item.endswith((".jsonl", ".jsonl.gz")):
                            path = Path(tmp) / (
                                str(len(paths))
                                + (".gz" if item.endswith(".gz") else ".jsonl")
                            )
                            contents = z.read(item)
                            if a["name"].startswith("race-pairs-") and not item.endswith(".gz"):
                                contents = stamp_verified_rows(contents, parsed(a["created_at"]))
                            path.write_bytes(contents)
                            paths.append(path)
        count = consolidate(paths, Path("paired-ledger.jsonl.gz"))
        print(f"Consolidated {count} unique paired race forecasts")


if __name__ == "__main__":
    main()
