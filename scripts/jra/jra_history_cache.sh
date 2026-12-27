#!/usr/bin/env bash
set -euo pipefail

mkdir -p .work
db=.work/jra_history.sqlite
archive=.work/jra_history.sqlite.gz

case "${1:-}" in
  unpack)
    if [ -f "$archive" ] && [ ! -f "$db" ]; then
      gzip -dc "$archive" > "$db.tmp"
      python3 - "$db.tmp" <<'PYTHON'
import sqlite3
import sys
with sqlite3.connect(sys.argv[1]) as db:
    if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise SystemExit("JRA SQLite quick_check failed")
    db.execute("SELECT race_id FROM races LIMIT 1").fetchone()
PYTHON
      mv "$db.tmp" "$db"
      ls -lh "$db"
    fi
    ;;
  pack)
    if [ -f "$db" ]; then
      python3 - "$db" <<'PYTHON'
import sqlite3
import sys
con = sqlite3.connect(sys.argv[1])
if con.execute("PRAGMA quick_check").fetchone() != ("ok",):
    con.close()
    raise SystemExit("JRA SQLite quick_check failed before pack")
con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
con.execute("VACUUM")
if con.execute("PRAGMA quick_check").fetchone() != ("ok",):
    con.close()
    raise SystemExit("JRA SQLite quick_check failed after VACUUM")
con.close()
PYTHON
      gzip -9nc "$db" > "$archive.tmp"
      mv "$archive.tmp" "$archive"
      ls -lh "$archive"
    fi
    ;;
  *)
    echo "Usage: $0 {unpack|pack}" >&2
    exit 2
    ;;
esac
