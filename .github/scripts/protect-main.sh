#!/usr/bin/env bash
# Run from an administrator's workstation. Never modifies an existing ruleset.
set -euo pipefail
policy="$(cd "$(dirname "$0")/../rulesets" && pwd)/protect-main.json"
case "${1:---show}" in
  --show) cat "$policy"; exit ;;
  --check|--apply) ;;
  *) echo "Usage: bash .github/scripts/protect-main.sh [--show|--check|--apply]" >&2; exit 2 ;;
esac
repo=zackzergzeng/node-static-build-service
api="repos/$repo/rulesets"
name="$(jq -er .name "$policy")"
list="$(gh api --hostname github.com --paginate --slurp "$api?includes_parents=false&per_page=100")"
id="$(jq -er --arg name "$name" '
  [.[][] | select(.name == $name)] |
  if length > 1 then error("multiple matching rulesets") else .[0].id // "absent" end
' <<< "$list")"
if [[ "$id" == absent ]]; then
  if [[ "$1" == --check ]]; then
    echo "$name is missing in $repo" >&2
    exit 1
  fi
  echo "Creating $name for $repo"
  id="$(gh api --hostname github.com --method POST "$api" --input "$policy" --jq .id)"
fi
[[ "$id" =~ ^[0-9]+$ ]]
# Ignore GitHub-generated IDs and optional defaults. Check the required
# rule parameters and the exact branch scope and bypass list.
gh api --hostname github.com "$api/$id" | jq -e --slurpfile expected "$policy" '
  # jq contains() accepts substrings. GitHub requires exact names and app IDs.
  def checks: [.rules[] | select(.type == "required_status_checks") |
    .parameters.required_status_checks[] | {context, integration_id}];
  $expected[0] as $p |
  .name == $p.name and .target == $p.target and .enforcement == "active" and
  .conditions == $p.conditions and .bypass_actors == $p.bypass_actors and
  (.rules | contains($p.rules)) and ((($p | checks) - checks) == [])
' >/dev/null || {
  echo "Check $repo ruleset $id manually. Could not confirm the required settings." >&2
  exit 1
}
echo "Verified https://github.com/$repo/settings/rules/$id"
