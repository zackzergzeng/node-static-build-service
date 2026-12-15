#!/usr/bin/env bash
# Runs on a native runner against the archive from the real example build.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
config="$root/dependencies.example.json"
version="$(jq -er .node "$config")"
case "$(uname -m)" in
  x86_64) arch=x64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) exit 1 ;;
esac
cd "${1:?supply the build output directory}"
shopt -s nullglob
archives=(node-"$version"-linux-"$arch"-custom-*.tar.xz)
[[ ${#archives[@]} == 1 && ! -e "node-$version-linux-$arch.tar.xz" ]]
archive="${archives[0]}"
[[ ! -e "$archive.manifest.json" && ! -e "$archive.asc" ]]
sha256sum -c "$archive.sha256"
temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT
tar -xJf "$archive" -C "$temp"
package="$temp/${archive%.tar.xz}"
export PATH="$package/bin:/usr/bin:/bin" HOME="$temp"
bash "$root/check-and-build.sh" --config "$config" --check-package-layout "$package"
timeout 60 node "$root/.github/scripts/node-smoke.js" "$version" "$arch"
jq -e --slurpfile config "$config" '
  .configuration.node == $config[0].node and
  (.overrides | length > 0) and
  (.overrides | all(.sha256 | test("^[a-f0-9]{64}$"))) and
  .runtime.uv == $config[0].dependencies.uv.version and
  .runtime.acorn == $config[0].dependencies.acorn.version and
  .runtime.npm == $config[0].dependencies.npm.version and
  .runtime.openssl == $config[0].dependencies.openssl
' "$package/DEPENDENCIES.json"
readelf -lW "$package/bin/node" > "$temp/headers"
readelf -dW "$package/bin/node" > "$temp/dynamic"
if grep -qw INTERP "$temp/headers" || grep -q '(NEEDED)' "$temp/dynamic"; then
  echo 'Custom executable is not fully static' >&2
  exit 1
fi

# Test an actual offline installation and execution with the customized npm.
mkdir -p "$temp/app/dep"
cd "$temp/app"
echo '{"name":"offline-smoke","version":"1.0.0","private":true}' > package.json
echo '{"name":"check-dependency","version":"1.0.0","bin":"cli.js"}' > dep/package.json
printf '#!/usr/bin/env node\nconsole.log(process.versions.uv)\n' > dep/cli.js
chmod +x dep/cli.js
npm install --offline --ignore-scripts --no-audit --no-fund --install-links ./dep
[[ "$(npx --offline --no-install check-dependency)" == "$(node -p 'process.versions.uv')" ]]
echo "Verified $archive with a local npm install and npx"
