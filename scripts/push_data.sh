#!/usr/bin/env bash
# Replay the generated commit only over changes confined to the other app's data.
set -euo pipefail
other_data=${1:?other data directory required}
for attempt in 1 2 3; do
  git fetch origin refs/heads/main:refs/remotes/origin/main
  parent=$(git rev-parse HEAD^)
  latest=$(git rev-parse origin/main)
  if [[ "$latest" != "$parent" ]]; then
    git diff --quiet "$parent" "$latest" -- . ":(exclude)$other_data/*.json" || {
      echo '::error::Pipeline inputs changed. Re-run from current main.'
      exit 1
    }
    git rebase --onto "$latest" "$parent"
  fi
  if git push origin HEAD:main; then exit 0; fi
done
exit 1
