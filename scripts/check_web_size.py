"""Check each JSON asset before a data commit or Pages deployment."""
import argparse
import gzip
from pathlib import Path


def size_limit_kib(path: Path) -> int:
    if path.parent.name == "venues":
        return 300
    if path.name == "racer_features.json":
        return 320
    return 500


def check_root(root: Path) -> list[str]:
    violations = []
    for directory in ("boatrace/data", "jra/data"):
        target = root / directory
        if not target.exists():
            continue
        for path in sorted(target.rglob("*.json")):
            size = len(gzip.compress(path.read_bytes(), mtime=0))
            limit = size_limit_kib(path)
            if size >= limit * 1024:
                violations.append(f"{path}: {size} compressed bytes exceeds {limit} KiB")
    return violations


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=Path("."))
    args = cli.parse_args()
    violations = check_root(args.root)
    if violations:
        raise SystemExit("\n".join(violations))


if __name__ == "__main__":
    main()

