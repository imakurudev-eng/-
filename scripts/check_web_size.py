"""Check each JSON asset before a data commit or Pages deployment."""
import argparse
import gzip
from pathlib import Path

cli = argparse.ArgumentParser(description=__doc__)
cli.add_argument("--root", type=Path, default=Path("."))
args = cli.parse_args()
for directory in ("boatrace/data", "jra/data"):
    for path in sorted((args.root / directory).rglob("*.json")):
        size = len(gzip.compress(path.read_bytes(), mtime=0))
        limit = 300 if path.parent.name == "venues" else 500
        if size >= limit * 1024:
            raise SystemExit(f"{path}: {size} compressed bytes exceeds {limit} KiB")
