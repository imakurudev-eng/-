"""Consolidate immutable workflow receipts before their artifact retention expires."""

import gzip
import json
import os
import subprocess
import tempfile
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


def api(path):
    return subprocess.check_output(["gh", "api", path])


def is_checkpoint(run):
    return (
        run["display_title"] == "Prospective race audit checkpoint"
    )


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    root = f"repos/{repo}/actions"
    now = datetime.now(UTC)
    after = (now - timedelta(days=85)).date().isoformat()
    query = f"{root}/workflows/race-shadow.yml/runs?branch=main&created=%3E%3D{after}&per_page=100"
    found = []
    for page in range(1, 12):
        runs = json.loads(api(query + f"&page={page}"))["workflow_runs"]
        if any(r.get("head_repository", {}).get("full_name") != repo for r in runs):
            raise ValueError("Unexpected source repository")
        found.extend(r for r in runs if r["conclusion"] == "success")
        prev = next((r for r in found if is_checkpoint(r)), None)
        if (
            prev
            and runs
            and parsed(runs[-1]["created_at"])
            < parsed(prev["created_at"]) - timedelta(days=2)
        ):
            break
        if len(runs) < 100:
            break
    else:
        raise RuntimeError("Too many runs to checkpoint safely")
    previous = next((r for r in found if is_checkpoint(r)), None)
    threshold = (
        parsed(previous["created_at"]) - timedelta(days=2)
        if previous
        else parsed(after + "T00:00:00Z")
    )
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for run in found:
            if run != previous and (
                is_checkpoint(run) or parsed(run["created_at"]) < threshold
            ):
                continue
            assets = json.loads(api(f"{root}/runs/{run['id']}/artifacts"))["artifacts"]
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
