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

# Exercise the actual caller of the flag selector as well as the staging prune.
# Load only these functions so a full compiler and Alpine root are unnecessary.
sed -n '/^select_configure_args() {/,/^}/p;/^compile_node() {/,/^}/p;/^prune_output() {/,/^}/p' \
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

mkdir -p "${staging}/lib/node_modules/corepack/dist" "${staging}/bin" "${staging}/include"
printf '#!/bin/sh\n' > "${staging}/lib/node_modules/corepack/dist/corepack.js"
chmod +x "${staging}/lib/node_modules/corepack/dist/corepack.js"
ln -s ../lib/node_modules/corepack/dist/corepack.js "${staging}/bin/corepack"
WITHOUT_NPM=1 prune_output
[[ -x "${staging}/bin/corepack" && ! -d "${staging}/include" ]]
echo 'ok  excluding npm retains an installed Corepack'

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
printf 'signature for unchanged archive\n' > "${archive}.asc"
bash "$build" > "${tmp}/cached"
[[ -s "${archive}.asc" ]]
echo 'ok  missing manifest is repaired and changed bytes invalidate prior signature'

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
