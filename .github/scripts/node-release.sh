#!/usr/bin/env bash
# Decide which pinned Node.js versions a public repository still needs, and
# publish linux-x64 artifacts onto node-vX.Y.Z releases.
#
# This file does not compile Node.js. Compilation stays in check-and-build.sh.
# Version selection matches find_latest there: the first index.json entry for
# that major whose version is vMAJOR.MINOR.PATCH and whose files include src.
#
#   node-release.sh plan --repo owner/name --majors 22,24,26 [--index FILE]
#   node-release.sh publish --repo owner/name --version v24.11.1 --assets-dir DIR
#
# plan writes the full versions to build, one per line. Majors with no stable
# source release are reported on stderr and omitted.
# publish creates a missing release with --latest=false, then uploads the
# tar.xz, the sha256 sidecar, and a detached signature when that file is
# already present. Existing asset names are left in place.
#
# REPO_PRIVATE must be the string false before any network call. The string
# true skips plan and refuses publish.
# Live GitHub calls need GITHUB_TOKEN or GH_TOKEN so an auth failure is not
# treated as a missing release. The token is not placed on a command line.
# Offline checks set RELEASE_FIXTURE_DIR and, for plan, --index.

set -euo pipefail

repo=""
tag=""
token=""
tmp=""
rel_status=""
rel_body=""

usage() {
  cat <<'USAGE'
Usage:
  node-release.sh plan --repo owner/name --majors 22,24,26 [--index FILE]
  node-release.sh publish --repo owner/name --version vX.Y.Z --assets-dir DIR

plan prints versions whose canonical node-<version>-linux-x64.tar.xz is
missing. An existing tar without a matching full-distribution manifest is
an error, not a build, and is not overwritten.
publish uploads that archive, its .sha256, its .manifest.json, and an
optional .asc.

Environment:
  REPO_PRIVATE=false     Required. true skips plan and blocks publish.
  GITHUB_TOKEN, GH_TOKEN Live GitHub auth. Not passed as an argument.
  RELEASE_FIXTURE_DIR    Offline release responses: $dir/<tag>.http and .json.
                         Does not contact the network.
  GH_BIN                 Optional gh executable, used by publish.
USAGE
}

die() {
  echo "ERROR: $*" >&2
  exit 1
}

cleanup() {
  if [[ -n "${tmp}" ]]; then
    rm -rf "$tmp"
  fi
}

arm_cleanup() {
  tmp="$(mktemp -d)"
  trap cleanup EXIT
}

require_public() {
  local mode="$1"
  case "${REPO_PRIVATE:-}" in
    false) ;;
    true)
      if [[ "$mode" == "skip" ]]; then
        echo "skip: repository.private is true; not resolving versions or releases" >&2
        exit 0
      fi
      die "refusing to publish: repository.private is true"
      ;;
    *)
      die "refusing to continue: REPO_PRIVATE must be false (repository.private == false)"
      ;;
  esac
}

validate_repo() {
  [[ "$repo" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || die "repo must look like owner/name"
}

# Same filter as find_latest in check-and-build.sh.
select_version() {
  local major="$1"
  local index="$2"
  jq -r --arg major "$major" '
    first(.[] | select(
      (.version | test("^v" + $major + "\\.[0-9]+\\.[0-9]+$"))
      and ((.files // []) | index("src") != null)
    ) | .version) // empty
  ' "$index"
}

classify_status() {
  local looked_up="$1"
  case "$rel_status" in
    200)
      if [[ ! -s "$rel_body" ]] || ! jq -e 'type == "object" and ((.assets // []) | type == "array")' "$rel_body" >/dev/null; then
        die "release lookup for ${looked_up} returned invalid JSON (not a missing release)"
      fi
      ;;
    404) ;;
    000)
      die "release lookup for ${looked_up} failed (network), not a missing release"
      ;;
    401 | 403)
      die "release lookup HTTP ${rel_status} for ${looked_up} is an authentication or permission failure, not a missing release"
      ;;
    *)
      die "release lookup HTTP ${rel_status} for ${looked_up} is an API failure, not a missing release"
      ;;
  esac
}

