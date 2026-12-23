#!/usr/bin/env bash
# Exercise the host command without a Docker daemon or real credentials.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export PATH="$tmp:$PATH" DATA_DIR="$tmp/data" GNUPGHOME="$tmp/keys" LOG="$tmp/docker.log"
export SIGN_KEY_ID=fixture PUBLISH_GITHUB_REPO=example/builds GH_TOKEN=fixture-token
export NOTIFY_WEBHOOK=fixture-webhook NODE_VERSION=v24.24.0
unset GITHUB_TOKEN OPENSSL_VERSION NODE_DEPS_FILE SKIP_GPG_VERIFY WITHOUT_NPM WITHOUT_COREPACK
unset PUBLISH_ARCHES
mkdir -p "$DATA_DIR/output" "$GNUPGHOME"
case "$(uname -m)" in
  x86_64) arch=x64 ;;
  arm64|aarch64) arch=arm64 ;;
  *) exit 1 ;;
esac
export FILE="node-$NODE_VERSION-linux-$arch.tar.xz"
cat > "$tmp/docker" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
if [[ "$1 $2" == "image inspect" ]]; then echo sha256:fixed; exit; fi
[[ "$*" == *" sha256:fixed "* && "$*" != *docker.sock* && "$*" != *fixture-* ]]
echo "$*" >> "$LOG"
case "$*" in
  *" node-deliver.sh notify "*) [[ "$*" != *" -v "* && "$*" == *" -e NOTIFY_WEBHOOK "* ]]; exit ;;
  *" check-and-build.sh") echo archive > "$DATA_DIR/output/$FILE"; exit ;;
esac
[[ "$*" == *" --read-only "* && "$*" == *":/dist:ro "* && "$*" != *"$DATA_DIR"* ]]
case "${!#}" in
  verify) [[ "${FAIL_STAGE:-}" != verify && "$*" == *" --network none "* ]] ;;
  sign)
    [[ "$*" == *" --network none "* && "$*" == *"$GNUPGHOME:/keys "* ]]
    for arg in "$@"; do
      if [[ "$arg" == *:/signed ]]; then stage="${arg%:/signed}"; fi
    done
    for f in "$FILE.asc" "$FILE.sha256" "$FILE.manifest.json" public.asc; do
      echo signed > "$stage/$f"
    done ;;
  publish) [[ "$*" == *" -e GH_TOKEN "* && "$*" == *" -e PUBLISH_GITHUB_REPO "* ]] ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$tmp/docker"
host() { bash "$root/release.sh" "$@"; }
host
[[ -s "$DATA_DIR/output/$FILE.asc" ]]
builder="$(grep ' check-and-build.sh$' "$LOG")"
other_stages="$(grep -v ' check-and-build.sh$' "$LOG")"
for var in MIN_WORK_MIB MIN_OUTPUT_MIB CHECK_LOG_MAX_MIB CHECK_LOG_BACKUPS BUILD_LOG_RETENTION_DAYS; do
  [[ "$builder" == *" -e $var "* && "$other_stages" != *" -e $var "* ]]
done
[[ "$(grep -c 'node-deliver.sh notify' "$LOG")" == 2 ]]
if grep -v 'node-deliver.sh publish' "$LOG" | grep -E 'GH_TOKEN|GITHUB_TOKEN|PUBLISH_GITHUB_REPO|PUBLISH_ARCHES'; then exit 1; fi
grep -Fq ' -e PUBLISH_ARCHES=current ' "$LOG"
PUBLISH_ARCHES=all host --existing
grep -Fq ' -e PUBLISH_ARCHES=all ' "$LOG"
if grep -v 'node-deliver.sh sign' "$LOG" | grep -E '/keys|GNUPGHOME'; then exit 1; fi
if grep -v 'node-deliver.sh notify' "$LOG" | grep -F NOTIFY_WEBHOOK; then exit 1; fi
if grep ' check-and-build.sh$' "$LOG" | grep -F SIGN_KEY_ID; then exit 1; fi
: > "$LOG"
if FAIL_STAGE=verify host --existing; then exit 1; fi
grep -Fq 'failed in stage verify' "$LOG"
if grep -Eq 'node-deliver.sh (sign|publish)' "$LOG"; then exit 1; fi
: > "$LOG"
if GNUPGHOME="$DATA_DIR" host 2>/dev/null; then exit 1; fi
if NODE_DEPS_FILE=/pins.json host 2>/dev/null; then exit 1; fi
if OPENSSL_VERSION=3.5.10 host 2>/dev/null; then exit 1; fi
if PUBLISH_ARCHES=typo host 2>/dev/null; then exit 1; fi
[[ ! -s "$LOG" ]]
echo 'ok  the Docker host isolates each credential and stops before signing on verification failure'
