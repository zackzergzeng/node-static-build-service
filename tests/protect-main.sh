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
python3 - "$STATE" "$root/.github/workflows/ci.yml" <<'PY'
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
checks = params["required_status_checks"]["required_status_checks"]
jobs = yaml.safe_load(Path(sys.argv[2]).read_text())["jobs"]
assert {c["context"] for c in checks} == {job["name"] for job in jobs.values()}
assert all(c["integration_id"] == 15368 for c in checks)
PY
sed -i 's/"active"/"disabled"/' "$STATE"
if policy --check || policy --apply; then exit 1; fi
grep -q disabled "$STATE"
echo 'ok  main protection uses current CI jobs and never overwrites existing settings'
