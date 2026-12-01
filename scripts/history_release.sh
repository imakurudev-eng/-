#!/usr/bin/env bash
set -euo pipefail

db=.work/boatrace_history.sqlite
canonical=boatrace_history.sqlite.gz
previous=boatrace_history.previous.sqlite.gz
checkpoint=boatrace_backfill.sqlite.gz
tag=data-store
release_endpoint="repos/$GITHUB_REPOSITORY/releases"
mkdir -p .work

release() {
  gh api "$release_endpoint/tags/$tag"
}

asset() {
  jq -r --arg name "$1" '.assets[] | select(.name == $name) | .id' <<<"$release_json"
}

rename_asset() {
  gh api --method PATCH "$release_endpoint/assets/$1" -f name="$2" --silent
}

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

read_release() {
  if release_json=$(release 2>.work/release-error); then
    return
  fi
  if [[ $(cat .work/release-error) == *"(HTTP 404)"* ]]; then
    release_json=""
  else
    cat .work/release-error >&2
    exit 1
  fi
}

ensure_release() {
  read_release
  if [[ -z "$release_json" ]]; then
    gh release create "$tag" --target "$GITHUB_SHA" --title "BOAT RACE history store" \
      --notes "Rolling SQLite snapshot of parsed official archives." --prerelease --latest=false
    release_json=$(release)
  fi
}

download_db() {
  gh release download "$tag" --pattern "$1" --output ".work/$1" --clobber
  gzip -dc ".work/$1" > "$2"
  validate "$2"
  rm ".work/$1"
}

case "${1:-}" in
  restore)
    read_release
    if [[ -z "$release_json" ]]; then
      if [[ "${2:-}" == --optional ]]; then exit 0; fi
      echo "Complete the backfill-history workflow first." >&2
      exit 1
    fi
    if [[ -n $(asset "$canonical") ]]; then
      selected="$canonical"
    elif [[ -n $(asset "$previous") ]]; then
      selected="$previous"
    elif [[ "${2:-}" == --optional ]]; then
      exit 0
    else
      echo "No history asset is available." >&2
      exit 1
    fi
    download_db "$selected" "$db.tmp"
    mv "$db.tmp" "$db"
    ;;
  resume)
    read_release
    if [[ -z "$release_json" || -z $(asset "$checkpoint") ]]; then exit 0; fi
    download_db "$checkpoint" .work/backfill.sqlite
    PYTHONPATH=scripts python - "$db" <<'PYTHON'
import sys

from fetch_results_and_programs import connect

with connect(sys.argv[1]) as db:
    db.execute("ATTACH DATABASE '.work/backfill.sqlite' AS cached")
    db.execute("""
        INSERT INTO archive
        SELECT c.* FROM cached.archive c
        WHERE NOT EXISTS (SELECT 1 FROM main.ingested i WHERE (i.kind,i.race_date)=(c.kind,c.race_date))
    """)
    db.execute("""
        INSERT INTO ingested
        SELECT c.* FROM cached.ingested c
        WHERE NOT EXISTS (SELECT 1 FROM main.ingested i WHERE (i.kind,i.race_date)=(c.kind,c.race_date))
    """)
PYTHON
    rm .work/backfill.sqlite
    ;;
  checkpoint)
    validate "$db"
    ensure_release
    gzip -n -3 -c "$db" > ".work/$checkpoint"
    gh release upload "$tag" ".work/$checkpoint" --clobber
    rm ".work/$checkpoint"
    ;;
  clear-checkpoint)
    read_release
    if [[ -z "$release_json" ]]; then exit 0; fi
    checkpoint_id=$(asset "$checkpoint")
    if [[ -n "$checkpoint_id" ]]; then
      gh api --method DELETE "$release_endpoint/assets/$checkpoint_id" --silent
    fi
    ;;
  save)
    validate "$db"
    ensure_release
    stage="boatrace_history.${GITHUB_RUN_ID}.${GITHUB_RUN_ATTEMPT}.$RANDOM.sqlite.gz"
    gzip -n -3 -c "$db" > ".work/$stage"
    gh release upload "$tag" ".work/$stage"
    release_json=$(release)
    old_id=$(asset "$canonical")
    prev_id=$(asset "$previous")
    next_id=$(asset "$stage")
    [[ -n "$next_id" ]]
    if [[ -n "$old_id" ]]; then
      if [[ -n "$prev_id" ]]; then
        gh api --method DELETE "$release_endpoint/assets/$prev_id" --silent
      fi
      rename_asset "$old_id" "$previous"
    fi
    rename_asset "$next_id" "$canonical"
    rm ".work/$stage"
    ;;
  *) exit 2 ;;
esac
