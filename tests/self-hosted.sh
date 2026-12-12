#!/usr/bin/env bash
# Use real signing keys in a disposable home and log all GitHub calls locally.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
build_script="${1:-$root/check-and-build.sh}"
# shellcheck source=tests/package-fixture.sh
source "$root/tests/package-fixture.sh"
tmp="$(mktemp -d)"
export GNUPGHOME="$tmp/gpg" GH_BIN="$tmp/gh" GH_LOG="$tmp/uploads"
export DATA_DIR="$tmp/data" NODE_VERSION=v24.24.0 PUBLISH_GITHUB_REPO=example/node
export RELEASE_FIXTURE_DIR="$tmp/releases"
unset WITH_NPM WITHOUT_NPM WITHOUT_COREPACK OUTPUT_ROOT WORK_DIR LOG_DIR OPENSSL_VERSION \
  GITHUB_TOKEN GH_TOKEN NOTIFY_WEBHOOK OUTPUT_UID OUTPUT_GID
trap 'gpgconf --homedir "$GNUPGHOME" --kill all || true; rm -rf "$tmp"' EXIT
mkdir -m 700 "$GNUPGHOME"
mkdir -p "$DATA_DIR/output" "$RELEASE_FIXTURE_DIR"
printf '404\n' > "$RELEASE_FIXTURE_DIR/node-$NODE_VERSION.http"
cat > "$GH_BIN" <<'MOCK'
#!/bin/sh
echo "$@" >> "$GH_LOG"
if [ "$2" = upload ] && [ "${FAIL_UPLOAD:-}" = yes ]; then exit 1; fi
MOCK
chmod +x "$GH_BIN"
case "$(uname -m)" in
  x86_64) arch=x64 ;;
  arm64|aarch64) arch=arm64 ;;
  *) exit 1 ;;
esac
archive="$DATA_DIR/output/node-$NODE_VERSION-linux-$arch.tar.xz"
pack_asset "$DATA_DIR/output" "$NODE_VERSION" "signing" "$arch"
tar -xJf "$archive" -C "$DATA_DIR/output"

build() { bash "$build_script" > "$tmp/log" 2>&1; }
expect_blocked() {
  : > "$GH_LOG"
  if build; then echo "expected publishing to fail" >&2; exit 1; fi
  [[ ! -s "$GH_LOG" && -s "$archive" ]]
  grep -q "ERROR:" "$tmp/log"
}
key() { gpg --batch --pinentry-mode loopback --passphrase '' "$@"; }
fingerprint() {
  gpg --batch --with-colons --list-keys "$1" | awk -F: '$1=="fpr" && !seen++ {print $10}'
}

export SIGN_KEY_ID=0000000000000000
expect_blocked
[[ ! -f "$archive.asc" ]]
echo 'ok  missing configured key stops publication and preserves the tarball'

key --quick-generate-key 'Primary signer' ed25519 cert 0
primary="$(fingerprint 'Primary signer')"
key --quick-add-key "$primary" ed25519 sign 0
export SIGN_KEY_ID="$primary"
build || { cat "$tmp/log"; exit 1; }
grep -Fq "$archive.asc" "$GH_LOG"
cp "$archive.asc" "$tmp/saved"
build
grep -Fq 'verified existing signature' "$tmp/log"
cmp "$archive.asc" "$tmp/saved"
subkey="$(gpg --batch --with-colons --with-subkey-fingerprint --list-keys "$primary" |
  awk -F: '$1=="fpr" && ++n==2 {print $10}')"
[[ -n "$subkey" ]]
SIGN_KEY_ID="$subkey!" build
SIGN_KEY_ID="$primary!" expect_blocked
echo 'ok  a verified signing subkey works and cache hits reuse its exact signature'

rm "$archive.sha256" "$archive.manifest.json"
printf 'changed installed copy\n' > "${archive%.tar.xz}/NOTICE"
SIGN_KEY_ID="$primary!" expect_blocked
[[ ! -e "$archive.sha256" && ! -e "$archive.manifest.json" ]]
build
cmp "$archive.asc" "$tmp/saved"
[[ -s "$archive.sha256" && -s "$archive.manifest.json" ]]
echo 'ok  a trusted cached signature can restore both sidecars without repacking'

key --quick-generate-key 'Other signer' ed25519 sign 0
other="$(fingerprint 'Other signer')"
SIGN_KEY_ID="$other" expect_blocked
cmp "$archive.asc" "$tmp/saved"
printf 'corrupt signature\n' > "$archive.asc"
expect_blocked
grep -Fxq 'corrupt signature' "$archive.asc"
echo 'ok  wrong signer or malformed signature blocks all uploads without overwriting'

cp "$tmp/saved" "$archive.asc"
pack_asset "$DATA_DIR/output" "$NODE_VERSION" "different build" "$arch"
expect_blocked
cmp "$archive.asc" "$tmp/saved"
echo 'ok  a valid signature over different bytes is rejected'

rm "$archive.asc"
if FAIL_UPLOAD=yes build; then exit 1; fi
grep -Fq 'publish failed' "$tmp/log"
[[ -s "$archive" && -s "$archive.asc" ]]
echo 'ok  a simulated upload failure returns nonzero and keeps signed local output'
