"""Check all public JSON files before either data commit or Pages deployment."""
import gzip
from pathlib import Path

for directory in ("boatrace/data", "jra/data"):
    for path in sorted(Path(directory).rglob("*.json")):
        size = len(gzip.compress(path.read_bytes(), mtime=0))
        if size >= 500 * 1024:
            raise SystemExit(f"{path}: {size} compressed bytes exceeds budget")
