# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security reports.

Report vulnerabilities privately through GitHub's private vulnerability
reporting:
<https://github.com/zackzergzeng/node-static-build-service/security/advisories/new>

## What this project does and does not do

The source tree contains build scripts and a Dockerfile. GitHub Releases
also hosts unofficial Linux x64 and ARM64 builds. See the
[download verification instructions](README.md#verifying-a-download).

## Recommendations

- Review dependency configs before use. Building and testing runs code
  from the selected sources. Use a clean builder without upload tokens or
  signing keys. Prefer signed Node release sources or independently verified
  archive hashes. Checksums served alongside downloads identify the bytes
  but do not authenticate the publisher. Review `DEPENDENCIES.json` and
  license notices before sharing a custom build.
- Leave `SKIP_GPG_VERIFY` at `0`. Skipping signature checks means a
  compromised `nodejs.org` (or a machine-in-the-middle) can feed the builder
  a trojaned tarball.
- Treat `NOTIFY_WEBHOOK` as a secret. Do not commit a real URL. The cron job
  environment is written to `/run/node-static-build-service.env` with mode
  `0600` inside the container; still avoid sharing the data volume or image
  layers that might contain the hook.
- Keep the cached keyring (`KEYRING_MAX_AGE_DAYS`, default 7) fresh enough
  that rotated Node.js release keys are picked up.
- Do not run the container with `--privileged` or a mounted `docker.sock`.
  This service is designed to compile inside the image, without
  docker-in-docker.
- If you publish a pre-built *service image*, you are redistributing Alpine
  packages (including GPL-licensed tools such as GCC and Bash) and must meet
  those licenses' source-availability terms. Publishing only this source tree
  avoids that obligation for the project itself.
- If you distribute the static `node` binary this tool produces, you must
  comply with the Node.js license and the licenses of its bundled
  dependencies. A `canonical` archive also includes the bundled npm tree and
  `LICENSE.npm`. npm and npx are JavaScript scripts; they are not static
  ELF programs, and this `node` still cannot load native addons. See the
  License section in the README.
- The publishing and signing jobs use separate per-job `GITHUB_TOKEN` values
  with `contents: write`. Only signing and archive provenance receive
  `id-token: write` and `attestations: write`. The provenance job has read-only
  access to contents and checks the artifact against the published digest.
  The compile container receives none of these credentials.
  Do not add a personal access token or a signing secret to the hosted build.
- The signing workflow checks the expected archive hash from the tested
  artifact or an explicit maintainer approval. It never extracts or runs a
  downloaded release. It generates a fresh signing key in a temporary GnuPG
  home and removes that home before requesting the GitHub attestation.
  Its attestation authenticates one named OpenPGP signature, including
  its embedded key. A separate build attestation binds the archive to the
  publishing workflow. Manual signing cannot issue archive provenance.
- Each version and architecture has isolated publish and sign jobs. A metadata repair can
  recover checksums from verified remote bytes, but only a matching tested
  artifact can automatically request signing. For manual recovery use the
  original build summary or other independently verified build records.
- On self-hosted builders configure a dedicated signing key by fingerprint.
  The builder checks cached signatures against the key and the archive.
  A failed signing request stops publication and leaves local files intact.
- Protect write access to `main` and manual workflow dispatch. Anyone who can
  change the trusted workflow or approve a different archive digest can
  affect which packages receive a signature. Treat an absent signature,
  missing proof or unexpected signer identity as a verification failure.

## First release fingerprints

The [first build](https://github.com/zackzergzeng/node-static-build-service/actions/runs/48929055392)
was signed after publication. The archived workflow outputs and the nine
original release assets were compared byte for byte before signing.
These fingerprints identify only the listed Linux x64 builds. Each link
opens the corresponding GitHub attestation.

| Node.js | OpenPGP fingerprint |
| --- | --- |
| [v22.24.0](https://github.com/zackzergzeng/node-static-build-service/attestations/80198559) | `11B5A782DFD11D22C0E0864271E98533D6B54AB7` |
| [v24.24.0](https://github.com/zackzergzeng/node-static-build-service/attestations/80198702) | `B37F147CE417E611652EFB831B5F9052D0E4DD6D` |
| [v26.15.0](https://github.com/zackzergzeng/node-static-build-service/attestations/80198719) | `A776052DFBF8E4C9BFD2B5002753713A385256E6` |

The [native ARM64 build](https://github.com/zackzergzeng/node-static-build-service/actions/runs/49226925805)
added packages to the same three releases. These packages have independent
keys and attestations for both the archive and its signature.

| Node.js | ARM64 build proof | Signature proof | OpenPGP fingerprint |
| --- | --- | --- | --- |
| v22.24.0 | [Archive](https://github.com/zackzergzeng/node-static-build-service/attestations/80868572) | [Signature](https://github.com/zackzergzeng/node-static-build-service/attestations/80868590) | `1A72D4112F3E06ADA757A2D270E74C109DE7B626` |
| v24.24.0 | [Archive](https://github.com/zackzergzeng/node-static-build-service/attestations/80868652) | [Signature](https://github.com/zackzergzeng/node-static-build-service/attestations/80868606) | `ED4BFFD97DBFF42DF5D031B606E236AEC9CB7004` |
| v26.15.0 | [Archive](https://github.com/zackzergzeng/node-static-build-service/attestations/80868614) | [Signature](https://github.com/zackzergzeng/node-static-build-service/attestations/80868658) | `77D92B8D0E359232835F0C3539AC3206B827F596` |
