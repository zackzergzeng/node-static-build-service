# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - Unreleased

Initial public draft: a self-contained Alpine service that checks for new
Node.js releases and compiles a fully static `node` on a schedule.

### Changed

- The default archive is the canonical `node-vX.Y.Z-linux-<arch>.tar.xz`:
  static `bin/node` plus the npm and npx bundled with that release, with
  `LICENSE`, `LICENSE.npm`, and `NOTICE`. A `.manifest.json` records
  `distribution=full` and the archive sha256.
- `WITHOUT_NPM=1` (same as `WITH_NPM=0`) and `WITHOUT_COREPACK=1` are local exclusions. Their output
  is `...-local` and is not published as the canonical asset.
- `--without-corepack` is passed only when `WITHOUT_COREPACK=1` and the
  Node version still accepts it. Node.js 26 rejects that setting. The
  default passes neither Corepack flag. Yarn and pnpm are not downloaded.
  The image does not install Rust, so the TC39 Temporal JavaScript API
  stays disabled.
- An existing canonical tar without that manifest is not treated as a full
  package and is not overwritten.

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
- CI: ShellCheck, Hadolint, and a `docker build` smoke test (no full Node compile)
- Dormant manual workflow `.github/workflows/build-node.yml`
  (`workflow_dispatch` only) for public linux-x64 builds of Node.js 22, 24,
  and 26. Private runs skip. It has not been executed.

### Notes

- Test coverage is limited. See the Testing section in the README.
- Defaults in this public draft use the official Alpine apk CDN and `TZ=UTC`.
