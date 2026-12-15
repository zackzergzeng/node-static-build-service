#!/usr/bin/env bash
# Real, disposable OpenPGP keys and a local GitHub double, no network.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
build="${1:-$root/check-and-build.sh}"
here="$(dirname "$build")"
[[ ! -d "$here/.github" ]] || here+=/.github/scripts
# shellcheck source=tests/package-fixture.sh
source "$root/tests/package-fixture.sh"
tmp="$(mktemp -d)"
keys=$tmp/gpg
export GH_BIN="$tmp/gh" GH_LOG="$tmp/uploads" NODE_VERSION=v24.24.0
export RELEASE_FIXTURE_DIR="$tmp/releases" SIGN_OUTPUT="$tmp/signed"
unset GH_TOKEN GITHUB_TOKEN PUBLISH_GITHUB_REPO SIGN_KEY_ID GNUPGHOME NOTIFY_WEBHOOK OPENSSL_VERSION
trap 'gpgconf --homedir "$keys" --kill all || true; rm -rf "$tmp"' EXIT
mkdir -m 700 "$keys" "$RELEASE_FIXTURE_DIR" "$tmp/dist" "$SIGN_OUTPUT"
printf '404\n' > "$RELEASE_FIXTURE_DIR/node-$NODE_VERSION.http"
cat > "$GH_BIN" <<'MOCK'
#!/bin/sh
set -eu
[ "$GH_TOKEN" = 'test-token' ]
[ "$GNUPGHOME" != "$TEST_PRIVATE_HOME" ]
# Only the exported public key is available in the uploader's keyring.
[ -z "$(gpg --batch --list-secret-keys --with-colons 2>/dev/null)" ]
echo "$@" >> "$GH_LOG"
if [ "$2" = upload ] && [ "${FAIL_UPLOAD:-}" = yes ]; then exit 1; fi
MOCK
chmod +x "$GH_BIN"
export TEST_PRIVATE_HOME="$keys"
case "$(uname -m)" in
  x86_64) arch=x64 ;;
  arm64|aarch64) arch=arm64 ;;
  *) exit 1 ;;
esac
file="node-$NODE_VERSION-linux-$arch.tar.xz"
cd "$tmp/dist"
pack_asset "$PWD" "$NODE_VERSION" "signing" "$arch"
tar -xJf "$file"
printf '{"runtime":{"openssl":"3.5.10"}}\n' > "${file%.tar.xz}/dependencies.json"
# A publisher must not run bin/node, even to determine the OpenSSL version.
# shellcheck disable=SC2016  # GH_LOG belongs to the fake executable.
printf '#!/bin/sh\ntouch "$GH_LOG.executed"\nexit 1\n' > "${file%.tar.xz}/bin/node"
tar -cJf "$file" "${file%.tar.xz}"
sha256sum "$file" > "$file.sha256"
EXPECTED_SHA256="$(cut -d' ' -f1 "$file.sha256")"
export EXPECTED_SHA256
jq --arg digest "$EXPECTED_SHA256" '.sha256=$digest' "$file.manifest.json" > manifest
mv manifest "$file.manifest.json"

reject() {
  if "$@" > "$tmp/reject.log" 2>&1; then echo "unexpected success: $1" >&2; exit 1; fi
}
for var in GH_TOKEN GITHUB_TOKEN SIGN_KEY_ID GNUPGHOME PUBLISH_GITHUB_REPO NOTIFY_WEBHOOK; do
  reject env "$var=forbidden" bash "$build" --print-distribution
  grep -Fq "Remove $var" "$tmp/reject.log"
done
echo 'ok  reject release credentials before touching the build directory'

key() { gpg --homedir "$keys" --batch --pinentry-mode loopback --passphrase '' "$@"; }
fingerprint() {
  key --with-colons --list-keys "$1" | awk -F: '$1=="fpr" && !seen++ {print $10}'
}
sign() {
  GNUPGHOME="$keys" bash "$here/node-deliver.sh" sign
}
publish() {
  GH_TOKEN=test-token PUBLISH_GITHUB_REPO=example/node bash "$here/node-deliver.sh" publish
}

export SIGN_KEY_ID=0000000000000000
reject sign
key --quick-generate-key 'Primary signer' ed25519 cert 0
primary="$(fingerprint 'Primary signer')"
key --quick-add-key "$primary" ed25519 sign 0
export SIGN_KEY_ID="$primary"
GH_TOKEN=forbidden reject sign
GNUPGHOME="$keys" reject publish
reject bash "$here/node-deliver.sh" verify
EXPECTED_SHA256=bad reject sign
sign
cp "$SIGN_OUTPUT/$file.asc" "$SIGN_OUTPUT/public.asc" .
sign
cmp "$file.asc" "$SIGN_OUTPUT/$file.asc"
subkey="$(key --with-colons --with-subkey-fingerprint --list-keys "$primary" |
  awk -F: '$1=="fpr" && ++n==2 {print $10}')"
[[ -n "$subkey" ]]
SIGN_KEY_ID="$subkey!" sign
SIGN_KEY_ID="$primary!" reject sign
echo 'ok  isolated signing, exact subkey selection and idempotent retries'

rm "$file.sha256" "$file.manifest.json"
SIGN_KEY_ID="$primary!" reject sign
sign
cp "$SIGN_OUTPUT/$file.sha256" "$SIGN_OUTPUT/$file.manifest.json" .
sha256sum -c "$file.sha256"
cmp "$file.asc" "$SIGN_OUTPUT/$file.asc"
echo 'ok  a trusted existing signature restores both metadata files without repacking'

key --quick-generate-key 'Other signer' ed25519 sign 0
other="$(fingerprint 'Other signer')"
SIGN_KEY_ID="$other" reject sign
cp "$file.asc" "$tmp/saved"
echo 'invalid signature' > "$file.asc"
reject sign
reject publish
[[ ! -s "$GH_LOG" ]]
cp "$tmp/saved" "$file.asc"
EXPECTED_SHA256=bad reject publish
FAIL_UPLOAD=yes reject publish
[[ -s "$file" && -s "$file.asc" ]]
publish
grep -Fq "$file.asc" "$GH_LOG"
[[ ! -e "$GH_LOG.executed" ]]
echo 'ok  publisher verifies with only a public key and never runs the downloaded node'
