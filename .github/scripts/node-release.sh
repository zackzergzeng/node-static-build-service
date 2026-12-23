#!/usr/bin/env bash
# Decide which pinned Node.js versions a public repository still needs, and
# publish linux-x64 and linux-arm64 artifacts onto node-vX.Y.Z releases.
#
# This file does not compile Node.js. Compilation stays in check-and-build.sh.
# Version selection matches find_latest there: the first index.json entry for
# that major whose version is vMAJOR.MINOR.PATCH and whose files include src.
#
#   node-release.sh plan --repo owner/name [--majors all|LIST] [--index FILE]
#   node-release.sh publish --repo owner/name --version v24.11.1 --assets-dir DIR
#
# plan writes the full versions to build, one per line. Majors with no stable
# source release are reported on stderr and omitted.
# Both publishers stage new releases in drafts and preserve Latest.
# A self-hosted signature must verify
# with SIGN_KEY_ID. Existing asset names are left in place.
#
# REPO_PRIVATE must be the string false before any network call. The string
# true skips plan and refuses publish.
# Live GitHub calls need GITHUB_TOKEN or GH_TOKEN so an auth failure is not
# treated as a missing release. The token is not placed on a command line.
# Offline checks set RELEASE_FIXTURE_DIR and, for plan, --index.

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=.github/scripts/node-common.sh
source "$script_dir/node-common.sh"

repo=""
tag=""
token=""
tmp=""
rel_status=""
rel_body=""
arch=x64
notes_file=""
uploaded=0
staging_commit=""

