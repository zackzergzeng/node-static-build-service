# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Custom builds can export bundled versions with `--list-deps`, read JSON
  pins with `--config` or `NODE_DEPS_FILE`, and verify sources with `--check`.
  Each configuration has a separate local archive with `DEPENDENCIES.json`.
- New runtime packages carry the upstream Node.js README and the changelog
  for the selected major. Previously published archives remain unchanged.
- Build checks verify the documentation, npm and npx launchers and versions,
  and the Corepack launcher when the build enables it.
- Native GitHub runners build and smoke-test Linux x64 and ARM64 packages
  independently. Each version shares one release tag across architectures.
- Hosted builds get archive provenance, detached OpenPGP signatures, public
  keys and GitHub attestations of the signatures. Maintainers can sign a
  verified archive by version, architecture and SHA-256 without rebuilding.
- The download verifier checks workflow identity, OpenPGP signature,
  public key, checksum and full-distribution manifest in one command.

### Fixed

- The builder waits for its log writer on exit so a caller can immediately
  read the complete status or failure message.
- Each Node version publishes and signs independently. A missing checksum
  or manifest can be restored without rebuilding or trusting a new digest
  for signing. The plan warns about incomplete signing assets.
- Self-hosted builders verify the configured signer and archive before
  upload and return an error on signing or publication failure. The optional
  Compose example uses a dedicated writable directory for the GPG agent.
- Cache hits verify existing metadata. Explicit OpenSSL builds use a
  separate `output/openssl-<version>/` directory and check the runtime version.

### Changed

- The builder, publisher and verifier share the manifest rules. Both build
  paths select stable sources and generate release notes using shared code.
- Automatic parallelism accounts for cgroup memory limits. Configure keeps
  `--fully-static` and adds `--enable-static` only when upstream advertises it.

## [0.1.0] - 2026-12-12

This Alpine service checks for new Node.js releases on a schedule and
compiles a fully static `node` for the host architecture.

### Changed

- The default archive is the canonical `node-vX.Y.Z-linux-<arch>.tar.xz`:
  static `bin/node` plus the npm and npx bundled with that release, with
  `LICENSE`, `LICENSE.npm`, and `NOTICE`. A `.manifest.json` records
  `distribution=full` and the archive sha256.
- `WITHOUT_NPM=1` and `WITHOUT_COREPACK=1` are local exclusions. Their output
  is `...-local` and is not published as the canonical asset.
- `--without-corepack` is passed only when `WITHOUT_COREPACK=1` and the
  Node version still accepts it. Node.js 26 rejects that setting. The
  default passes neither Corepack flag. Yarn and pnpm are not downloaded.
  The image does not install Rust, so the TC39 Temporal JavaScript API
  stays disabled.
- A publish retry checks the GitHub archive digest and existing release metadata.
  It fills in missing metadata for a verified full archive and rejects conflicts.

### Added

- Long-running `alpine:3.22` image with tini and busybox crond
- GPG verification of `SHASUMS256.txt.asc` via [nodejs/release-keys](https://github.com/nodejs/release-keys)
- Optional OpenSSL replacement, bundled npm (default), webhook notifications
- Each `.tar.xz` includes the Node.js `LICENSE` and a `NOTICE` stating that
  the build is unofficial and that a fully static `node` cannot load native
  addons. The default archive also includes `LICENSE.npm`
- Optional publish to GitHub Releases (`PUBLISH_GITHUB_REPO`, `GH_TOKEN`)
  under artifact tags like `node-v24.22.3` (created with `--latest=false` so
  they do not replace the project's own "Latest" release), plus optional GPG
  detached signatures (`SIGN_KEY_ID`)
- PR CI runs ShellCheck, Hadolint, offline release tests, and a Docker image smoke test.
- Linux x64 builds check for new Node.js 22, 24, and 26 releases daily at
  04:15 UTC and when a change to the build workflow lands on `main`.
  Same-repository PRs that change the build run a read-only `v26.13.1`
  regression build. Manual runs can verify a branch or an exact version
  as an artifact. Only default-branch runs without a version pin can publish.
- Hosted builds extract the archive and check its Node.js, npm, npx, and static ELF before upload.

### Notes

- Test coverage is limited. See the Testing section in the README.
- The service defaults to the official Alpine apk CDN and `TZ=UTC`.