load_release() {
  local looked_up="$1"
  local http_file="" body_file="" url="" curl_rc=0
  local -a curl_args=()

  if [[ -n "${RELEASE_FIXTURE_DIR:-}" ]]; then
    http_file="${RELEASE_FIXTURE_DIR}/${looked_up}.http"
    body_file="${RELEASE_FIXTURE_DIR}/${looked_up}.json"
    [[ -f "$http_file" ]] || die "release fixture missing for ${looked_up} (offline mode does not guess a missing release)"
    rel_status="$(tr -d '[:space:]' < "$http_file")"
    rel_body="${tmp}/release-${looked_up}.json"
    if [[ -s "$body_file" ]]; then
      cp "$body_file" "$rel_body"
    else
      printf '%s\n' '{}' > "$rel_body"
    fi
    if [[ "$rel_status" == "200" && ! -s "$body_file" ]]; then
      die "release fixture for ${looked_up} has HTTP 200 without a JSON body"
    fi
  else
    [[ -n "$token" ]] || die "GITHUB_TOKEN is required so an authentication failure is not treated as a missing release"
    url="https://api.github.com/repos/${repo}/releases/tags/${looked_up}"
    rel_body="${tmp}/release-${looked_up}.json"
    if [[ -n "$token" ]]; then
      (
        umask 077
        printf 'Authorization: Bearer %s\n' "$token" > "${tmp}/auth-header"
      )
    fi
    curl_args=(
      --silent --show-error --location
      --retry 2
      --connect-timeout 30
      --max-time 60
      -H "Accept: application/vnd.github+json"
      -H "X-GitHub-Api-Version: 2022-11-28"
      -H "@${tmp}/auth-header"
      -o "$rel_body"
      -w "%{http_code}"
    )
    set +e
    rel_status="$(curl "${curl_args[@]}" "$url")"
    curl_rc=$?
    set -e
    if [[ "$curl_rc" -ne 0 || -z "$rel_status" ]]; then
      rel_status=000
    fi
  fi

  [[ "$rel_status" =~ ^[0-9]{3}$ ]] || die "release lookup for ${looked_up} returned status '${rel_status}' (not a missing release)"
  classify_status "$looked_up"
}

require_full_archive() {
  local archive="$1" listing="" entry
  listing="$(tar -tJf "${archive}")" || die "full archive is not a readable tar.xz: ${archive}"
  for entry in \
    bin/node \
    bin/npm \
    bin/npx \
    lib/node_modules/npm/bin/npm-cli.js \
    lib/node_modules/npm/LICENSE \
    LICENSE \
    LICENSE.npm \
    NOTICE
  do
    grep -E -q "(^|/)${entry}$" <<< "${listing}" || die "full archive is missing ${entry}"
  done
}

canonical_names() {
  local version="$1"
  canon_tar="node-${version}-linux-x64.tar.xz"
  canon_sha="${canon_tar}.sha256"
  canon_manifest="${canon_tar}.manifest.json"
}

read_asset() {
  local name="$1" dest="$2" id=""
  if [[ -n "${RELEASE_FIXTURE_DIR:-}" ]]; then
    [[ -f "${RELEASE_FIXTURE_DIR}/files/${name}" ]] ||
      die "existing ${canon_tar} is not a verified full distribution and will not be overwritten (missing ${name})"
    cp "${RELEASE_FIXTURE_DIR}/files/${name}" "${dest}"
    return
  fi
  id="$(jq -r --arg n "${name}" '.assets[] | select(.name == $n) | .id' "${rel_body}")"
  [[ "${id}" =~ ^[0-9]+$ ]] ||
    die "existing ${canon_tar} is not a verified full distribution and will not be overwritten (no id for ${name})"
  curl --silent --show-error --location --fail \
    --retry 2 --connect-timeout 30 --max-time 60 \
    -H "Accept: application/octet-stream" \
    -H "@${tmp}/auth-header" \
    -o "${dest}" \
    "https://api.github.com/repos/${repo}/releases/assets/${id}" ||
    die "existing ${canon_tar} is not a verified full distribution and will not be overwritten (could not read ${name})"
}

