#!/usr/bin/env bash
set -euo pipefail

repo="repos/$GITHUB_REPOSITORY"
artifacts="$repo/actions/runs/$GITHUB_RUN_ID/artifacts?name=$PAGES_ARTIFACT"
artifact_id=""
for attempt in {1..12}; do
  artifact_id=$(gh api "$artifacts" --jq '.artifacts[] | select(.expired == false) | .id' | head -n 1)
  if [[ "$artifact_id" =~ ^[0-9]+$ ]]; then break; fi
  sleep 5
done
if [[ ! "$artifact_id" =~ ^[0-9]+$ ]]; then
  echo '::error::The Pages artifact is missing from the Actions API.'
  exit 1
fi

# Always deploy with the actual checked-out HEAD SHA (pipeline jobs may have committed a newer SHA than $GITHUB_SHA).
deploy_sha=$(git rev-parse HEAD 2>/dev/null || echo "$GITHUB_SHA")

# Retry transient GitHub Pages backend failures (e.g. deployment_failed right after artifact finalization or back-to-back deploys).
max_deploy_attempts=3
for deploy_try in $(seq 1 "$max_deploy_attempts"); do
  if [ "$deploy_try" -gt 1 ]; then
    wait_sec=$((deploy_try * 15))
    echo "::warning::Retrying GitHub Pages deployment (attempt ${deploy_try}/${max_deploy_attempts}) after ${wait_sec}s..."
    sleep "$wait_sec"
  else
    # Brief settle pause so Actions artifact blob storage is fully visible to Pages backend.
    sleep 3
  fi

  oidc_token=$(curl --silent --show-error --fail --max-time 30 \
    -H "Authorization: Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" "$ACTIONS_ID_TOKEN_REQUEST_URL" | jq -er .value)
  echo "::add-mask::$oidc_token"
  if ! deployment=$(jq -n --argjson artifact "$artifact_id" --arg version "$deploy_sha" --arg oidc "$oidc_token" \
    '{artifact_id:$artifact,pages_build_version:$version,oidc_token:$oidc}' | \
    gh api --method POST "$repo/pages/deployments" --input - 2>&1); then
    unset oidc_token
    echo "::warning::Pages deployment POST failed on attempt ${deploy_try}: $deployment"
    continue
  fi
  unset oidc_token

  deployment_id=$(jq -er '.id // empty' <<<"$deployment" || true)
  if [ -z "$deployment_id" ]; then
    echo "::warning::Pages deployment response missing id on attempt ${deploy_try}: $deployment"
    continue
  fi
  echo "page_url=$(jq -r '.page_url // ""' <<<"$deployment")" >> "$GITHUB_OUTPUT"

  deploy_status=""
  for attempt in {1..90}; do
    resp=$(gh api "$repo/pages/deployments/$deployment_id" 2>/dev/null || echo '{}')
    deploy_status=$(jq -r '.status // ""' <<<"$resp")
    case "$deploy_status" in
      succeed)
        echo "Pages published using artifact $artifact_id (sha ${deploy_sha:0:7}, attempt ${deploy_try})."
        exit 0
        ;;
      deployment_failed|deployment_perms_error|deployment_content_failed|deployment_cancelled|deployment_lost)
        echo "::warning::Pages deployment $deployment_id ended with status $deploy_status on attempt ${deploy_try}: $resp"
        break
        ;;
    esac
    sleep 5
  done

  if [ "$deploy_status" != "deployment_failed" ] && [ "$deploy_status" != "deployment_lost" ] && [ "$deploy_status" != "deployment_cancelled" ]; then
    echo "::error::Pages deployment ended with non-retryable status: ${deploy_status:-timeout}"
    exit 1
  fi
done

echo "::error::Pages deployment failed after ${max_deploy_attempts} attempts (last status: ${deploy_status:-unknown})."
exit 1
