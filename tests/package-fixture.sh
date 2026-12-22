#!/usr/bin/env bash
# Keep the historical release fixtures usable after a line leaves active tracking.
fixture_scripts() {
  local repo="$1" dest="$2"
  cp -R "$repo/.github/scripts" "$dest"
  cp "$repo/tests/fixtures/node-workflow/release-policy.json" "$dest/"
  # Pair the frozen policy with the original records, even after a real -r2 ships.
  printf '{}\n' > "$dest/release-retirements.json"
  PYTHONPATH="$dest" python3 -BP - <<'PY'
import json
from node_release_inventory import BEFORE_LOCK, INVENTORY, RELEASES
INVENTORY.write_text(json.dumps({tag: item for tag, item in RELEASES.items() if item["id"] in BEFORE_LOCK}))
PY
}

# Independent example of the original full archive format. No Node install required.
write_package_tree() {
  local root="$1" payload="$2"
  mkdir -p "${root}/bin" "${root}/lib/node_modules/npm/bin"
  printf '#!/usr/bin/env node\n' > "${root}/lib/node_modules/npm/bin/npm-cli.js"
  printf '#!/usr/bin/env node\n' > "${root}/lib/node_modules/npm/bin/npx-cli.js"
  printf '{}\n' > "${root}/lib/node_modules/npm/package.json"
  printf 'npm license\n' > "${root}/lib/node_modules/npm/LICENSE"
  printf 'node license\n' > "${root}/LICENSE"
  printf 'npm license\n' > "${root}/LICENSE.npm"
  printf '%s\n' "${payload}" > "${root}/NOTICE"
  printf '#!/bin/sh\necho 3.5.10\n' > "${root}/bin/node"
  chmod 755 "${root}/bin/node" "${root}/lib/node_modules/npm/bin/"*-cli.js
  ln -s ../lib/node_modules/npm/bin/npm-cli.js "${root}/bin/npm"
  ln -s ../lib/node_modules/npm/bin/npx-cli.js "${root}/bin/npx"
}

pack_asset() {
  local dir="$1" version="$2" payload="$3"
  local name="node-${version}-linux-${4:-x64}"
  local tree="${dir}/tree-${version}"
  rm -rf "${tree}"
  # Exercise recovery for the original full archives, before the two docs.
  write_package_tree "${tree}/${name}" "$payload"
  tar -C "${tree}" -cJf "${dir}/${name}.tar.xz" "${name}"
  (
    cd "${dir}" || exit
    sha256sum "${name}.tar.xz" > "${name}.tar.xz.sha256"
  )
  jq -n \
    --arg archive "${name}.tar.xz" \
    --arg sha "$(awk 'NR==1 { print $1 }' "${dir}/${name}.tar.xz.sha256")" \
    '{distribution:"full", archive:$archive, sha256:$sha, npm:true, npx:true,
      licenses:["LICENSE","LICENSE.npm","NOTICE"]}' \
    > "${dir}/${name}.tar.xz.manifest.json"
  rm -rf "${tree}"
}
