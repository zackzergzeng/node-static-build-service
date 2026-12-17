# Supplemental notices for the first six Linux archives

These notices accompany the original x64 and ARM64 packages listed below.
Keep the applicable texts alongside the upstream `LICENSE`, `LICENSE.npm`, `NOTICE`
and the license files already present in the archive. The original signed
archives have not been replaced. [Verify your download](README.md#verifying-a-download)
before use. These hashes identify the scope of the supplement.

以下材料适用于下列首发包。请将对应的许可和署名文件与原包内的许可资料一起保留。
原始签名包未改动。使用前请[验签](README.zh-CN.md#校验下载)。

## Matching the archived builds

| Package and original build log | SHA-256 of the published tar.xz |
| --- | --- |
| [v22.24.0-linux-arm64](https://github.com/zackzergzeng/node-static-build-service/actions/runs/49226925805/job/151441513513) | `e66b333cae5cfa539e1a46a0e73139cd0e2b7b529bad32fa6237fa7ace3ca080` |
| [v22.24.0-linux-x64](https://github.com/zackzergzeng/node-static-build-service/actions/runs/48929055392/job/150486618125) | `32ffd17511a130a65725e91887978ea20cb569c9fffc0a03f469e2896b445272` |
| [v24.24.0-linux-arm64](https://github.com/zackzergzeng/node-static-build-service/actions/runs/49226925805/job/151441513497) | `80063a1923b02af052b6bbaecfcdfd079134441bbe613844bbf1bb97465ab21d` |
| [v24.24.0-linux-x64](https://github.com/zackzergzeng/node-static-build-service/actions/runs/48929055392/job/150486618175) | `94a1f0685bca4fdba7936dd3f35ecc60185e79ea4409e0fa0a59876a6255c019` |
| [v26.15.0-linux-arm64](https://github.com/zackzergzeng/node-static-build-service/actions/runs/49226925805/job/151441513605) | `8b4b76af72b66b2f021e1efdab8b45c915c98ccc03bc4c8a8ffd0da0c86087b0` |
| [v26.15.0-linux-x64](https://github.com/zackzergzeng/node-static-build-service/actions/runs/48929055392/job/150486618062) | `c5eaca9bd8a7b9b77128fdd9f7dd725ec92c4fbd10cecb8d4442299a8c81171e` |

The six logs pair these archive digests with the same multi-architecture base
`alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f`.
The build logs record `musl-dev 1.2.5-r13`, `gcc 14.2.0-r6`,
`libgcc 14.2.0-r6` and `libstdc++ 14.2.0-r6`. They identify the installed
development packages. They do not establish which object files the linker
retained. The musl notices include material from the upstream source tree
so the supplement can be used on both architectures.

- [musl 1.2.5 copyright and terms](.github/scripts/licenses/musl-1.2.5-COPYRIGHT.txt)
  and [additional source notices](.github/scripts/licenses/musl-1.2.5-NOTICES.txt)
- [GCC Runtime Library Exception 3.1](.github/scripts/licenses/GCC-COPYING.RUNTIME.txt)
  and [GNU GPL version 3](.github/scripts/licenses/GCC-COPYING3.txt).
  See the [source and review notes](.github/scripts/licenses/README.md).

## Bundled software

| Node.js source and license | Bundled npm CLI source | Corepack source |
| --- | --- | --- |
| [v22.24.0](https://github.com/nodejs/node/blob/v22.24.0/LICENSE) | [10.9.9](https://github.com/nodejs/node/tree/v22.24.0/deps/npm) | [0.37.0](https://github.com/nodejs/node/tree/v22.24.0/deps/corepack) |
| [v24.24.0](https://github.com/nodejs/node/blob/v24.24.0/LICENSE) | [11.21.3](https://github.com/nodejs/node/tree/v24.24.0/deps/npm) | [0.37.0](https://github.com/nodejs/node/tree/v24.24.0/deps/corepack) |
| [v26.15.0](https://github.com/nodejs/node/blob/v26.15.0/LICENSE) | [11.21.3](https://github.com/nodejs/node/tree/v26.15.0/deps/npm) | Absent |

The installed files for the following five package versions matched their
respective npm registry tarball entries byte for byte after verifying registry
SHA-512 integrity. The links include source and attribution information.

| Applies to | Package | Declared license |
| --- | --- | --- |
| All six | [spdx-exceptions 2.5.0](.github/scripts/licenses/npm-spdx-exceptions-2.5.0.txt) | CC BY 3.0 |
| All six | [spdx-license-ids 3.0.23](.github/scripts/licenses/npm-spdx-license-ids-3.0.23.txt) | CC0 1.0 |
| Both v22 archives | [eastasianwidth 0.2.0](.github/scripts/licenses/npm-eastasianwidth-0.2.0.txt) | MIT |
| Both v22 archives | [err-code 2.0.3](.github/scripts/licenses/npm-err-code-2.0.3.txt) | MIT |
| Both v22 archives | [imurmurhash 0.1.4](.github/scripts/licenses/npm-imurmurhash-0.1.4.txt) | MIT |

For other versions or custom builds, check the installed packages and their
upstream terms separately. This supplement covers the named components.
Redistributing a complete builder image also requires reviewing the software
installed in its Alpine layers.