usage() {
  cat <<'USAGE'
Usage:
  node-release.sh plan --repo owner/name [--majors all|LIST] [--index FILE] [--build-only]
                       [--arch x64|arm64|all] [--repair-list FILE] [--error-list FILE]
  node-release.sh publish --repo owner/name --version vX.Y.Z[-rN] --assets-dir DIR
                          [--arch x64|arm64] [--self-hosted --notes-file FILE]
                          [--signing-output FILE]

plan prints versions whose node-<version>-linux-<arch>.tar.xz (default x64) is
missing or needs its metadata completed. --majors accepts all tracked majors
(default) or a comma-separated subset. An unverified existing archive is
never overwritten. --build-only resolves versions without checking releases.
--repair-list separates metadata-only repairs from versions requiring a build.
With --arch all the lists contain one "version arch" pair per line.
--error-list collects failed targets for a separate failing CI check. Without
it plan returns nonzero after emitting all unaffected targets.
publish uploads that archive, its .sha256 and its .manifest.json.
Only a self-hosted publish with SIGN_KEY_ID can supply an .asc.
--signing-output emits the tested SHA-256 only for identical published bytes.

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
  python3 -B "$script_dir/node_release_inventory.py" "$repo" "$looked_up" "$rel_status" "$rel_body" "$canon_tar"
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
    if [[ -n "$staging_commit" ]]; then
      python3 -B "$script_dir/sign-node.py" lookup "${looked_up#node-}" > "$rel_body"
      rel_status=404
      if [[ -s "$rel_body" ]]; then rel_status=200; fi
      classify_status "$looked_up"
      return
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

canonical_names() {
  local version="$1"
  canon_tar="node-${version}-linux-${arch}.tar.xz"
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
    --retry 2 --connect-timeout 30 --max-time 600 \
    -H "Accept: application/octet-stream" \
    -H "@${tmp}/auth-header" \
    -o "${dest}" \
    "https://api.github.com/repos/${repo}/releases/assets/${id}" ||
    die "existing ${canon_tar} is not a verified full distribution and will not be overwritten (could not read ${name})"
}

conflict() {
  die "existing ${canon_tar} is not a verified full distribution and will not be overwritten ($*)"
}

asset_present() {
  [[ "$rel_status" == 200 ]] &&
    jq -e --arg n "$1" 'any(.assets[]?; .name == $n)' "$rel_body" >/dev/null
}

require_mutable() {
  if [[ "$rel_status" == 200 ]] && jq -e '.immutable == true' "$rel_body" >/dev/null; then
    die "$tag is immutable. Inspect the missing assets and use a reviewed revision for any replacement."
  fi
}

asset_digest() {
  jq -er --arg n "$1" '.assets[] | select(.name == $n and .state == "uploaded") |
    .digest | capture("^sha256:(?<hash>[0-9a-f]{64})$").hash' "$rel_body"
}

check_metadata() {
  metadata check "$canon_tar" "$3" "$1" "$2"
}

# Bind every existing sidecar to the archive digest. A missing sidecar may
# be repaired only after verifying the contents of those exact archive bytes.
inspect_remote() {
  local local_hash="${1:-}" name
  remote_hash=""
  missing_metadata=0
  if asset_present "$canon_tar"; then
    remote_hash="$(asset_digest "$canon_tar")" || conflict "missing GitHub archive digest"
  fi
  for name in "$canon_sha" "$canon_manifest"; do
    if asset_present "$name"; then
      read_asset "$name" "$tmp/$name"
      if [[ -n "${remote_hash:-$local_hash}" ]]; then
        check_metadata "$name" "$tmp/$name" "${remote_hash:-$local_hash}" ||
          conflict "checksum mismatch or invalid ${name}"
      fi
    else
      missing_metadata=1
    fi
  done
  if [[ -n "$remote_hash" && "$missing_metadata" == 1 && "$remote_hash" != "$local_hash" ]]; then
    read_asset "$canon_tar" "$tmp/remote.tar.xz"
    [[ "$(file_sha "$tmp/remote.tar.xz")" == "$remote_hash" ]] || conflict "GitHub archive digest mismatch"
    require_full_archive "$tmp/remote.tar.xz" "$canon_tar"
  fi
}

signing_assets_present() {
  local suffix
  for suffix in asc pub.asc asc.sigstore.json; do
    asset_digest "${canon_tar}.$suffix" >/dev/null 2>&1 || return 1
  done
}

# Run in a subshell so a conflict or failed lookup stops only this target.
# stdout is one disposition. Detailed diagnostics always go to stderr.
plan_target() {
  local version="$1"
  tag="node-$version"
  canonical_names "$version"
  load_release "$tag"
  if [[ "$rel_status" == 404 ]]; then
    echo "build: ${version} missing ${canon_tar} (release not found)" >&2
    echo build
    return
  fi
  if ! asset_present "$canon_tar"; then
    require_mutable
    echo "build: ${version} missing ${canon_tar}" >&2
    echo build
    return
  fi
  inspect_remote
  if [[ "$missing_metadata" == 1 ]]; then
    require_mutable
    echo "repair: $canon_tar has missing sidecars" >&2
    echo repair
    return
  fi
  signing_assets_present || die "$tag $arch has missing signing assets. Retry signing with the original smoke-tested SHA-256."
  echo "present: ${version} already has verified full ${canon_tar} metadata; signature audit follows separately" >&2
  echo present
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
  local repo_name="$3" upstream="${2%-r*}" previous revision
  local rebuild=""
  if [[ "$version" != "$upstream" ]]; then
    revision="${version##*-r}"
    previous="$upstream"
    if (( revision > 2 )); then previous+="-r$((revision - 1))"; fi
    rebuild="Package revision r$revision supersedes [node-$previous](https://github.com/$repo_name/releases/tag/node-$previous).
The upstream Node.js version remains $upstream. Replace the installed binary to pick up static runtime changes.
See build-info.json in each archive for the exact build environment."
  fi
  cat > "$dest" <<NOTES
This is an unofficial community build of Node.js ${upstream}, produced by
[node-static-build-service](https://github.com/${repo_name}).

It is **not affiliated with, endorsed by, or sponsored by** the OpenJS
Foundation or the Node.js project.

The node binary is fully statically linked (--fully-static)
and **cannot load native addons**. This canonical archive also contains the
npm and npx bundled with this Node.js release. Those are JavaScript
scripts, not static executables. Put the archive's bin directory first on
PATH so #!/usr/bin/env node runs this node. Corepack follows that Node.js
version's own default. This build does not pass --with-corepack and does
not download yarn or pnpm. The TC39 Temporal JavaScript API is not included.

The tag node-${version} is a Node.js build. It is separate from
node-static-build-service project tags such as 0.1.0, and this release is
not marked Latest.

${rebuild}

Official Node.js release notes: https://github.com/nodejs/node/releases/tag/${upstream}
Bundled npm sources: https://github.com/nodejs/node/tree/${upstream}/deps/npm

The archive includes the Node.js LICENSE, npm's LICENSE.npm, and a NOTICE.
A .manifest.json asset records distribution=full and the archive SHA-256.
Existing assets are never overwritten.
NOTES
  if [[ "$self_hosted" == 1 ]]; then
    cat >> "$dest" <<NOTES

## Self-hosted build

- Alpine: $(cat /etc/alpine-release 2>/dev/null || echo unknown)
- OpenSSL: ${BUILD_OPENSSL:-unknown}

Use the filename for your architecture (linux-x64 or linux-arm64).
Check the .sha256 before extraction. If the builder provides a detached
.asc, verify it against the archive using the builder's trusted public key.
NOTES
    return
  fi
  cat >> "$dest" <<NOTES

Before extracting, [verify the signature and GitHub attestation](https://github.com/${repo_name}/blob/main/README.md#verifying-a-download)
or follow the [中文验签说明](https://github.com/${repo_name}/blob/main/README.zh-CN.md#校验下载).
Verify the .asc, .pub.asc and .asc.sigstore.json files and the archive attestation.
The signed archive includes dependencies.json, build-info.json and sbom.spdx.json.

OpenSSL is the copy bundled with this Node.js release. Select linux-x64
or linux-arm64 for your machine. The source version was pinned from
https://nodejs.org/dist/index.json.
NOTES
}

create_release() {
  local version="$1"
  local notes="$notes_file" suffix=""
  if [[ "$version" == *-r* ]]; then suffix=" ${version##*-}"; fi
  if [[ -z "$notes" ]]; then
    notes="${tmp}/release-notes.md"
    write_notes "$notes" "$version" "$repo"
  fi
  local -a options=()
  if [[ -n "$staging_commit" ]]; then
    options+=(--draft --target "$staging_commit")
    printf '\n<!-- node-static-build-service %s %s -->\n' "$tag" "$staging_commit" >> "$notes"
  fi
  if ! gh_cmd release create "$tag" "${options[@]}" \
    --repo "$repo" \
    --title "Node.js ${version%-r*} static${suffix} (unofficial build)" \
    --notes-file "$notes" \
    --latest=false >&2; then
    load_release "$tag"
    if [[ "$rel_status" == "200" ]]; then
      echo "release ${tag} already exists" >&2
      return 0
    fi
    die "failed to create ${tag}"
  fi
  if [[ -n "$staging_commit" ]]; then
    # GitHub can acknowledge creation before the draft appears in the list.
    # Retry only a clean miss. A failed or ambiguous lookup must still abort.
    local delay
    load_release "$tag"
    for delay in 1 2 4 8 15 30; do
      [[ "$rel_status" == 404 ]] || break
      echo "draft for $tag not visible yet; retrying lookup in ${delay}s" >&2
      sleep "$delay"
      load_release "$tag"
    done
    if [[ "$rel_status" != 200 ]] || ! jq -e '.draft == true' "$rel_body" >/dev/null; then
      die "failed to confirm the workflow draft for $tag"
    fi
  fi
  echo "created: ${tag} (not marked Latest)" >&2
}

upload_asset() {
  local file="$1" hash="$2" name="${1##*/}" remote_digest
  if ! asset_present "$name"; then
    require_mutable
    if gh_cmd release upload "$tag" "$file" --repo "$repo" >&2; then
      uploaded=1
      echo "uploaded: ${name} to ${tag}" >&2
      return
    fi
    # An interrupted response or another publisher may have installed it.
    load_release "$tag"
    asset_present "$name" || die "upload failed for ${name} (not a missing-release condition)"
  fi

  case "$name" in
    "$canon_sha"|"$canon_manifest")
      # Formatting can differ even when both sidecars describe the same tar.
      read_asset "$name" "$tmp/verify-sidecar"
      check_metadata "$name" "$tmp/verify-sidecar" "$hash" || conflict "invalid ${name}" ;;
    *)
      remote_digest="$(asset_digest "$name")" || conflict "missing GitHub digest for ${name}"
      [[ "$remote_digest" == "$(file_sha "$file")" ]] || conflict "digest mismatch for ${name}" ;;
  esac
  echo "keep: ${tag} already has ${name}; not overwriting" >&2
}

cmd_plan() {
  local majors=all
  local index_file="" build_only=0 repair_list=""
  local version="" major="" index_path=""
  local targets=x64 item state local_status error_list="" failed=0
  local -a major_list=() selected=() arches=()

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --build-only) build_only=1; shift ;;
      --arch) targets="${2:?}"; shift 2 ;;
      --error-list) error_list="${2:?}"; shift 2 ;;
      --repair-list) repair_list="${2:?}"; shift 2 ;;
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
  majors="$(python3 -B "$script_dir/node_policy.py" majors "$majors")"
  case "$targets" in
    x64|arm64) arches=("$targets") ;;
    all) arches=(x64 arm64) ;;
    *) die "unexpected architecture: $targets" ;;
  esac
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
  if [[ -n "$repair_list" ]]; then : > "$repair_list"; fi
  if [[ -n "$error_list" ]]; then : > "$error_list"; fi

  IFS=',' read -r -a major_list <<< "$majors"
  [[ ${#major_list[@]} -gt 0 ]] || die "--majors is empty"
  for major in "${major_list[@]}"; do
    if ! version="$(select_version "$major" "$index_path")"; then
      die "could not read the Node.js index"
    fi
    if [[ -z "$version" ]]; then
      echo "skip: major ${major} has no stable source release" >&2
      continue
    fi
    python3 -B "$script_dir/node_policy.py" version "$version" "$major"
    version="$(python3 -B "$script_dir/node_policy.py" target "$version")"

    for arch in "${arches[@]}"; do
      item="$version"
      if [[ "$targets" == all ]]; then item+=" $arch"; fi
      state=build
      if [[ "$build_only" != 1 ]]; then
        # Preserve errexit inside the command substitution. Putting it in an
        # if condition would suppress Bash error handling in nested functions.
        set +e
        state="$(set -e; plan_target "$version")"
        local_status=$?
        set -e
        if (( local_status != 0 )); then
          echo "failed: $version $arch was excluded from this plan" >&2
          if [[ -n "$error_list" ]]; then
            printf '%s\n' "$item" >> "$error_list"
          else
            failed=1
          fi
          continue
        fi
      fi
      case "$state" in
        build) selected+=("$item") ;;
        repair)
          if [[ -n "$repair_list" ]]; then
            printf '%s\n' "$item" >> "$repair_list"
          else
            selected+=("$item")
          fi
          ;;
        present) ;;
        *) die "invalid plan result for $version $arch" ;;
      esac
    done
  done

  if [[ ${#selected[@]} -gt 0 ]]; then
    printf '%s\n' "${selected[@]}"
  fi
  return "$failed"
}

cmd_publish() {
  local version="" assets_dir="" self_hosted=0 tar sha manifest asc local_hash="" hash signature_hash
  local signing_output=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --version) version="${2:?}"; shift 2 ;;
      --repo) repo="${2:?}"; shift 2 ;;
      --assets-dir) assets_dir="${2:?}"; shift 2 ;;
      --arch) arch="${2:?}"; shift 2 ;;
      --self-hosted) self_hosted=1; shift ;;
      --signing-output) signing_output="${2:?}"; shift 2 ;;
      --notes-file) notes_file="${2:?}"; shift 2 ;;
      -h | --help) usage; exit 0 ;;
      *) die "unknown argument: $1" ;;
    esac
  done
  if [[ "$self_hosted" == 0 ]]; then
    require_public deny
    python3 -B "$script_dir/node_policy.py" source "$version" >/dev/null
    if [[ -n "$signing_output" && -z "${RELEASE_FIXTURE_DIR:-}" ]]; then
      staging_commit="${NODE_STAGE_COMMIT:-}"
      [[ "$staging_commit" =~ ^[0-9a-f]{40}$ && "${GITHUB_REPOSITORY:-}" == "$repo" && -z "$notes_file" ]] ||
        die "hosted publication requires the workflow commit, repository and generated release notes"
    fi
  elif [[ ! "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    die "unexpected version: ${version}"
  elif [[ -n "$signing_output" ]]; then
    die "--signing-output is reserved for hosted releases"
  fi
  validate_repo
  [[ "$arch" == x64 || "$arch" == arm64 ]] || die "unexpected architecture: ${arch}"
  [[ -d "$assets_dir" ]] || die "assets directory not found: ${assets_dir}"
  [[ -z "$notes_file" || -s "$notes_file" ]] || die "release notes not found: ${notes_file}"

  tag="node-${version}"
  canonical_names "$version"
  tar="${assets_dir}/${canon_tar}"
  sha="${assets_dir}/${canon_sha}"
  manifest="${assets_dir}/${canon_manifest}"
  asc="${tar}.asc"
  if [[ "$self_hosted" == 1 && -n "${SIGN_KEY_ID:-}" ]]; then
    verify_local_signature "$tar" "$asc" "$SIGN_KEY_ID" ||
      die "missing or invalid self-hosted signature for ${canon_tar}"
  elif [[ -e "$asc" || -L "$asc" ]]; then
    die "refusing a supplied signature without --self-hosted and SIGN_KEY_ID"
  fi
  if [[ -s "$tar" ]]; then
    require_full_archive "$tar"
    local_hash="$(file_sha "$tar")"
    [[ ! -s "$sha" ]] || check_metadata "$canon_sha" "$sha" "$local_hash" || die "checksum mismatch for ${canon_tar}"
    [[ ! -s "$manifest" ]] || check_metadata "$canon_manifest" "$manifest" "$local_hash" || die "invalid manifest for ${canon_tar}"
  fi

  arm_cleanup
  token="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
  if [[ "$self_hosted" == 1 && -z "$token" && -z "${RELEASE_FIXTURE_DIR:-}" ]]; then
    token="$(gh_cmd auth token --hostname github.com)" || die "GitHub authentication required"
  fi
  load_release "$tag"
  if [[ "$self_hosted" == 1 ]] && { [[ "$rel_status" == 404 || "${PUBLISH_ARCHES:-current}" != current ]] ||
      jq -e '.draft or ((.body // "") | contains("<!-- node-static-build-service self-hosted-v1 "))' "$rel_body" >/dev/null; }; then
    [[ -n "$local_hash" && -s "$sha" && -s "$manifest" ]] ||
      die "need the verified archive and both sidecars to stage a self-hosted release"
    if [[ -z "$notes_file" ]]; then
      notes_file="$tmp/release-notes.md"
      write_notes "$notes_file" "$version" "$repo"
    fi
    local known_id=""
    if [[ "$rel_status" == 200 ]]; then known_id="$(jq -er '.id | numbers' "$rel_body")"; fi
    python3 -B "$script_dir/node_self_release.py" "$repo" "$tag" "$arch" "$assets_dir" "$notes_file" "$known_id"
    return
  fi
  if [[ "$rel_status" == 404 ]]; then
    [[ -n "$local_hash" ]] || die "local tarball missing for ${tag}; release was not created"
    [[ -s "$sha" && -s "$manifest" ]] || die "refusing to publish without both archive sidecars"
    create_release "$version"
    # create_release refreshes the snapshot if a concurrent builder wins.
    # Validate that snapshot before attaching anything to the new release.
    if asset_present "$canon_tar"; then
      [[ "$(asset_digest "$canon_tar")" == "$local_hash" ]] || conflict "concurrently created archive differs"
    fi
  fi
  inspect_remote "$local_hash"
  if [[ -z "$remote_hash" ]]; then
    [[ -n "$local_hash" ]] || die "local tarball missing for ${tag}; release was not created"
    [[ -s "$sha" && -s "$manifest" ]] || die "refusing to publish without both archive sidecars"
  fi
  hash="${remote_hash:-$local_hash}"
  if [[ "$self_hosted" == 1 && -n "$local_hash" && "$local_hash" != "$hash" ]]; then
    die "${tag}: the existing archive has different bytes; kept the remote original and the local build"
  fi

  if asset_present "${canon_tar}.asc"; then
    if [[ -s "$asc" ]]; then
      signature_hash="$(asset_digest "${canon_tar}.asc")" || conflict "missing signature digest"
      [[ "$(file_sha "$asc")" == "$signature_hash" && "$local_hash" == "$hash" ]] ||
        conflict "existing signature differs from the local signed archive"
    elif [[ -z "$remote_hash" ]]; then
      conflict "existing signature has no verified archive"
    fi
  elif [[ -s "$asc" && "$local_hash" != "$hash" ]]; then
    conflict "local signature belongs to another archive"
  fi

  if [[ -z "$remote_hash" ]]; then
    upload_asset "$tar" "$hash"
  fi
  if [[ "$missing_metadata" == 1 && -n "$remote_hash" ]]; then
    # Rebuilds can have different bytes (timestamps, compiler, etc.). Always
    # derive missing sidecars from the archive already verified on GitHub.
    sha="$tmp/$canon_sha"
    manifest="$tmp/$canon_manifest"
    if ! asset_present "$canon_sha"; then
      printf '%s  %s\n' "$hash" "$canon_tar" > "$sha"
    fi
    if ! asset_present "$canon_manifest"; then
      metadata manifest "$canon_tar" "$hash" > "$manifest"
    fi
  fi
  upload_asset "$sha" "$hash"
  upload_asset "$manifest" "$hash"
  if [[ "$self_hosted" == 1 && -n "${SIGN_KEY_ID:-}" ]]; then upload_asset "$asc" "$hash"; fi
  # Only a successful publication matching this run's smoke-tested artifact
  # can authorize a new signature. A remote digest alone is never approval.
  if [[ -n "$signing_output" ]]; then
    if [[ -n "$local_hash" && "$local_hash" == "$hash" ]]; then
      printf 'sha256=%s\n' "$local_hash" >> "$signing_output"
    elif ! signing_assets_present; then
      die "${tag}: metadata restored, signing needs the original smoke-tested SHA-256. Retry the original signing job or run Sign static Node.js manually."
    else
      echo "${tag}: kept previously signed archive; no new signing request" >&2
    fi
  fi
  if [[ "$uploaded" == 1 ]]; then echo uploaded; else echo present; fi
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
