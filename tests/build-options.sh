#!/usr/bin/env bash
# Offline regression checks. Configure and make are stand-ins; cache and packaging
# checks invoke the service script as a user would and use real tar and sha256.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
build="${root}/check-and-build.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export DATA_DIR="${tmp}/data" NODE_VERSION=v24.9.1 SKIP_GPG_VERIFY=1
unset WITH_NPM WITHOUT_NPM WITHOUT_COREPACK PUBLISH_GITHUB_REPO SIGN_KEY_ID NOTIFY_WEBHOOK OUTPUT_UID
mkdir -p "${tmp}/source" "${tmp}/bin"

# Exercise the actual caller of the flag selector and the staging steps.
# Load only these functions so a full compiler and Alpine root are unnecessary.
sed -nE '/^(select_configure_args|compile_node|prepare_source|prune_output|add_distribution_files|verify_static)\(\) \{/,/^}/p' \
  "$build" > "${tmp}/steps.sh"
# shellcheck disable=SC1091
source "${tmp}/steps.sh"
log() { printf '%s\n' "$*"; }
die() { printf '%s\n' "$*" >&2; exit 1; }
source_dir="${tmp}/source"
staging="${tmp}/staging"
# The sourced compile_node uses both settings.
export build_log="${tmp}/compiler.log" JOBS=1
export CONFIGURE_LOG="${tmp}/configure.log"
cat > "${source_dir}/configure" <<'EOF'
#!/bin/sh
if [ "$1" = --help ]; then
  echo '--without-npm --with-corepack'
else
  printf '%s\n' "$@" >> "$CONFIGURE_LOG"
fi
EOF
chmod +x "${source_dir}/configure"
make() { :; }
if (WITHOUT_NPM=0 WITHOUT_COREPACK=1 compile_node) > "${tmp}/rejected" 2>&1; then
  echo 'compile_node accepted an unsupported Corepack exclusion' >&2
  exit 1
fi
grep -q 'WITHOUT_COREPACK=1 is not supported' "${tmp}/rejected"
[[ ! -e "$CONFIGURE_LOG" ]]
(WITHOUT_NPM=1 WITHOUT_COREPACK=0 compile_node)
grep -Fxq -- '--without-npm' "$CONFIGURE_LOG"
echo 'ok  unsupported configure flags stop before compile'

mkdir -p "${staging}/lib/node_modules/corepack/dist" "${staging}/bin" "${staging}/include" "${staging}/share"
printf '#!/bin/sh\n' > "${staging}/lib/node_modules/corepack/dist/corepack.js"
chmod +x "${staging}/lib/node_modules/corepack/dist/corepack.js"
ln -s ../lib/node_modules/corepack/dist/corepack.js "${staging}/bin/corepack"
WITHOUT_NPM=1 prune_output
[[ -x "${staging}/bin/corepack" && ! -d "${staging}/include" && ! -d "${staging}/share" ]]
echo 'ok  excluding npm retains an installed Corepack'

# Use a pinned version from a different line than the default. Only the
# verified source tree should supply the top-level documentation.
export NODE_MAJOR=24 WORK_DIR="${tmp}/work" version=v22.1.2
source_dir="$WORK_DIR/node-$version"
archive="${tmp}/source.tar.gz"
upstream="${tmp}/dist-src/node-$version"
mkdir -p "$WORK_DIR" "$upstream/doc/changelogs"
printf 'upstream license\n' > "$upstream/LICENSE"
printf 'upstream readme\n' > "$upstream/README.md"
printf 'fallback changelog\n' > "$upstream/CHANGELOG.md"
printf 'wrong line\n' > "$upstream/doc/changelogs/CHANGELOG_V24.md"
major_log="$upstream/doc/changelogs/CHANGELOG_V22.md"
printf 'pinned line\n' > "$major_log"
install_docs() {
  tar -czf "$archive" -C "${tmp}/dist-src" "node-$version"
  prepare_source
  WITHOUT_NPM=1 add_distribution_files "$staging"
}
install_docs
cmp "$staging/README.md" "$upstream/README.md"
cmp "$staging/CHANGELOG.md" "$major_log"
cmp "$staging/LICENSE" "$upstream/LICENSE"
[[ -s "$staging/NOTICE" && ! -e "$staging/LICENSE.npm" ]]
echo 'ok  pinned source selects its own README and major changelog without npm'

rm "$major_log"
install_docs
cmp "$staging/CHANGELOG.md" "$upstream/CHANGELOG.md"
echo 'ok  absent major changelog falls back to the upstream root changelog'

: > "$major_log"
tar -czf "$archive" -C "${tmp}/dist-src" "node-$version"
if (prepare_source) > "$tmp/empty" 2>&1; then exit 1; fi
grep -Fq 'missing or empty source file:' "$tmp/empty"
grep -Fq 'CHANGELOG_V22.md' "$tmp/empty"
echo 'ok  an empty major changelog stops the build before compilation'

