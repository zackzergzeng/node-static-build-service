# node-static-build-service

[English](README.md) · [校验下载](#校验下载) · [自己构建](#上手) · [安全报告](SECURITY.md)

为 **Linux x64 和 ARM64** 提供非官方 Node.js® 运行时。完全静态链接的
`bin/node` 适合纯 JavaScript 工具和批处理，无需系统动态加载器。
**无法加载 `.node` 原生扩展。** 部署前还需确认 CPU、内核和应用依赖。
随包的 npm 和 npx 是脚本，依赖 `/usr/bin/env` 和正确的 `PATH`。
本构建不包含 TC39 Temporal API。

| 下载运行时 | 用 `uname -m` 选架构 | 解包前 |
| --- | --- | --- |
| [v24.24.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v24.24.0) · [v26.15.1](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1) · [v22.24.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v22.24.0) | `x86_64` 选 `linux-x64`，`aarch64` 选 `linux-arm64` | 下载同一版本和架构的六个文件，在可信的构建服务源码目录运行 [`verify-all`](#校验下载)。缺文件、缺证明或校验失败时请停止。 |

> [!IMPORTANT]
> 本项目的 `v26.15.0` 两种架构均已停止平台维护，原文件仍接受完整性检查。
> 请先[验签](#校验下载)，再迁移到 [v26.15.1](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1)。

> [!WARNING]
> `v22.24.0`、`v24.24.0` 和 `v26.15.1` 的原始 x64 和 ARM64 包都缺少 musl
> 对 [OVE-20261229-0001](https://www.openwall.com/lists/musl/2026/12/30/1) 的修复。
> 升级宿主机或构建镜像不会替换已静态链接的代码。请[关注替代包进展](https://github.com/zackzergzeng/node-static-build-service/issues/42)，
> 或使用已修复的 musl [自行构建](#更新-alpine-和-musl)。

上表是版本示例。请先看[全部发布记录](https://github.com/zackzergzeng/node-static-build-service/releases)中有没有更新或安全修订。
GitHub 的 [Latest](https://github.com/zackzergzeng/node-static-build-service/releases/latest) 指向构建服务自身。带 `-rN` 的修订包请使用
[构建服务 0.3.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/0.3.0)
或更高版本中的[验签工具](#校验下载)。
v26.15.1 的两个架构均提供压缩包和 OpenPGP 签名的 GitHub 证明。
[三个首发 x64 压缩包](#校验下载)以固定摘要代替归档构建证明，仍须通过签名和签名身份验证。

自行构建只需一个常驻的 Alpine 容器，默认定时检查 [nodejs.org](https://nodejs.org/)
上的 Node 24，按宿主机架构从源码编译。无需挂载 Docker socket 或启动嵌套 Docker。

## 上手

请使用仍受支持的 Linux Docker Engine，启用 BuildKit 并安装 Buildx 插件。
旧主机请先查看 [Docker 环境要求](#docker-环境要求)。在本目录执行以下命令。

```sh
docker build -t node-static-build-service .
mkdir -p data
docker run -d --name node-static-build --restart=always \
  -e NODE_MAJOR=24 -e TZ=UTC -e RUN_ON_START=1 \
  -v "$PWD/data:/data" \
  node-static-build-service
```

已安装 Docker Compose 插件时，也可以运行 `docker compose up -d --build`。

生产环境可以把数据目录固定到宿主机路径，例如
`-v /opt/node-static-build:/data`。若 `getenforce` 显示 `Enforcing`，挂载写成
`/opt/node-static-build:/data:Z`。

构建镜像时默认使用 Alpine 官方 apk 源。在中国大陆可换成清华镜像：

```sh
docker build --build-arg APK_MIRROR=mirrors.tuna.tsinghua.edu.cn -t node-static-build-service .
```

默认每天 04:15（`TZ` 时区，默认为 `UTC`）检查一次。完整环境变量表见
[README.md](README.md)。容器定时任务只负责构建。需要签名、上传或发送通知时，
请在 Linux 宿主机运行 [release.sh](release.sh)，参见[分发产物](#分发产物)。

### 更新 Alpine 和 musl

本项目在 GitHub 托管的构建使用 [Dockerfile](Dockerfile) 中两个 `ARG` 的默认值。通过
PR 修改 `ALPINE_VERSION`（版本加多架构镜像索引摘要）和 `MUSL_VERSION`
（完整 APK 版本，含 `-rN`）。后者同时约束 `musl` 和提供静态库的 `musl-dev`。
Alpine 会在包修订号中回移安全补丁。请对照 [Alpine 安全数据库](https://secdb.alpinelinux.org/)
确认修复版本，并确认同一分支的 x86_64、aarch64 主仓库均有对应包。
旧修订下架时构建会报错。更换 musl 上游版本时要核对并添加[对应版权文本](.github/scripts/licenses)。

构建镜像会主动更新基础镜像预装的 `busybox`、`busybox-binsh` 和 `ssl_client`。
Alpine 3.25 要求三者版本一致，且至少为 `1.38.0-r13`。更新下限前请核实两种架构的
仓库和 SecDB。自建服务需禁用构建缓存重新构建并替换容器。这个检查只针对新镜像，
历史构建记录保持原样。单独更新构建工具不会改动已发布的 Node 包。

自建时把 [`.env.example`](.env.example) 所需行复制到本地 `.env` 并取消注释。
这些参数在镜像构建阶段读取，Node 依赖 JSON 在容器启动后才生效。

```sh
docker compose --env-file .env config
docker compose --env-file .env build --pull --no-cache
docker compose --env-file .env up -d --force-recreate
docker exec node-static-build cat /etc/node-static-platform.json
```

用 Python 3 和 Docker Buildx 可以只读检查当前分支，或查询其他分支的候选配置。

```sh
python3 -B .github/scripts/check-platform-updates.py --check
python3 -B .github/scripts/check-platform-updates.py --latest
python3 -B .github/scripts/check-platform-updates.py --alpine 3.25
```

报告核对多架构镜像索引、两套 APK 索引，以及 [Alpine SecDB](https://secdb.alpinelinux.org/)
对应分支的 musl 修复记录。它还核对 `main` 和 `community` 的[支持期限](https://alpinelinux.org/releases/)。
构建工具 `tini`、`github-cli` 等来自 `community`，支持期可能更短。`--check` 返回 1 表示检查未完成，
2 表示候选配置有变化，3 表示至少一个仓库已过支持期。`--latest` 只查询当前稳定分支。
检查不会改动版本。镜像构建时由 apk 验签。
其他依赖需要单独检查，升级默认版本前应试编译并验收。

**正式发布前**，在工作流摘要的 **Plan pinned versions** 查看各条待构建 Node 维护线
上次登记的发布版本、Dockerfile 固定值和对应 Alpine 分支的候选值。摘要还列出最新稳定分支和
两个架构软件源中的构建工具版本。实际安装版本以构建记录为准。

- 固定值匹配且软件源仍受支持时自动构建。镜像摘要或 musl 修订变化、支持期结束、
  平台检查不完整时，先暂停新包的编译。审计作业会把暂停的目标报告为失败，其他版本仍可修复附件。
- 等 Node 官方发新版时一并评估平台更新。先用精确的 `node_version` 和候选配置做双架构试编译，
  再通过 PR 合并确认过的 Dockerfile 和许可变更。随后在 `main` 上**新建一次运行**，
  留空 `node_version`，或等下次定时任务。重跑旧提交仍会使用旧配置。数据源临时失败时可在恢复后重试。
- 没有待构建的新包时，定时检查只提示，不阻止附件修复。PR、非默认分支和精确版本试编译均不发布。
  手动选择 `rebuild_after_review` 也要通过平台检查。

直接用 Docker 时将 `--build-arg ALPINE_VERSION=...` 和 `--build-arg MUSL_VERSION=...`
传给 `docker build`。用 `docker buildx imagetools inspect alpine:3.25` 查询索引摘要。
在 GitHub 的 **Build static Node.js → Run workflow** 填写精确的 `node_version`，
即可试用 `alpine_version` 或 `musl_version`。覆盖参数的任务只上传测试产物。

升级宿主机库或重建镜像后还要重新编译和部署 Node。相同 Node 版本请给 Compose
指定新的 `BUILD_DATA_DIR`，或给 Docker 换新的 `/data` 卷。构建环境变化或旧包缺少
记录时，脚本会停止复用旧缓存，保留原来的签名文件。

## 常用操作

```sh
# 只检查：报告最新版本并验证 SHASUMS256.txt.asc 的签名，不编译
docker exec node-static-build check-and-build.sh --check

# 立即检查，需要时编译（与定时任务相同；已有任务在跑时会直接退出）
docker exec node-static-build check-and-build.sh

# 不常驻，临时跑一次
docker run --rm -v "$PWD/data:/data" node-static-build-service check-and-build.sh --check

# 看日志
docker logs -f node-static-build
tail -F data/logs/check-and-build.log
tail -f data/logs/build-node-*-linux-*.log
```

脚本默认按 CPU 核数和每个编译任务约 2 GiB 内存估算并行度，同时考虑宿主机内存与
cgroup v1 或 v2 上限。内存紧张时可以通过 `JOBS=1` 手动覆盖。所有版本都传
`--fully-static`，只有上游仍在帮助中列出 `--enable-static` 时才附加该参数。

部分旧版本按文件系统返回的顺序链接 ICU。构建脚本会参照
[Node.js #67206](https://github.com/nodejs/node/pull/67206) 对生成的 ICU 对象列表分组排序。
这一步保留原始源码，已有序的列表保持原样。其他构建输入仍可能影响二进制摘要。

固定编某个版本：

```sh
docker run --rm -e NODE_VERSION=v24.22.3 -v "$PWD/data:/data" \
  node-static-build-service check-and-build.sh
```

更新脚本后重新 `docker build`，再 `docker rm -f node-static-build` 后重新
`docker run`。卸载：

```sh
docker rm -f node-static-build && docker rmi node-static-build-service
# 需要时再删除数据目录
```

## 自托管磁盘和日志管理

更新镜像后，可先用只读挂载预览下次轮转和清理的日志。自定义参数时，预览和服务使用同一组环境变量。

```sh
docker run --rm --network none -v "$PWD/data:/data:ro" \
  node-static-build-service check-and-build.sh --preview-logs
```

| 变量 | 默认值 | 作用 |
| --- | ---: | --- |
| `MIN_WORK_MIB` | 5120 | 下载、解压和编译所需的工作空间，单位 MiB |
| `MIN_OUTPUT_MIB` | 512 | 安装目录及打包临时文件所需的空间，单位 MiB |
| `CHECK_LOG_MAX_MIB` | 10 | 检查日志达到该大小后，下次运行时轮转，单位 MiB |
| `CHECK_LOG_BACKUPS` | 5 | 保留带时间戳的检查日志备份数量，最少 1 份 |
| `BUILD_LOG_RETENTION_DAYS` | 30 | 按最后修改时间清理超过指定天数的编译日志 |

构建前会估算可用空间。同一文件系统上的工作目录和输出目录合并计算。
定制构建额外计入 512 MiB 的依赖处理空间，每多一个不同的 Node 源码包再加 256 MiB。
只处理源码时，基础工作空间按最多 1536 MiB 估算。仅重新打包时只检查输出空间。
完整缓存命中和普通 `--check` 跳过这两项检查。空间阈值设为 `0` 可关闭对应检查。

常规检查和构建会自动维护项目日志，跳过锁定的文件、链接和并发写入。
`CHECK_LOG_MAX_MIB=0` 关闭轮转和备份清理，`BUILD_LOG_RETENTION_DAYS=0` 保留全部编译日志。
日志维护不会清理输出、源码或配置文件。Docker 自身的容器日志保留策略需要单独设置。

## 用 JSON 定制依赖版本

先按上面的步骤构建镜像。[示例配置](dependencies.example.json) 以 Node.js
v22.24.0 为基础，从 v24.24.0 的签名源码包取出 libuv 1.52.1、Acorn 8.19.0 和
npm/npx 11.21.3，并固定 OpenSSL 3.5.10。其余依赖沿用基础版本。

```sh
mkdir -p data
cp dependencies.example.json data/custom.json
# 编辑 data/custom.json 后先预检。会下载、校验并解压源码，不编译
docker run --rm -v "$PWD/data:/data" -e KEEP_SOURCE=1 node-static-build-service \
  check-and-build.sh --config /data/custom.json --check
# 编译并打包
docker run --rm -v "$PWD/data:/data" node-static-build-service \
  check-and-build.sh --config /data/custom.json
```

想看某个 Node 版本有哪些依赖，可以直接从校验过的源码导出完整配置。
日志写到标准错误，保存的 JSON 可以直接传给 `--config`。
预检时加 `KEEP_SOURCE=1`，下一次构建就能复用通过校验的 Node 源码包。

```sh
docker run --rm -v "$PWD/data:/data" -e KEEP_SOURCE=1 -e NODE_VERSION=v24.24.0 \
  node-static-build-service check-and-build.sh --list-deps > data/defaults.json
```

```json
{
  "node": "v22.24.0",
  "dependencies": {
    "npm": "11.21.3",
    "uv": { "version": "1.52.1", "from_node": "v24.24.0" }
  }
}
```

- `node` 可省略，届时使用 `NODE_VERSION` 或跟随 `NODE_MAJOR`。如同时指定
  `node` 和 `NODE_VERSION`，两者必须一致。定时构建可设置
  `NODE_DEPS_FILE=/data/custom.json`。命令行 `--config` 优先。
- `dependencies` 至少写一项，用字符串指定精确版本。与基础版本相同就复用
  自带源码。指定 `from_node` 时会校验对应 Node 发布包的签名、摘要和实际依赖版本，
  同时保留 Node 维护的补丁与生成文件。所有导出的依赖都支持这种来源。
- 直接下载上游源码时，可用 `{"version":"1.52.1","sha256":"…"}` 固定原始压缩包的
  64 位小写十六进制 SHA-256。该写法会强制使用上游源码，与 `from_node` 互斥。
  缺少必要的摘要、版本不符、重复配置或当前 Node 没有该依赖时会中止。

| 直接下载时的校验方式 | 依赖名 |
| --- | --- |
| npm registry 的 SHA-512 | `npm`、`corepack`、`acorn`、`acorn-walk`、`amaro`、`cjs_module_lexer`、`postject` |
| 官方发布的摘要 | `openssl`、`sqlite`（历史 SQLite 版本需要 `sha256`） |
| GitHub Release 资产摘要，缺少时需指定 `sha256` | `ada`、`ares`、`icu`、`libffi`、`merve`、`nghttp2`、`nghttp3`、`ngtcp2`、`perfetto`、`simdjson`、`simdutf`、`zstd` |
| 必须指定 `sha256`，缺少时会提示下载地址 | `uv`、`brotli`、`histogram`、`lief`（Node 24 上的 LIEF 1 请用 `from_node`）、`llhttp`、`nbytes`、`uvwasi` |
| 更换版本时使用 `from_node` | `v8`、`undici`、`zlib`、`ncrypto`、`minimatch`、`inspector_protocol`、`crates`、`googletest` |

以 `--list-deps` 实际输出为准。`uv` 即 libuv，`ares` 即 c-ares。
`npx` 跟随 `npm`，`tz`、`cldr` 和 `unicode` 随 ICU 提供。`crates` 表示整组 Rust 源码。
`inspector_protocol` 使用提交号，`googletest` 使用导出的源码树摘要。
标准构建只用 Node 自带的 OpenSSL。需要定制时，请在 JSON 中设置 `dependencies.openssl`。
旧的 `OPENSSL_VERSION` 入口已移除，若仍传入非空值，构建会停止并提示迁移。
启用 `WITHOUT_NPM` 或 `WITHOUT_COREPACK` 时，去掉对应的依赖项。

定制包位于 `data/output/node-vX.Y.Z-linux-<架构>-custom-<配置摘要>.tar.xz`，
附带 `.sha256`，只保存在本机。
包内 `DEPENDENCIES.json` 记录配置、源码版本、替换来源、摘要和实际运行版本。
在解压目录下执行 `jq '{node, dependencies: .configuration.dependencies}' DEPENDENCIES.json > rebuild.json`
可以导出相同的依赖选择。若之前排除了 npm 或 Corepack，重建时沿用对应环境变量。
`source_only` 列出只能核对源码的组件，指定版本不会开启已禁用的功能。
脚本会附上能收集到的替换依赖许可文本，重新分发前请复核许可证。
预检只校验源码。跨版本替换尤其是 V8 可能不兼容，仍需通过编译和运行验证。

## 产物

宿主机数据目录（例如 `./data` 或 `/opt/node-static-build`）下：

```
output/node-v24.22.3-linux-x64/bin/node
output/node-v24.22.3-linux-x64/bin/npm      # 指向随包的 npm
output/node-v24.22.3-linux-x64/bin/npx
output/node-v24.22.3-linux-x64/bin/corepack  # 仅当上游默认安装时
output/node-v24.22.3-linux-x64/lib/node_modules/npm/
output/node-v24.22.3-linux-x64/lib/node_modules/corepack/
output/node-v24.22.3-linux-x64/README.md
output/node-v24.22.3-linux-x64/CHANGELOG.md
output/node-v24.22.3-linux-x64/LICENSE
output/node-v24.22.3-linux-x64/LICENSE.npm
output/node-v24.22.3-linux-x64/NOTICE
output/node-v24.22.3-linux-x64/dependencies.json
output/node-v24.22.3-linux-x64/build-info.json
output/node-v24.22.3-linux-x64/sbom.spdx.json
output/node-v24.22.3-linux-x64.tar.xz
output/node-v24.22.3-linux-x64.tar.xz.sha256
output/node-v24.22.3-linux-x64.tar.xz.manifest.json
output/node-v24.22.3-linux-x64.tar.xz.asc   # 仅在设置了 SIGN_KEY_ID 时生成
logs/check-and-build.log
logs/build-node-v24.22.3-linux-x64.log
work/
```

默认包名为 `node-vX.Y.Z-linux-x64.tar.xz`（ARM64 为 `linux-arm64`）。
manifest 中的 `distribution=full` 表示完整的静态运行时，包含这份 Node.js
自带的 npm 和 npx。包中省略了 `include/` 下的开发头文件，以及 `share/` 下的
调试脚本和手册。

新构建的包会从已校验的 Node.js 源码包中复制 `README.md` 和 `CHANGELOG.md`。
更新日志沿用官方规则，按实际编译的主版本选择
`doc/changelogs/CHANGELOG_V<主版本>.md`，仅当该文件不存在时才使用源码根目录的
`CHANGELOG.md`。早期发布的包和本地缓存可以继续使用，无需为这两份文档重建。

未使用 JSON 配置时，设置 `WITHOUT_NPM=1` 或 `WITHOUT_COREPACK=1` 后，目录和包名会加上
`-local` 后缀，产物仅保存在本机。若旧缓存使用默认包名却缺少 npm、npx
或许可证文件，脚本会拒绝复用。请移除对应的缓存目录再编译。

`bin/npm` 和 `bin/npx` 是 JavaScript 脚本的符号链接，shebang 为
`#!/usr/bin/env node`，不是静态 ELF。把这个 `bin` 目录放在 `PATH` 最前面，
否则 `env` 会找到宿主机上的另一个 `node`：

```sh
export PATH="/opt/node-v24.22.3-linux-x64/bin:$PATH"
```

默认不传 `--without-corepack`，也不传 `--with-corepack`。22 和 24 因此保持
上游自己的 Corepack 默认值；26 只有显式 `--with-corepack` 才会装 Corepack，
本构建不传它，也不会下载 yarn 或 pnpm。`WITHOUT_COREPACK=1` 只在该版本的
configure 仍有 `--without-corepack` 时有效，26 会直接失败。镜像不安装 Rust，
因此不包含 TC39 Temporal JavaScript API。这和 Temporal 服务不是一回事。
完全静态的 `node` 仍然不能加载 native addon。

校验并解包：

```sh
sha256sum -c node-v24.22.3-linux-x64.tar.xz.sha256   # macOS 用 shasum -a 256 -c
tar -xJf node-v24.22.3-linux-x64.tar.xz
file node-v24.22.3-linux-x64/bin/node   # 应显示 statically linked
ls node-v24.22.3-linux-x64/bin/npm node-v24.22.3-linux-x64/LICENSE
```

### 标准包内的构建记录

新构建的标准包根目录包含以下记录，随压缩包一起校验和签名。已发布的包保持原样。

- `platform.json` 记录 Alpine 镜像、musl、开发包和 GCC 运行库的实际版本，包括 APK
  修订号。本地精简包和自定义包也会保留这份记录和 `licenses/` 中的 musl 与 GCC 声明。
- `dependencies.json` 记录源码依赖、实际运行版本和随 npm、Corepack 安装的各级包。
  `source_only` 标记只能在源码中确认的组件。
- `build-info.json` 记录源码和二进制的 SHA-256、源码验签结果、目标架构、基础镜像、
  Alpine 包版本、工具链和编译参数。托管构建还会记录构建脚本的提交号。
- `sbom.spdx.json` 是包级 SPDX 2.3 软件物料清单，区分运行依赖与源码输入。
  许可证字段中的 `NOASSERTION` 表示仍需自行核实。

### 缓存与重试

正常构建和 `--check` 都会检查已有校验文件与 manifest，冲突时停止并保留现场。
只缺一份记录时，可根据另一份记录和压缩包结构恢复。两份记录都缺失时，
未签名的缓存会从安装目录重新打包。已签名的包请配置原签名密钥，在宿主机上使用
`release.sh --existing` 验签并恢复记录。旧包缺少上述构建记录时，请用新的
`DATA_DIR` 重新构建，保留旧缓存和历史定制 OpenSSL 文件。

## 分发产物

先构建镜像，在 Linux 宿主机使用当前用户可写的专用数据目录。默认只构建并验收。

```sh
export DATA_DIR="$PWD/release-data"
NODE_MAJOR=24 bash release.sh

# 重试时指定目录里已有的确切版本，跳过编译
NODE_VERSION=v24.24.0 bash release.sh --existing
```

下列选项只在宿主机设置。构建容器会拒绝发布凭据、密钥和 webhook。

| 宿主机环境变量 | 用途 |
| --- | --- |
| `BUILDER_IMAGE` | 本地镜像，默认 `node-static-build-service`。同一次运行固定使用同一镜像 ID。 |
| `GNUPGHOME` / `SIGN_KEY_ID` | [专用密钥目录与签名指纹](#自托管构建的可选签名)，目录须放在 `DATA_DIR` 之外。 |
| `PUBLISH_GITHUB_REPO` | 设为自己的 `owner/repo` 后启用上传。 |
| `PUBLISH_ARCHES` | 默认 `current` 只发本机架构。两台主机都设为 `all` 时，x64 和 arm64 共用一个 Release。 |
| `GH_TOKEN` | 仅授予目标仓库 **Contents: Read and write** 权限的细粒度令牌，也支持 `GITHUB_TOKEN`。 |
| `NOTIFY_WEBHOOK` | 接收开始、完成与失败通知的私密 URL。 |
| `NOTIFY_FORMAT` / `NOTIFY_HOST` | 通知格式可选 `plain`（默认）、`wecom`、`dingtalk`、`feishu`，显示名默认用宿主机名。 |

需要定时发布时，用宿主机的定时任务调用 `bash release.sh`。请勿把 Docker 套接字、密钥或
令牌挂进构建容器。脚本在离线容器里检查压缩包副本，仅离线签名容器能读取私钥，
仅上传容器接收 GitHub 令牌和验签所需的公钥。通知由独立容器发送。
定制包和未通过源码验签的包不能通过此入口发布。

新建 `node-v<version>` 时，上传端将目标仓库默认分支的当前提交固定为标签目标，
先向草稿上传压缩包、SHA-256 校验文件、完整包 manifest 和可选分离签名，
逐一核对 GitHub 返回的文件摘要后再公开。支持开启不可变发布的仓库。

**双架构发布**时，两台主机使用相同的目标仓库、Node 版本、镜像配置和签名开关。
按上表设置凭据，先在一台主机上运行，再在另一台运行，架构顺序不限。

```sh
NODE_VERSION=v24.24.0 PUBLISH_ARCHES=all bash release.sh
# 如果中断，在出错的主机上复用原文件重试
NODE_VERSION=v24.24.0 PUBLISH_ARCHES=all bash release.sh --existing
```

第一台主机把已验收文件的摘要写入草稿中的隐藏注释。请保留草稿原样，
第二台会核对这批文件和本机文件后再公开。两台主机各自在本地验签，无须共享私钥。
请仅给可信人员仓库写权限，并按顺序上传，避免同时创建草稿。
重跑会跳过内容相同的文件，遇到内容冲突、无关草稿、已有标签或多余附件时停止并保留现场。
锁定后无法再追加另一种架构。旧的可变 Release 仍可按原有流程补齐元数据。

Node 标签与项目自身的版本标签（例如 `0.5.0`）分开，发布时保留仓库的 Latest 指向。

不设置 `PUBLISH_GITHUB_REPO` 时，产物只留在 `$DATA_DIR/output`。
发布失败会走现有的 webhook 通知（如果配置了 `NOTIFY_WEBHOOK`），并且不会
删除本地产物。

GitHub 规定单个 Release 资产必须小于 2 GiB，一个 Release 最多 1000 个资产。
对总大小和下载流量没有文档化的上限。一份静态 `node` 压缩包远低于这些限制。

### 非官方构建标识

这些是非官方的社区构建，与 OpenJS 基金会或 Node.js 项目没有隶属或背书
关系。每个包里都有一份说明这一点的 `NOTICE`，以及 Node.js 的 `LICENSE`
（开启 npm 时还有 `LICENSE.npm`）。GitHub Release 说明里会重复这些内容，
写明完全静态的 `node` **不能加载 native addon**，并链到官方 Node.js 发行
说明。自托管的发布说明还会记录 Alpine 和 OpenSSL 版本。

### 校验下载

Linux AArch64 选 `arm64`，Linux x86-64 选 `x64`。下载同一版本、同一架构的
压缩包及配套文件，共 **6 个文件**。请完整解压
[构建服务 0.5.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/0.5.0)
等可信版本的源码包，保留隐藏目录 `.github`。验签工具使用该副本中的退役记录。
如需最新迁移提示，请使用已审阅的 `main` 源码。
请在源码根目录执行下面的命令。需要 Python 3.11+、GnuPG 2.4 和支持
`gh attestation verify` 的新版 GitHub CLI。

```sh
version=v26.15.1
arch=arm64
archive="node-${version}-linux-${arch}.tar.xz"
gh release download "node-${version}" --repo zackzergzeng/node-static-build-service \
  --pattern "$archive*" --dir downloads
python3 .github/scripts/sign-node.py verify-all "downloads/$archive"
```

命令成功退出后再解包运行。每份新签名使用独立的 Ed25519 密钥。脚本先通过
`.asc.sigstore.json` 核对分离签名 `.asc` 的 GitHub 证明，确认签名来自本仓库
`main` 上的[签名工作流](.github/workflows/sign-node.yml)，由 GitHub 托管的
执行器生成，文件名也与当前版本一致。然后在临时密钥环中用签名内嵌的公钥
验证压缩包，并核对独立公钥 `.pub.asc`、`.sha256` 和 `.manifest.json`。
整个过程不会改动你的个人密钥环。

GnuPG 可能提示新公钥的所有者信任级别未知。单凭 GPG 验签成功无法确认发布者，
因为包、公钥和签名可能被一同替换。请同时核对 GitHub 证明。该证明覆盖签名文件，
Node.js 官方源码的签名由构建阶段另行验证。
首发三个版本的[公钥指纹和签名证明](SECURITY.md#first-release-fingerprints)可单独核对。

`verify-all` 还会核对压缩包本身的构建证明，确认来自 `main` 上的
[发布工作流](.github/workflows/publish-node.yml)。v22.24.0、v24.24.0 和 v26.15.0
的三个首发 x64 原包早于这项功能。只有文件名与固定 SHA-256 同时匹配才略过这一步，
仍须完成六文件验签。`verify` 命令省略压缩包的构建证明检查。

验证 `v24.24.0-r2` 这样的修订包时，`version` 和六个文件名都要保留后缀。
如果修订号超出本地策略，两条验签命令都会通过只读 GitHub API 核对已锁定的
公开 Release 及其标签，只从发布提交读取 `release-policy.json`，确认该修订号正是
当时批准的发布目标。签名证明必须来自同一提交，`verify-all` 还会对压缩包的构建证明
做同样的核对。无法访问 GitHub 或任何检查失败时请停止。这个查询不能添加主版本、
授权签发或修改本地策略。

原版 `0.2.0` 脚本可以验证上面无后缀的示例包，但不支持查询新修订。
请将整套源码升级至 `0.3.0` 或更高版本。
如果必须保留旧脚本，请单独复制一份 `0.2.0`，只把其中的
`.github/scripts/release-policy.json` 换成你已独立审核的发布提交中的同名文件，
再在副本中运行 `verify-all`。旧脚本无法核对证明是否来自指定提交，也不会提示退役。
请勿使用下载包附带的策略文件。

## GitHub 托管构建

工作流合入公开仓库默认分支后，GitHub Actions 每天 UTC 04:15（北京时间 12:15）
检查 Node.js 22、24、26。每次推送到 `main` 的改动包含
`.github/workflows/build-node.yml` 时也会启动检查，包括引入该工作流的首次合并。
工作流从 Node.js 发行索引为每个主版本选择最新稳定源码，
分别检查 Linux x64 和 ARM64，只编译缺少的架构，发布到同一个 `node-vX.Y.Z` Release。已发布且校验完整的包
会跳过。定时任务跟踪各主版本的最新版本，不回填历史补丁版本。

托管版本由 [release-policy.json](.github/scripts/release-policy.json) 管理。
托管构建、发布和签名只接受 `tracked_majors` 中的主版本。
停更时将对应主版本移到 `verify_only_majors`，历史包仍可通过日常审计、`verify` 和
`verify-all` 验签。`regression_version` 必须是跟踪范围内的完整稳定版本号。
GitHub 的手动运行菜单是静态配置，需要同步修改 [build-node.yml](.github/workflows/build-node.yml)
中的 `major` 选项。CI 会核对顺序和内容。自托管的 `NODE_MAJOR` 和定制依赖 JSON 独立生效。

[发布巡检](#发布告警)按 [Node.js 官方日程](https://github.com/nodejs/Release/blob/main/schedule.json)
检查每个跟踪主版本的支持期限。从到期前 30 个 UTC 自然日起，Actions 每次巡检都会提醒，
直到维护者通过 PR 调整策略。日期本身不会停止构建、变更维护范围或触发事故告警。
日程不可用或日期无效时，巡检无法确认恢复。

已发包需要更新静态库时，先审核镜像和库版本。如果该 Node 源码仍是对应主版本的最新稳定版，
可以在策略中把 `"rebuilds": {}` 改成例如 `"rebuilds": {"v24.24.0": 2}`。
保留以前的记录，每个 PR 只递增一版。用完整源码版本试编译后，在默认分支选择该主版本，
留空 `node_version` 运行，或等每日任务执行。新标签为 `node-v24.24.0-r2`，下载路径、
包名和签名恢复用 `v24.24.0-r2`，上游源码和 `node --version` 仍为 `v24.24.0`。
核验两种架构后需要重新部署新二进制。旧版保留可验签，禁止重新签发。
登记新修订后，新版验签工具会提示旧包用户迁移。上游发布新补丁后，新版本自动使用无后缀的标签。

**旧补丁退役。** 仍在使用 `v26.15.0` 的用户请验证并部署
[v26.15.1](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1)。
退役包仍能按原文件验签，验证成功后会提示迁移目标。验签成功只能确认来源与完整性，
不能保证版本仍在接受安全维护。

替代版的两个架构都通过验证并完成登记后，单独提交 PR 更新
[release-retirements.json](.github/scripts/release-retirements.json)。
例如 `"v26.15.0": "v26.15.1"` 会让 `v26.15.0` 的所有修订一起退役。
两端都填写不带修订号的源码版本。CI 要求两者已在目标分支的历史清单中，替代版必须是
同一主版本下的更新版本。如果替代版以后也退役，迁移提示会沿替代关系找到最终版本，
使用该版本已登记的最高修订号。退役后停止托管构建和签发。仅发布新补丁不会自动退役旧版。

同一公开仓库内的 PR 如果改到了镜像、构建脚本或托管构建工作流，会为两种架构
完整编译固定版本 `v26.13.1`。编译作业只有仓库读权限，解压并验证成品后上传
Actions artifact，发布作业会跳过。

同仓库 PR 的 `Native build verification` 会核对同一版本的两种架构都编译成功。
只改文档时跳过编译并给出通过状态。来自 fork 的 PR 跳过原生编译，审核后可在可信分支验证。
[主分支规则模板](SECURITY.md#main-branch-policy)包含这项检查和两项 CI 检查。已有规则集需要手动补选这项检查。

在 **Actions → Build static Node.js → Run workflow** 选择分支和 `major`
（`22`、`24`、`26` 或 `all`）。

| 运行方式 | 结果 |
| --- | --- |
| 默认分支，`node_version` 留空 | 检查缺包并向 Release 发布构建成功的包。 |
| 其他分支或标签 | 编译验证，产物放在本次 Actions 的 artifact。 |
| 任意分支，填写 `node_version`，如 `v26.13.1` | 即使该版本已经发布，也重新编译并生成 artifact，只用于验证。 |

在本地检出的 PR 分支上，下面的命令可以手动复测 Node 26。

```sh
gh workflow run build-node.yml --ref "$(git branch --show-current)" \
  -f major=26 -f node_version=v26.13.1
```

GitHub 为 x64 和 ARM64 分别分配 `ubuntu-24.04` 和 `ubuntu-24.04-arm` 原生执行器。
Alpine 容器编译静态 `node`，打包内置 npm、npx 及许可证。执行器随后检查压缩包的
SHA-256，解压后核对 `process.arch`，运行包里的 `node`、`npm`、`npx`，并检查
ELF 是否包含动态解释器或依赖的共享库。压缩包、校验文件及 manifest 作为
Actions artifact 保留 7 天，失败编译日志同样保留 7 天。正式发布的文件可在对应版本的 Release 下载。

`main` 上的固定版本验证与定时发布分别排队，有空闲执行器即可并行。
Actions 摘要分别记录首次排队、等待执行器、构建、验收、上传临时产物和发布的耗时。
每个编译作业另列源码准备、编译安装和打包校验的耗时。重试时 GitHub 沿用原始创建时间，
因此跳过首次排队统计。统计失败不影响构建或发布。

每个版本的每种架构有独立的编译作业，超时为 300 分钟，只有仓库读权限。
[发布工作流](.github/workflows/publish-node.yml)按顺序向同一标签上传两种架构的包，
为每个验收通过的包独立签名并生成构建证明。私有仓库跳过版本查询、编译与发布。

### 依赖安全复核

进入 **Actions → Build static Node.js**，选择 `main` 上已完成的每日运行，
在摘要查看 **Review public dependency advisories**。可在七天内下载
`dependency-review-<attempt>`。请使用最近一次成功验签的结果，过了
`valid_until`（36 小时）重新检查。报告仅查询公开数据。签名和发布独立运行，
[发布告警](#发布告警)会单独核对复核结果。

- `components.json` 按发布 ID、标签、修订、架构和 SHA-256 标识每个验签通过的包。
  退役版本保留迁移目标。早期包可能缺少运行时版本或完整的构建清单。
- `dependency-review.json` 记录清单摘要、各来源的错误和建议动作。按标签和架构关联。
  `review` 表示命中待复核，`unknown` 包括证据不足和公告范围不明。遇到超时、
  限流或报告缺失时请保留待办。未命中只代表现有数据中没有匹配项。

| 复核范围 | 判断与处置 |
| --- | --- |
| Alpine | 用完整 APK 修订、来源包和仓库核对 [SecDB](https://secdb.alpinelinux.org/) 和两种架构的索引。`current-index` 表示按当前索引推断。复核子包是否受影响、没有修复版本的条目以及两种架构能否取得修复版。 |
| 构建工具和静态库 | `builder` 对应当前原生镜像，`build-tool` 对应当时的构建环境。更新工具并检查构建过程。确认静态库有影响后，按策略审查符合条件的包修订，验收并重新部署。 |
| Node 和内置依赖 | 将[官方安全公告](https://nodejs.org/en/blog/vulnerability)与[结构化版本范围](https://github.com/nodejs/security-wg/blob/main/vuln/core/index.json)、同一主版本的安全更新对照。按运行时证据复核 OpenSSL、SQLite、libuv 和 V8。更新宿主机不会替换静态包内的代码。 |
| 实际安装的 npm 包 | 在 `locations` 查看 npm（含 npx）、Corepack 和各层依赖路径。仅向 [GitHub 安全公告库](https://github.com/advisories) 分批查询包名，用运行器自带 npm 的 semver 在本地比较版本。核实触发条件，优先使用上游修复后的 Node 版本。 |

#### 按维护方式查看结果

摘要先核实证据和有效期，再把每条记录归入一个类别。同一份公告可能涉及多个 APK
或安装版本，`Distinct IDs` 一栏在每个类别内按公告编号去重。

| 类别 | 处置方式 |
| --- | --- |
| `confirmed` | 优先处理人工确认影响 Linux 的记录，涵盖所有范围。发布巡检仍按复核结论告警。 |
| `upstream` | Node 及随附的 npm 依赖跟随 Node 官方发版。核对实际打包版本后再确认修复。 |
| `platform` | 等 Node 官方发布新版本时，一并评估当前构建镜像和静态库的更新。 |
| `historical` | 检查当时使用的构建工具。当前镜像的版本变化不会改写历史记录。 |
| `not-applicable` | 保留人工确认不适用的结论，证据变化或到期后重新复核。 |

在 `dependency-review.json` 的 `triage.findings` 中按 `category` 筛选。分类成功后，
`triage.categories` 会列出各类记录总数、各结论数量和去重后的公告数。展开原始来源明细，
可查看具体版本，并按架构对照历史构建工具和当前镜像。数据缺失和公告范围不明仍会在摘要中提示。
分类不会自动确认或关闭风险。

Node 发新版后，在 **Bundled npm tree** 表中核对实际安装的 `npm`、`tar` 和
`pacote`，包括嵌套副本。只有这三个包的版本和路径都一致时，两个架构才合并显示。
按新包的 `locations` 逐条核实公告。数据缺失时不能认定已修复。

等待上游修复期间，建议在隔离的低权限环境执行安装，不传入发布凭据。仅运行应用时，
可在校验完整下载包后省去 npm 和 npx，保留适用的许可文件。

#### 登记 Linux 复核结论

`triage.findings` 按范围、包名、准确版本和公告归组。登记前先查看对应目标和原始
`sources` 记录。优先核对各维护线随 npm 安装的 `tar`，逐条查看公告所列修复版本。
标准包继续使用上游 Node 自带的依赖。某条公告只涉及 Windows 时，同一包的其他公告仍需复核。

通过 PR 更新 [dependency-reviews.json](.github/scripts/dependency-reviews.json)。
从目标记录原样复制 `scope`、`package`、`version`、`advisory` 和 `evidence_sha256`，
填写可公开的判断依据 `reason`、UTC 复核日期 `reviewed` 和到期日期 `expires`
（YYYY-MM-DD，间隔不超过 90 天），并选择一个 `decision`。

| 结论 | 适用场景 |
| --- | --- |
| `tracking` | 仍需判断 Linux 使用条件或等待上游修复，持续跟踪。 |
| `not-applicable` | 有证据表明这些 Linux 目标缺少公告要求的条件。 |
| `confirmed` | 已确认受影响，需要处置。未披露的细节请走私密报告渠道。 |

到期日 UTC 零点起，或公告、安装路径、目标集合、归档摘要发生变化时，相关结论回到
`review`。原始版本命中始终保留。清理旧记录前先检查 `triage.unmatched`，
数据缺失时无法确认已经修复。

从到期前 7 个 UTC 自然日起，日报在 **Review deadlines** 表中单列临期和过期结论，
包括已判定不适用的记录。Actions 每次汇总提醒一次。`triage.findings` 中的
`review_days_left` 从报告日期起算，0 表示当天已过期，负数表示已逾期的天数。
请重新核对证据后再通过 PR 更新结论。证据变化或复核日期在未来时，仍需立即复核。
单凭到期不会创建公开 Issue，也不会阻止发布。

在 Linux 可信源码目录复查时，需要新版已认证的 GitHub CLI、Python 3.11+、
GnuPG、Docker、Node.js 和 npm。从同一次运行的 `current-builder-<attempt>-<arch>`
产物中将 `x64.json` 和 `arm64.json` 放到 `builders/`。缺少哪个架构的文件，
报告就标记该构建镜像不可用。每次使用新输出目录，保留原始证据。

```sh
export GITHUB_REPOSITORY=zackzergzeng/node-static-build-service
out="$(mktemp -d)"
python3 -B .github/scripts/sign-node.py audit --components "$out/components.json" &&
  python3 -B .github/scripts/dependency_review.py "$out/components.json" builders
```

### 发布告警

[Release health](.github/workflows/release-health.yml) 在 `main` 构建结束后巡检，
也会独立在每天 UTC 02:37、08:37、14:37、20:37 执行。手动检查时，在
**Actions → Release health → Run workflow** 选择 `main`。运行摘要提供构建和 Release 链接。

- 发布构建失败或取消时告警。PR 和指定精确版本的验证不计入发布。手动构建成功也不会
  清除每日构建失败的告警。
- 未过期且证据仍匹配的 `confirmed` [Linux 复核结论](#登记-linux-复核结论)会触发依赖告警，
  沿用同一条可选的去重 Issue。仅命中版本范围、持续跟踪、缺少 Node 公告范围等情况保留在报告中。
  请打开巡检所链接运行的 **Review public dependency advisories** 查看详情。
- 数据源不可用、报告上传失败、证据过期等情况会单独标为未知。巡检失败，已有 Issue 保持打开，
  单凭这些情况不会新建公开 Issue。其他来源故障不影响已经确认的风险告警。
  确认结论过期或证据变化后要重新复核。如果相关版本已退出维护范围，完整的新报告可确认恢复。
- 巡检核对 `main` 最近一次完成的发布运行、对应重试次数的步骤结果和报告元数据，
  不下载报告。为保守起见，36 小时从验签步骤开始时算起。复核策略变化后需等待重新审计。
  可等待每日任务，或在 `main` 上运行不指定精确版本的 **Build static Node.js**，
  后者可能发布缺少的包。单独运行 **Release health** 只复查现有结果。
- 构建工作流被禁用，或最近 36 小时内创建的定时任务没有一条完成时告警。重跑沿用
  原任务的创建时间。
- 按版本策略跟踪各主版本的最新稳定源码和已批准的 `-rN` 修订。取 Node.js 索引日期和
  最近一次版本策略合入 `main` 的日期中较晚的一天，留出之后完整的一个 UTC 日。到期仍无正式发布时
  告警，草稿和预发布版均不算。已公开的 x64 或 ARM64 附件缺失或异常时立即告警。
  每日审计仍负责下载验签。
- 新补丁发布后，本仓库仍会核对已登记的 Release ID、标签指向的提交和历史 Node 附件。
  若版本消失或标签指向改变，请先排查原因。巡检时发现新版本已正式公开至少两分钟却
  仍未锁定，就会告警。无法读到锁定状态时，已有告警会保持打开。
- 已锁定的 Node 或项目版本从公开时间起算。满 24 小时仍未登记时，下一次巡检会提醒并保留已有告警。
  满 48 小时会让巡检失败，并沿用已启用的去重 Issue 告警。超时后仍生成已验证的登记补丁，
  审核并合并登记 PR 后，下一次正常巡检会确认恢复。
- Alpine 仓库停止支持或缺少 musl 安全修复时告警。构建环境检查 `main` 和
  `community`。已发布的静态包按清单中记录的 Alpine 分支检查 `main` 的 musl
  修复记录。每个维护中的源码版本检查已登记的最高修订。新补丁发布不会自动退役旧版。
  常规更新会写入每日摘要。
  若[平台预检](#更新-alpine-和-musl)暂停了待构建的新包，也会触发构建失败告警。
  上游数据不可用时不会关闭已有告警。
- **Historical platforms** 单列已退役的源码和仅验签的主版本。只有构建镜像或维护中的包
  仍使用同一 Alpine 分支时，才复用已有的 musl 数据做历史对照。没有对照数据不能证明安全。
  共享分支仍会对维护中的目标告警。历史版本继续核对 ID、标签、附件、签名和来源证明。

默认只运行只读检查。想接收邮件，请在[个人通知设置](https://github.com/settings/notifications)
选择 **System → Actions → Email**，可勾选 **Only notify for failed workflows**。
定时任务通知通常发给工作流创建者，修改定时表达式或重新启用工作流会改变收件人，
详见 [GitHub 的通知规则](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs)。

如需公开 Issue 告警，先启用 Issues，再到 **Settings → Secrets and variables →
Actions → Variables** 新建仓库变量 `RELEASE_HEALTH_ISSUES`，值设为 `true`。
只有独立的 Issue 作业获得 Issues 写权限。同一轮故障只开一条 Issue，全部检查恢复后
自动关闭。构建中、发布宽限期内或数据不可用时不会关闭。删除变量即可停止更新。
无需 webhook、个人令牌或发布权限。

如果整个仓库的 Actions 定时任务都停止，巡检也会停止。可在独立主机上用含完整历史的 `main` 分支、
已登录且支持 `gh api --slurp` 的 GitHub CLI 和 Python 3.11 以上版本执行同一只读检查。

```sh
GITHUB_REPOSITORY=zackzergzeng/node-static-build-service python3 -B .github/scripts/release_health.py
```

### 登记新发布

本仓库的 Release health 发现已锁定的新发布时，会自动生成[历史清单](.github/scripts/release-inventory.json)
的更新。巡检核对 Release ID，确认标签指向 `main` 历史中的提交。对于 Node 包，还会核对
12 个附件、两个架构的 GPG 签名，并确认签名证明和归档构建证明均来自该提交。

默认在运行结束后 7 天内下载 **release-inventory** 产物，对照原始发布记录审核
`inventory.patch`，在基于最新 `main` 的分支执行 `git apply /path/to/inventory.patch`，
然后提交 PR。CI 会拒绝删除或修改已有记录。

如需自动开 PR，在 **Settings → Actions → General → Workflow permissions** 勾选
**Allow GitHub Actions to create and approve pull requests** 并保存。然后在
**Settings → Secrets and variables → Actions → Variables** 新建仓库变量
`RELEASE_INVENTORY_PRS`，值设为 `true`。只有独立的提议作业获取仓库内容和 PR 写权限。
它会创建审核分支并提出 PR，不会批准或合并。请先核对差异，若 GitHub 提示批准运行 CI，
再批准运行。自动开 PR 失败时，可使用摘要里的比较链接或下载补丁。删除变量后恢复为只生成产物。

### 如何获取构建

**不要**用仓库的 "Latest" Release 或
`/repos/{owner}/{repo}/releases/latest` 来下载这些二进制。"Latest" 留给
像 `0.5.0` 这样的项目版本。

下载已知的 Node 版本：

```sh
# 浏览器或 curl：
# https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1
# https://github.com/zackzergzeng/node-static-build-service/releases/download/node-v26.15.1/node-v26.15.1-linux-x64.tar.xz

gh release download node-v26.15.1 \
  --repo zackzergzeng/node-static-build-service \
  --pattern 'node-v26.15.1-linux-x64.tar.xz*'
```

要查看已经发布的 Node 构建，打开仓库的 Releases 页面，或列出以 `node-v`
开头的标签：

```sh
gh release list --repo zackzergzeng/node-static-build-service
curl -fsSL https://api.github.com/repos/zackzergzeng/node-static-build-service/releases \
  | jq -r '.[] | select(.tag_name | startswith("node-v")) | .tag_name'
```

### 托管签名与补签

新的托管 Release 先保存为草稿，绑定运行工作流的提交。若 GitHub 确认创建成功，
但列表中暂时查不到该草稿，发布作业会依次等待 1、2、4、8、15、30 秒再查询，
累计最多等待 60 秒。草稿只创建一次。遇到 API 错误、同名记录重复或草稿归属不符，
作业会立即停止上传。

编译作业在上传前将验收包的 SHA-256 写入作业摘要。签名作业用该值核对远端原件，签名后清理
临时私钥，确认签名和证明有效后才上传三个签名文件。最后一个发布作业重新下载 12 个附件，核验两个架构的
GPG 签名，并确认压缩包和签名的证明都来自本次提交，然后公开 Release，保留项目的 Latest 指向。
本仓库的发布作业会按 ID 回读刚公开的 Release，累计最多等待 60 秒，让 GitHub 确认锁定。
如果这一步失败，版本已经公开。请先核对发布页面和仓库设置，再重试检查，切勿重复发布。

失败时请在临时产物保留期内到**原运行记录**重跑失败作业。新编译的摘要可能变化。
遇到其他提交创建的草稿、已占用的标签、多余的附件或文件变更，发布会停止。
清理前请人工核对草稿并保留原始验收证据。开启不可变发布后，正式发布时会锁定
标签和附件，修正时请走经过审核的包修订流程（例如 `-r2`）。

**编辑旧版说明前，请先核对标签和所有预期附件。** 开启不可变发布时，旧版可能没有
立即锁定，但保存说明时 GitHub 可能会锁定标签和附件。本项目更新
[node-v26.15.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.0)
迁移提示时就发生了这种情况。编辑前后都请核对 Release 的 `immutable` 字段。
值为 `true` 时仍能编辑说明，但不能追加或替换文件。

`main` 准备重编缺少的包时，会从 8 个 UTC 日前查起，只读取失败的正式发布运行的作业和产物元数据。
如果上传、签名、生成构建证明或最终发布失败，且验收产物仍可用，计划会暂缓该版本并报告失败。
其他版本和元数据修复照常进行。只剩部分产物时，请先检查原始记录。
检查不会下载或签署其他运行的文件。

1. 在运行摘要的 **Plan pinned versions** 查看原运行链接、提交号和产物到期时间，
   核对原编译摘要中的 SHA-256 和草稿。
2. 若已公开，先查 Release ID、锁定状态和审计结果。若尚未公开，在产物保留期内
   （通常为 7 天）回到原运行选择 **Re-run failed jobs**，也可使用摘要里的命令。
3. 若 Actions 元数据暂时不可用，先重试计划。人工核对后确需重新编译时，在
   **Build static Node.js → Run workflow** 选择 `main` 和受影响的主版本，
   留空 `node_version`，勾选 `rebuild_after_review`。该选项只跳过恢复检查，
   草稿归属、签名和构建证明仍须通过验证。

每日只读巡检会检查跟踪中和仅验签主版本下所有已发布包的两种架构，逐个下载并核对 GitHub 摘要，
执行与 `verify-all` 相同的验收，不运行下载的程序，也不会自动补签。查询异常和校验冲突
只会排除出错的版本与架构，其余工作继续。失败目标会列入 Actions 摘要，整次运行标为失败。

如果未锁定的 Release 只缺校验文件或 manifest，发布作业会核验远端原件并补齐元数据，无需编译。
若签名仍不完整且没有原始验收包，修复作业会提示手动补签。重新构建得到的不同摘要
不能用于批准原包签名。

给仍允许签发的公开版本补签时，维护者可在 **Actions → Sign static Node.js** 选择 `main`，
填写精确版本号、架构和已验收构建记录中的压缩包 SHA-256（小写）。不要只凭待签名下载包
自身提供的摘要批准签名。重试会核验并复用已有签名，补齐缺失的证明或公钥，发现
冲突立即停止。补签和元数据修复都不会为旧包生成新的构建证明。

### 自托管构建的可选签名

将专用的 `GNUPGHOME` 目录放在仓库和 `DATA_DIR` 之外，权限设为 `700`。宿主机脚本仅在签名时挂载它。
GPG 代理需要在该目录中创建套接字和锁文件。
将 `SIGN_KEY_ID` 设为可非交互签名的密钥完整指纹。
主密钥指纹允许使用其签名子密钥。要限定某把子密钥，在该子密钥指纹后加 `!`。
新生成或缓存的 `*.tar.xz.asc` 都要核对签名者和压缩包。密钥不可用或验签失败时
停止上传。若目录中已有 `.asc`，发布时也需要配置 `SIGN_KEY_ID`。
签名或上传失败会返回非零退出码，保留本地产物。

## Docker 环境要求

Dockerfile 使用 [`COPY --chmod`](https://docs.docker.com/reference/dockerfile/#copy---chmod)，
需要 1.2 或更高版本的 Dockerfile 前端。请用 [BuildKit](https://docs.docker.com/build/buildkit/)
构建 Linux 镜像。用 `docker version` 检查引擎，用 `docker buildx inspect` 检查构建器。
不支持 CentOS 7 自带的 Docker 1.13。

请保留 Docker 默认的 seccomp 策略。在 Alpine 中执行 `make` 或 `[ -x ]`
出现 `Operation not permitted` 时，可能是旧容器运行时或 libseccomp 拦截了 `faccessat2`。
请一并升级宿主机系统、Docker 和 libseccomp，或迁移到同架构且受支持的构建主机。
仅搬运镜像无法改变宿主机的系统调用策略。部署前请验证压缩包，并在目标内核上试运行。

SELinux 为 `Enforcing` 时，请使用专用私有数据目录，挂载时加 `:Z`，例如
`-v /opt/node-static-build:/data:Z`。镜像内已有 Python、GnuPG 和 Bash。
使用 `release.sh` 时宿主机也需要 Bash 和常用 Linux 命令。建议用原生 x64 和 ARM64 主机编译。

## 查看测试和发布结果

[定制依赖集成测试](.github/workflows/custom-deps.yml)在原生 x64 和 ARM64 上实际编译
[示例配置](dependencies.example.json)，检查静态链接与版本，运行加密、TLS、国际化、
线程和压缩测试，再离线安装一个本地 npm 包并用 npx 执行。此工作流没有发布权限。

按提交查验对应的记录：

- **CI** 运行 ShellCheck、Hadolint、构建选项、签名和发布恢复的离线测试。镜像作业构建 Dockerfile 并启动容器执行 `--help`。[CI 运行记录](https://github.com/zackzergzeng/node-static-build-service/actions/workflows/ci.yml)
- **Build static Node.js** 按 Node 版本和架构列出编译作业。打开作业可查看压缩包解压后的运行结果和 Actions artifact。[构建记录](https://github.com/zackzergzeng/node-static-build-service/actions/workflows/build-node.yml)
- **Releases** 列出实际发布的版本及其压缩包、校验文件和 manifest。[发布文件](https://github.com/zackzergzeng/node-static-build-service/releases)

## 许可证

使用首发的六份 Linux 签名包时，请同时保留[第三方许可补充材料](THIRD_PARTY_NOTICES.md)。
新构建会把对应版本已核对的许可和署名放入 `licenses/`。

本仓库中的脚本、Dockerfile 和文档使用 MIT License，见 [LICENSE](LICENSE)。

项目源码包提供构建服务。单独发布的运行时压缩包包含 Node.js、npm 和上游许可声明。若你分发本工具编出的
静态 `node`，或公开发布预构建的服务镜像，需要自行遵守相应上游许可证。每个
产物包已包含 Node.js 的 `LICENSE` 和一份 `NOTICE`（开启 npm 时还有
`LICENSE.npm`）。更完整的说明见英文 README 的 License 一节。

## 商标

本项目独立维护，与 OpenJS Foundation 或 Node.js 项目无隶属关系，未获其背书。
Node.js® 是 OpenJS Foundation 的注册商标。npm is a registered trademark of npm, Inc.
