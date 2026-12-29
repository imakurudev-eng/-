#!/usr/bin/env bash
# Replay the generated commit only over changes confined to the other app's data.
set -euo pipefail
other_data=${1:?other data directory required}
phase=${2:-}
safe_changes=(":(exclude)$other_data/*.json")
if [[ "$phase" == evening ]]; then
  # Evening never generates the program with its scores. A concurrent morning can publish it.
  safe_changes+=(":(exclude)boatrace/data/today_races.json" ":(exclude)boatrace/data/program_scores.json"
                 ":(exclude)boatrace/data/long_forecast.json")
fi
for attempt in 1 2 3; do
  git fetch origin refs/heads/main:refs/remotes/origin/main
  parent=$(git rev-parse HEAD^)
  latest=$(git rev-parse origin/main)
  if [[ "$latest" != "$parent" ]]; then
    git diff --quiet "$parent" "$latest" -- . "${safe_changes[@]}" || {
      if [[ "$phase" == morning || "$phase" == snapshot ]] &&
         git diff --quiet "$parent" "$latest" -- . "${safe_changes[@]}" ':(exclude)boatrace/data/*.json'; then
        echo '::notice::BOAT RACE data changed during program scoring. Reconcile against current main.'
        exit 75
      fi
      echo '::error::Pipeline inputs changed. Re-run from current main.'
      exit 1
    }
    git merge-base --is-ancestor "$parent" "$latest"
    git rebase --onto "$latest" "$parent"
  fi
  if git push origin HEAD:main; then exit 0; fi
done
exit 1