cat > "$staging/bin/node" <<'EOF'
#!/bin/sh
case "${2:-$1}" in
  --version) echo "$version" ;;
  process.versions.openssl) echo 3.5.0 ;;
  process.config.variables.node_install_corepack) echo true ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$staging/bin/node"
DATA_DIR="$tmp/layout" WITHOUT_NPM=1 bash "$build" --check-package-layout "$staging"
rm "$staging/bin/corepack"
if DATA_DIR="$tmp/layout" WITHOUT_NPM=1 bash "$build" --check-package-layout "$staging" > "$tmp/link" 2>&1; then
  exit 1
fi
grep -Fq 'missing or broken bin/corepack' "$tmp/link"
rm -rf "$staging/lib/node_modules/corepack"
if (WITHOUT_NPM=1 OPENSSL_VERSION='' verify_static) > "$tmp/corepack" 2>&1; then exit 1; fi
grep -Fq 'configured to install Corepack' "$tmp/corepack"
echo 'ok  an enabled Corepack cannot disappear from the runtime'

case "$(uname -m)" in
  x86_64) arch=x64 ;;
  arm64|aarch64) arch=arm64 ;;
  *) echo 'unsupported test architecture' >&2; exit 1 ;;
esac
name="node-${NODE_VERSION}-linux-${arch}"
pkg="${DATA_DIR}/output/${name}"
archive="${pkg}.tar.xz"
mkdir -p "${pkg}/bin" "${pkg}/lib/node_modules/npm/bin"
printf '#!/bin/sh\n' > "${pkg}/bin/node"
chmod +x "${pkg}/bin/node"
for launcher in npm npx; do
  printf '#!/usr/bin/env node\n' > "${pkg}/lib/node_modules/npm/bin/${launcher}-cli.js"
  chmod +x "${pkg}/lib/node_modules/npm/bin/${launcher}-cli.js"
  ln -s "../lib/node_modules/npm/bin/${launcher}-cli.js" "${pkg}/bin/${launcher}"
done
printf '{}\n' > "${pkg}/lib/node_modules/npm/package.json"
for file in LICENSE LICENSE.npm NOTICE lib/node_modules/npm/LICENSE; do
  printf '%s\n' "$file" > "${pkg}/${file}"
done
if ! command -v flock >/dev/null; then
  printf '#!/bin/sh\nexit 0\n' > "${tmp}/bin/flock"
  chmod +x "${tmp}/bin/flock"
fi
export PATH="${tmp}/bin:$PATH"
printf 'old archive\n' > "$archive"
printf 'old checksum\n' > "${archive}.sha256"
printf 'signature for old archive\n' > "${archive}.asc"
bash "$build" > "${tmp}/cache-run"
[[ ! -e "${archive}.asc" ]]
(cd "${DATA_DIR}/output" && sha256sum -c "${name}.tar.xz.sha256")
sha="$(awk '{print $1}' "${archive}.sha256")"
jq -e --arg sha "$sha" '.distribution == "full" and .sha256 == $sha' "${archive}.manifest.json" >/dev/null
echo 'ok  missing manifest is repaired and changed bytes invalidate prior signature'

printf 'signature for unchanged archive\n' > "${archive}.asc"
bash "$build" > "${tmp}/cached"
[[ -s "${archive}.asc" ]]
[[ ! -e "$pkg/README.md" && ! -e "$pkg/CHANGELOG.md" ]]
echo 'ok  previously cached distributions are reused without backfilling docs'

printf 'upstream readme\n' > "$pkg/README.md"
if bash "$build" > "$tmp/partial" 2>&1; then exit 1; fi
grep -Fq 'missing or invalid CHANGELOG.md' "$tmp/partial"
echo 'ok  a partially documented cache is rejected'

export NODE_DIST_URL="file://${tmp}/dist"
mkdir -p "${tmp}/dist/${NODE_VERSION}" "${pkg}-local/bin"
printf '%064d  node-%s.tar.gz\n' 0 "${NODE_VERSION}" > "${tmp}/dist/${NODE_VERSION}/SHASUMS256.txt"
cp "${pkg}/bin/node" "${pkg}-local/bin/node"
printf 'WITHOUT_NPM=0 WITHOUT_COREPACK=1\n' > "${pkg}-local/.build-options"
WITHOUT_NPM=0 WITHOUT_COREPACK=1 bash "$build" --check > "${tmp}/same-options"
grep -Fq 'STATUS: up to date' "${tmp}/same-options"
WITHOUT_NPM=1 WITHOUT_COREPACK=0 bash "$build" --check > "${tmp}/changed-options"
grep -Fq 'STATUS: new release' "${tmp}/changed-options"
rm "${pkg}-local/.build-options"
WITHOUT_NPM=0 WITHOUT_COREPACK=1 bash "$build" --check > "${tmp}/unmarked"
grep -Fq 'STATUS: new release' "${tmp}/unmarked"
echo 'ok  changed exclusions and legacy local trees cause cache misses'
