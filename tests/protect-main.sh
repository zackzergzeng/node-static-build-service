#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
script="$root/.github/scripts/protect-main.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export PATH="$tmp:$PATH" STATE="$tmp/policy"
cat > "$tmp/gh" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[[ "$*" == *'repos/zackzergzeng/node-static-build-service/rulesets'* ]]
case "$*" in
  *--paginate*)
    if [[ -f "$STATE" ]]; then jq '[[{name:.name,id:37}]]' "$STATE"; else echo '[[]]'; fi ;;
  *'--method POST'*)
    [[ ! -f "$STATE" && "${DENIED:-}" != 1 ]]
    while [[ "$1" != --input ]]; do shift; done
    cp "$2" "$STATE"
    echo 37 ;;
  */37) cat "$STATE" ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$tmp/gh"
policy() { bash "$script" "$@" >/dev/null 2>&1; }
policy
if policy --check || DENIED=1 policy --apply; then exit 1; fi
[[ ! -e "$STATE" ]]
policy --apply
policy --apply
policy --check
python3 - "$STATE" "$root/.github/workflows" <<'PY'
import json
from pathlib import Path
import sys
import yaml

rules = json.loads(Path(sys.argv[1]).read_text())
assert rules["conditions"] == {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}
assert all(b["bypass_mode"] == "pull_request" for b in rules["bypass_actors"])
params = {r["type"]: r.get("parameters") for r in rules["rules"]}
assert {"deletion", "non_fast_forward"} <= set(params)
assert params["pull_request"]["require_code_owner_review"]
assert params["required_status_checks"]["strict_required_status_checks_policy"]
checks = params["required_status_checks"]["required_status_checks"]
workflows = Path(sys.argv[2])
jobs = yaml.safe_load((workflows / "ci.yml").read_text())["jobs"]
native = yaml.safe_load((workflows / "build-node.yml").read_text())["jobs"]["native"]
assert native["name"] == "Native build verification"
assert sorted(c["context"] for c in checks) == sorted(job["name"] for job in [*jobs.values(), native])
assert all(c["integration_id"] == 15368 for c in checks)
PY
cp "$STATE" "$tmp/expected"
# An existing two-check policy, a lookalike name or the wrong app must fail
# without --apply rewriting the existing ruleset.
for change in \
  'map(select(.context != "Native build verification"))' \
  'map(if .context == "Native build verification" then .context += " (old)" else . end)' \
  'map(.integration_id = 1)'; do
  jq "(.rules[] | select(.type == \"required_status_checks\").parameters.required_status_checks) |= $change" \
    "$tmp/expected" > "$STATE"
  cp "$STATE" "$tmp/before"
  if policy --check || policy --apply; then exit 1; fi
  cmp "$STATE" "$tmp/before"
done
cp "$tmp/expected" "$STATE"
sed -i 's/"active"/"disabled"/' "$STATE"
if policy --check || policy --apply; then exit 1; fi
grep -q disabled "$STATE"
echo 'ok  main protection requires exact CI and native checks and preserves existing settings'