# 0 = build, 1 = already verified. Dies when the canonical tar exists but
# cannot be shown to be a full distribution.
canonical_release_state() {
  local version="$1"
  local manifest_sha="" sidecar_sha=""
  canonical_names "${version}"
  if ! asset_present "${canon_tar}"; then
    echo "build: ${version} missing ${canon_tar}" >&2
    return 0
  fi
  if ! asset_present "${canon_sha}" || ! asset_present "${canon_manifest}"; then
    die "existing ${canon_tar} is not a verified full distribution and will not be overwritten"
  fi
  read_asset "${canon_sha}" "${tmp}/sidecar.sha256"
  read_asset "${canon_manifest}" "${tmp}/full.manifest.json"
  sidecar_sha="$(awk 'NR==1 { print tolower($1) }' "${tmp}/sidecar.sha256")"
  manifest_sha="$(jq -r '.sha256 // empty' "${tmp}/full.manifest.json" | tr 'A-F' 'a-f')"
  if ! jq -e --arg archive "${canon_tar}" --arg sha "${sidecar_sha}" \
      '.distribution == "full" and .archive == $archive and (.sha256 | ascii_downcase) == $sha and .npm == true and .npx == true' \
      "${tmp}/full.manifest.json" >/dev/null; then
    die "existing ${canon_tar} is not a verified full distribution and will not be overwritten"
  fi
  [[ "${manifest_sha}" == "${sidecar_sha}" && "${sidecar_sha}" =~ ^[0-9a-f]{64}$ ]] ||
    die "existing ${canon_tar} is not a verified full distribution and will not be overwritten"
  echo "present: ${version} already has verified full ${canon_tar}" >&2
  return 1
}

asset_present() {
  local name="$1"
  local result="" rc=0
  set +e
  result="$(jq -r --arg n "$name" '[(.assets // [])[].name] | if index($n) then "yes" else "no" end' "$rel_body")"
  rc=$?
  set -e
  [[ "$rc" -eq 0 ]] || die "could not read release assets for ${tag} (not a missing release)"
  [[ "$result" == "yes" ]]
}

gh_cmd() {
  local bin="${GH_BIN:-gh}"
  if [[ "$bin" == "gh" ]] && ! command -v gh >/dev/null 2>&1; then
    die "gh is not installed"
  fi
  GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 "$bin" "$@"
}

