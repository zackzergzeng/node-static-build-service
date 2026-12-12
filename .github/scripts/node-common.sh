#!/usr/bin/env bash
# Shared by the local builder and the release CLI. No commands run on import.

# The index is ordered newest first. Match only stable versions with source.
select_version() {
  jq -r --arg major "$1" '
    if type != "array" then error("index is not a JSON array") else
      first(.[] | select((.version | test("^v" + $major + "\\.[0-9]+\\.[0-9]+$"))
                         and ((.files // []) | index("src") != null)) | .version) // empty
    end' "${2:--}"
}

file_sha() {
  sha256sum < "$1" | awk '{print $1}'
}

metadata() {
  python3 -B "${script_dir:?}/node_metadata.py" "$@"
}

require_full_archive() {
  metadata layout "${2:-${1##*/}}" "$1" ||
    die "full archive is not a readable tar.xz with the required package layout: $1"
}

# Resolve one primary key, then check the signature over these exact bytes.
# GnuPG's VALIDSIG gives the signing fingerprint and the primary fingerprint.
verify_local_signature() {
  local archive="$1" signature="$2" key="$3" primary status exact=""
  [[ -n "$key" && -s "$signature" && ! -L "$signature" ]] || return 1
  primary="$(gpg --batch --with-colons --fingerprint --list-keys -- "${key%!}" |
    awk -F: '$1 == "pub" { want=1 } want && $1 == "fpr" { print $10; want=0 }')" || return 1
  [[ "$primary" =~ ^[0-9A-F]{40,64}$ ]] || return 1
  if [[ "$key" == *! ]]; then
    # GnuPG's trailing ! pins the exact signing key.
    exact="${key%!}"
    exact="${exact^^}"
    exact="${exact#0X}"
    [[ "$exact" =~ ^[0-9A-F]{8,64}$ ]] || return 1
  fi
  status="$(gpg --batch --no-auto-key-retrieve --no-auto-key-import --status-fd 1 \
    --verify -- "$signature" "$archive")" || return 1
  awk -v primary="$primary" -v exact="$exact" '
    $1 == "[GNUPG:]" && $2 == "VALIDSIG" {
      count++
      match_key=($3 == primary || $12 == primary) && (!length(exact) || $3 ~ (exact "$"))
    }
    $2 ~ /^(BADSIG|ERRSIG|EXPSIG|EXPKEYSIG|REVKEYSIG)$/ { bad=1 }
    END { exit !(count == 1 && match_key && !bad) }
  ' <<< "$status"
}
