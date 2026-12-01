#!/usr/bin/env bash
set -euo pipefail

repo="repos/$GITHUB_REPOSITORY"
artifacts="$repo/actions/runs/$GITHUB_RUN_ID/artifacts?name=$PAGES_ARTIFACT"
for attempt in {1..12}; do
  artifact_id=$(gh api "$artifacts" --jq '.artifacts[] | select(.expired == false) | .id')
  if [[ "$artifact_id" =~ ^[0-9]+$ ]]; then break; fi
  sleep 5
done
if [[ ! "$artifact_id" =~ ^[0-9]+$ ]]; then
  echo '::error::The Pages artifact is missing from the Actions API.'
  exit 1
fi

oidc_token=$(curl --silent --show-error --fail --max-time 30 \
  -H "Authorization: Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" "$ACTIONS_ID_TOKEN_REQUEST_URL" | jq -er .value)
echo "::add-mask::$oidc_token"
deployment=$(jq -n --argjson artifact "$artifact_id" --arg version "$GITHUB_SHA" --arg oidc "$oidc_token" \
  '{artifact_id:$artifact,pages_build_version:$version,oidc_token:$oidc}' | \
  gh api --method POST "$repo/pages/deployments" --input -)
unset oidc_token
deployment_id=$(jq -er '.id' <<<"$deployment")
echo "page_url=$(jq -r '.page_url // ""' <<<"$deployment")" >> "$GITHUB_OUTPUT"

for attempt in {1..90}; do
  status=$(gh api "$repo/pages/deployments/$deployment_id" --jq '.status')
  case "$status" in
    succeed)
      echo "Pages published using artifact $artifact_id."
      exit 0
      ;;
    deployment_failed|deployment_perms_error|deployment_content_failed|deployment_cancelled|deployment_lost)
      echo "::error::Pages deployment ended with status $status."
      exit 1
      ;;
  esac
  sleep 5
done
echo '::error::Pages deployment did not finish within the polling window.'
exit 1