write_notes() {
  local dest="$1"
  local version="$2"
  local repo_name="$3"
  cat > "$dest" <<NOTES
This is an unofficial community build of Node.js ${version}, produced by
[node-static-build-service](https://github.com/${repo_name}).

It is **not affiliated with, endorsed by, or sponsored by** the OpenJS
Foundation or the Node.js project.

The node binary is fully statically linked (--enable-static --fully-static)
and **cannot load native addons**. This canonical archive also contains the
npm and npx bundled with this Node.js release. Those are JavaScript
scripts, not static executables. Put the archive's bin directory first on
PATH so #!/usr/bin/env node runs this node. Corepack follows that Node.js
version's own default. This build does not pass --with-corepack and does
not download yarn or pnpm. The TC39 Temporal JavaScript API is not included.

The tag node-${version} is a Node.js build. It is separate from
node-static-build-service project tags such as 0.1.0, and this release is
not marked Latest.

Official Node.js release notes: https://github.com/nodejs/node/releases/tag/${version}

Verify a download with sha256sum -c on the .sha256 asset (macOS: shasum -a 256 -c).
If a .asc asset is present, verify it with gpg --verify against the tar.xz.

The archive includes the Node.js LICENSE, npm's LICENSE.npm, and a NOTICE.
A .manifest.json asset says distribution=full and repeats the archive
sha256. OpenSSL is the copy bundled with this Node.js release. This
workflow publishes the canonical linux-x64 asset. Existing assets are not
overwritten. The source version was pinned from
https://nodejs.org/dist/index.json.
NOTES
}

create_release() {
  local version="$1"
  local notes="${tmp}/release-notes.md"
  write_notes "$notes" "$version" "$repo"
  if ! gh_cmd release create "$tag" \
    --repo "$repo" \
    --title "Node.js ${version} static (unofficial build)" \
    --notes-file "$notes" \
    --latest=false; then
    load_release "$tag"
    if [[ "$rel_status" == "200" ]]; then
      echo "release ${tag} already exists" >&2
      return 0
    fi
    die "failed to create ${tag}"
  fi
  echo "created: ${tag} (not marked Latest)" >&2
}

upload_asset() {
  local kind="$1"
  local file="$2"
  local base
  base="$(basename "$file")"
  if [[ "$rel_status" == "200" ]] && asset_present "$base"; then
    echo "keep: ${tag} already has ${base}; not overwriting" >&2
    return 0
  fi
  if [[ ! -s "$file" ]]; then
    case "$kind" in
      sha|manifest)
        die "refusing to publish ${tag} without ${base}"
        ;;
      asc) return 0 ;;
      tar) die "local tarball missing: ${file}" ;;
      *) die "internal: unknown asset kind ${kind}" ;;
    esac
  fi
  if ! gh_cmd release upload "$tag" "$file" --repo "$repo"; then
    load_release "$tag"
    if [[ "$rel_status" == "200" ]] && asset_present "$base"; then
      echo "keep: ${tag} already has ${base}; not overwriting" >&2
      return 0
    fi
    die "upload failed for ${base} (not a missing-release condition)"
  fi
  echo "uploaded: ${base} to ${tag}" >&2
}

