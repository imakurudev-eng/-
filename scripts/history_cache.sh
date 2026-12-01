#!/usr/bin/env bash
set -euo pipefail

db=.work/boatrace_history.sqlite
cache="$db.gz"
mkdir -p .work

validate() {
  python - "$1" <<'PY'
import sqlite3
import sys
with sqlite3.connect(sys.argv[1]) as db:
    if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise SystemExit("SQLite quick_check failed")
    db.execute("SELECT kind,race_date FROM ingested LIMIT 1").fetchone()
PY
}

case "${1:-}" in
  unpack)
    if [[ ! -f "$cache" ]]; then
      if [[ "${2:-}" == --optional ]]; then exit 0; fi
      echo 'Complete the BOAT RACE history backfill first.' >&2
      exit 1
    fi
    gzip -dc "$cache" > "$db.tmp"
    validate "$db.tmp"
    mv "$db.tmp" "$db"
    ;;
  pack)
    validate "$db"
    gzip -n -3 -c "$db" > "$cache.tmp"
    mv "$cache.tmp" "$cache"
    ;;
  *) exit 2 ;;
esac
