# Security Policy

## Reporting a vulnerability

Use [Report a vulnerability](https://github.com/zackzergzeng/node-static-build-service/security/advisories/new)
when GitHub private reporting is available. Include the affected version, architecture,
verification status, impact and a minimal reproduction **only in a private report**.
Use the [Node.js security process](https://github.com/nodejs/node/security/policy)
for vulnerabilities in upstream Node.js itself.

If the private form is unavailable, ask the maintainer to enable it or provide a private
channel. A public request should say only “Please enable private security reporting”.
Do not include the affected component, vulnerability details, logs, personal contact
details or proof of concept. Wait for a private channel before sharing details.

发现安全问题请优先使用上面的私密报告入口。若打不开，只请求维护者开启私密报告，
切勿在公开 issue 中透露受影响的组件、细节、日志或个人联系方式。

## Repository administrators

In **Settings → Advanced Security → Private vulnerability reporting**, choose **Enable**.
Check that a non-maintainer can see the report button and that notifications are monitored.
Keep recovery codes offline and protect maintainer access with a passkey or hardware key.

In the same settings, enable **Dependabot alerts** for the dependencies
GitHub can identify. Review the separate Alpine and musl report in the daily
workflow and check Node.js security releases for updates to bundled libraries.

The following optional commands use Python 3 and GitHub CLI on an administrator's
workstation. They target only `zackzergzeng/node-static-build-service`. Preview first.
The apply command enables private reporting, adds missing topics without deleting
existing ones, and updates only the original or empty description. It reads back
the settings. A GitHub App without administration access can return HTTP 403.
Do not put an administrator token in the builder or Actions.

```sh
python3 .github/scripts/repository-settings.py
python3 .github/scripts/repository-settings.py --apply
```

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
- Keep `NOTIFY_WEBHOOK`, publishing tokens and signing keys on the Docker
  host. The scheduled builder rejects them and persists only build settings.
  Protect access to Docker itself. Anyone who can inspect a running
  credentialed container may be able to read its environment.
- For self-hosted publication, trust all writers of the target repository.
  The first host records verified digests in the draft notes. These notes
  are editable until publication and do not authenticate a remote signer.
  Each host verifies its own optional signature, and consumers should verify
  the archive with the expected key for their architecture.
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
- Release planning uses `actions: read` to find retained artifacts of failed
  release attempts on `main`. It can only remove work from the build matrix.
  It never imports artifacts, logs or signing approvals from another run.
  Review the original commit before retrying failed jobs. A manual
  `rebuild_after_review` dispatch still has to pass all publication checks.
- Before compiling a new hosted release, the planner drops the repository
  token and compares the pinned platform with the multi-architecture Alpine
  index, APK revisions, support dates and musl fixes. A change or incomplete
  check defers fresh builds. External data cannot add targets or change pins.
  Review platform changes through a PR and start a new run on the merged commit.
- Run `bash release.sh` on a trusted Linux host with a dedicated data
  directory and image. Only use `--existing` with your own trusted outputs.
  The host snapshots the archive, verifies it offline, and pins its digest
  across stages. The offline signer alone receives a dedicated keyring.
  The uploader receives a public key when signing is enabled. It never
  executes the package. An isolated notifier handles the webhook.
  A failed verification or signing request stops publication.
- A daily read-only job audits published Node packages, including retired
  sources and verification-only majors. It checks GitHub digests, signature proof, embedded key,
  checksum, manifest and archive provenance. Only the three original x64
  digests in `sign-node.py` predate archive provenance. They still require
  authenticated signatures. Review failed runs in Actions. An audit failure
  never approves new bytes for signing.
- The [dependency review](README.md#dependency-review) reads authenticated
  archives without executing them. It checks public advisories with read-only
  permissions. Treat range matches, missing metadata and unindexed Node notices
  as leads for manual review. The job cannot sign, publish or close alerts.
  [Linux decisions](README.md#record-a-linux-assessment) are reviewed on
  `main`, bound to exact evidence and time-limited. Keep their reasons public
  and concise. Release health checks fixed step outcomes and report metadata
  for the same repository, main commit and attempt. The issue writer receives
  only allowlisted health codes. Missing or stale evidence prevents recovery.
  Use the private reporting channel above for undisclosed findings.
- Protect write access to `main` and manual workflow dispatch. Anyone who can
  change the trusted workflow or approve a different archive digest can
  affect which packages receive a signature. Treat an absent signature,
  missing proof or unexpected signer identity as a verification failure.

## Release inventory and lock checks

For this repository, the [inventory](.github/scripts/release-inventory.json)
pins each recorded release ID and the commit its tag resolves to. Node
entries also record the Alpine branch and exact musl package revision.
[Release health](README.md#registering-new-releases) prepares an append-only
patch after checking the lock, main history and Node attestations. The pins
come from the Dockerfile at the authenticated commit. Hosted platform overrides
can only produce test artifacts. Review additions against the original run
before merging. Do not extend `BEFORE_LOCK` or `LEGACY_X64`.
The six releases published before immutability was enabled still require
identity checks. The three archive provenance exceptions remain limited
to the original x64 digests.

The [retirement map](.github/scripts/release-retirements.json) removes an
older source and all its revisions from active Alpine and musl monitoring.
Only a newer, previously registered source in the same major can replace
it. Check the replacement's platform, both archives and all proofs before
reviewing a retirement. Keep historical inventory records and revision
approvals intact. Users must verify and deploy the replacement to receive
the updated static libraries.

For a locally unknown revision of a verifiable major, only the download
verifier can consult the locked release's policy. The tag must resolve to
the full workflow commit. The verifier reads JSON from that commit and
binds each required GitHub attestation to the same commit on `main`.
Planning, signing, publishing and daily audits use the checked-out policy.

The optional inventory PR job receives only a digest from the read-only
verifier. It checks out the trusted default branch commit, re-reads the
release and tag metadata, and reconstructs the proposed JSON. It never
downloads build artifacts or runs release contents. It can create a new
branch and request review. Enabling Actions PR creation is a repository-wide
setting. Keep it disabled if the downloadable patch is sufficient.

Release health and the daily audit also check for Node tags without public
releases. If a release and tag both disappear before registration, a fresh
API listing alone cannot reveal the loss. Investigate missing or replaced
releases against the original build records before attempting recovery.
The planner refuses to rebuild a lost recorded archive under its old name.

After publishing a new Node draft, the finalizer reads that same release
by ID, waiting up to 60 seconds in total for GitHub to report
`immutable: true`. An unconfirmed lock fails the job even though the
release is already public. Check **Settings → General → Releases**,
then inspect the release by ID. Do not publish it again. The periodic
checks allow two minutes for propagation. A missing lock field or an
unavailable tag list leaves recovery unconfirmed. Use a reviewed
`-rN` revision for corrections to locked Node packages.

## Main branch policy

The [ruleset](.github/rulesets/protect-main.json) and
[CODEOWNERS](.github/CODEOWNERS) protect the build and release paths once
the ruleset is activated. A repository administrator with GitHub CLI and
`jq` can run these commands from a trusted checkout.

```sh
bash .github/scripts/protect-main.sh --show
bash .github/scripts/protect-main.sh --apply
bash .github/scripts/protect-main.sh --check
```

The script only creates a missing ruleset for this repository. It leaves
existing rules unchanged and checks the result. Activation requires
**Administration: write**. Do not grant that permission to build workflows.
For an existing **Protect main** ruleset, open **Settings → Rules → Rulesets**.
Edit **Require status checks to pass**. Keep the branch up to date requirement
enabled and select all three checks from **GitHub Actions**.

- `ShellCheck and Hadolint`
- `Docker build smoke test`
- `Native build verification`

Save the changes and run `--check` again. The last check requires successful
x64 and ARM64 builds for build input changes on same-repository PRs. A
documentation change passes without compiling. Fork PRs skip native jobs.
Review external code first and validate build changes on a trusted branch.

The policy blocks force pushes and deletion of `main`. Changes to the listed
paths require owner review. A sole owner cannot approve their own PR.
Administrators can bypass requirements through a PR for that case or an
emergency. Record the reason and review all three results before merging.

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