cmd_plan() {
  local majors="22,24,26"
  local index_file=""
  local version="" major="" m="" index_path=""
  local -a major_list=() selected=()
  local -A seen=()

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --majors)
        majors="${2:?}"
        shift 2
        ;;
      --index)
        index_file="${2:?}"
        shift 2
        ;;
      --repo)
        repo="${2:?}"
        shift 2
        ;;
      -h | --help)
        usage
        exit 0
        ;;
      *) die "unknown argument: $1" ;;
    esac
  done

  require_public skip
  [[ -n "$repo" ]] || die "--repo is required"
  validate_repo
  if [[ -n "${RELEASE_FIXTURE_DIR:-}" && -z "$index_file" ]]; then
    die "RELEASE_FIXTURE_DIR requires --index (offline mode does not download the index)"
  fi

  arm_cleanup
  token="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
  if [[ -n "$index_file" ]]; then
    [[ -f "$index_file" ]] || die "index file not found: ${index_file}"
    index_path="$index_file"
  else
    index_path="${tmp}/index.json"
    if ! curl --fail --location --silent --show-error --retry 2 \
      --connect-timeout 30 --max-time 60 \
      --output "$index_path" \
      "https://nodejs.org/dist/index.json"; then
      die "could not download https://nodejs.org/dist/index.json (network); not treating that as no stable release"
    fi
  fi
  jq -e 'type == "array"' "$index_path" >/dev/null || die "index is not a JSON array"

  IFS=',' read -r -a major_list <<< "$majors"
  [[ ${#major_list[@]} -gt 0 ]] || die "--majors is empty"
  for m in "${major_list[@]}"; do
    major="${m//[[:space:]]/}"
    [[ -n "$major" ]] || die "empty major in --majors"
    case "$major" in
      22 | 24 | 26) ;;
      *) die "unsupported major: ${major}" ;;
    esac
    if [[ -n "${seen[$major]:-}" ]]; then
      continue
    fi
    seen[$major]=1
    if ! version="$(select_version "$major" "$index_path")"; then
      die "could not read the Node.js index"
    fi
    if [[ -z "$version" ]]; then
      echo "skip: major ${major} has no stable source release" >&2
      continue
    fi
    [[ "$version" =~ ^v(22|24|26)\.[0-9]+\.[0-9]+$ ]] || die "index returned unexpected version '${version}' for major ${major}"
    [[ "$version" == "v${major}."* ]] || die "index returned ${version} for major ${major}"

    tag="node-${version}"
    load_release "$tag"
    case "$rel_status" in
      404)
        echo "build: ${version} missing node-${version}-linux-x64.tar.xz (release not found)" >&2
        selected+=("$version")
        ;;
      200)
        if canonical_release_state "${version}"; then
          selected+=("$version")
        fi
        ;;
      *) die "internal: unclassified status ${rel_status} for ${tag}" ;;
    esac
  done

  if [[ ${#selected[@]} -gt 0 ]]; then
    printf '%s\n' "${selected[@]}"
  fi
}

cmd_publish() {
  local version="" assets_dir=""
  local tar="" sha="" asc="" manifest="" manifest_sha="" sidecar_sha=""

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --version)
        version="${2:?}"
        shift 2
        ;;
      --repo)
        repo="${2:?}"
        shift 2
        ;;
      --assets-dir)
        assets_dir="${2:?}"
        shift 2
        ;;
      -h | --help)
        usage
        exit 0
        ;;
      *) die "unknown argument: $1" ;;
    esac
  done

  require_public deny
  [[ -n "$repo" ]] || die "--repo is required"
  [[ -n "$version" ]] || die "--version is required"
  [[ -n "$assets_dir" ]] || die "--assets-dir is required"
  validate_repo
  [[ "$version" =~ ^v(22|24|26)\.[0-9]+\.[0-9]+$ ]] || die "unexpected version: ${version}"
  [[ -d "$assets_dir" ]] || die "assets directory not found: ${assets_dir}"

  tag="node-${version}"
  canonical_names "${version}"
  tar="${assets_dir}/${canon_tar}"
  if [[ -s "${tar}" ]]; then
    require_full_archive "${tar}"
  fi
  sha="${tar}.sha256"
  asc="${tar}.asc"
  manifest="${assets_dir}/${canon_manifest}"
  if [[ -s "$tar" && -s "$sha" ]]; then
    if ! (cd "$assets_dir" && sha256sum --strict --quiet -c "$(basename "$sha")"); then
      die "checksum mismatch for $(basename "$tar")"
    fi
  fi
  if [[ -s "$tar" && -s "$manifest" && -s "$sha" ]]; then
    manifest_sha="$(jq -r '.sha256 // empty' "$manifest" | tr 'A-F' 'a-f')"
    sidecar_sha="$(awk 'NR==1 { print tolower($1) }' "$sha")"
    [[ "$manifest_sha" == "$sidecar_sha" ]] ||
      die "manifest sha256 does not match ${canon_sha}"
  fi

  arm_cleanup
  token="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
  load_release "$tag"
  if [[ "$rel_status" == "200" ]] && asset_present "${canon_tar}"; then
    if ! asset_present "${canon_sha}" || ! asset_present "${canon_manifest}"; then
      die "existing ${canon_tar} is not a verified full distribution and will not be overwritten"
    fi
  fi
  if [[ "$rel_status" == "404" && ! -s "$tar" ]]; then
    die "local tarball missing for ${tag}; release was not created"
  fi
  if [[ "$rel_status" == "404" ]]; then
    create_release "$version"
  fi
  upload_asset tar "$tar"
  upload_asset sha "$sha"
  upload_asset manifest "$manifest"
  upload_asset asc "$asc"
}

case "${1:-}" in
  plan)
    shift
    cmd_plan "$@"
    ;;
  publish)
    shift
    cmd_publish "$@"
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
