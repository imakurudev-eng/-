#!/usr/bin/env bash
set -euo pipefail

case "${1:?Specify boat or jra}" in
  boat) name=boatrace; release=history-snapshot; unpack=scripts/history_cache.sh ;;
  jra) name=jra; release=jra-history-snapshot; unpack=scripts/jra/jra_history_cache.sh ;;
  *) exit 2 ;;
esac

archive=".work/${name}_history.sqlite.gz"
if [[ -s "$archive" ]] && bash "$unpack" unpack; then
  exit 0
fi
echo "::warning::SQLite cache missing or invalid. Trying Release snapshot."
mkdir -p .work
download=$(mktemp -d .work/release.XXXXXX)
if gh release download "$release" -p "${archive##*/}" -D "$download"; then
  mv "$download/${archive##*/}" "$archive"
  bash "$unpack" unpack
elif [[ "${2:-}" != "--allow-empty" || -e "$archive" ]]; then
  echo '::error::No valid SQLite cache or Release snapshot.'
  exit 1
fi
