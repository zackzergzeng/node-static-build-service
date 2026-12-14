# node-static-build-service

一个常驻的 [Alpine](https://alpinelinux.org/) 3.22 容器。容器里的 busybox
`crond` 按计划执行 `check-and-build.sh`：检查 [nodejs.org](https://nodejs.org/)
上 `NODE_MAJOR`（默认 24）的最新正式版，如有需要就在本容器里从源码编译
**完全静态链接** 的 `node`（架构跟随宿主机：x64 或 arm64）。

没有 docker-in-docker，也不挂 `docker.sock`。编译在 musl 上进行，产物是纯静态的，
宿主机是较老的发行版（例如 CentOS 7，只要 Docker 守护进程够新）也能使用。

`--fully-static` 会关闭 `dlopen`，编出来的 `node` **不能加载 native addon**。

English README: [README.md](README.md)。

## 上手

在本目录执行：

```sh
docker build -t node-static-build-service .
mkdir -p data
docker run -d --name node-static-build --restart=always \
  -e NODE_MAJOR=24 -e TZ=UTC -e RUN_ON_START=1 \
  -v "$PWD/data:/data" \
  node-static-build-service
```

也可以：`docker compose up -d --build`（旧版用 `docker-compose`）。

生产环境可以把数据目录固定到宿主机路径，例如
`-v /opt/node-static-build:/data`。若 `getenforce` 显示 `Enforcing`，挂载写成
`/opt/node-static-build:/data:Z`。

构建镜像时默认使用 Alpine 官方 apk 源。在中国大陆可换成清华镜像：

```sh
docker build --build-arg APK_MIRROR=mirrors.tuna.tsinghua.edu.cn -t node-static-build-service .
```

默认每天 04:15（`TZ` 时区，默认为 `UTC`）检查一次。完整环境变量表见
[README.md](README.md)。常用新增变量：`PUBLISH_GITHUB_REPO`（发布到
GitHub Releases 的 `owner/repo`）、`GH_TOKEN`（只放在环境变量里）、
`SIGN_KEY_ID`（可选，为 tarball 生成分离签名）。
需要企业微信 / 钉钉 / 飞书通知时增加：

```sh
-e NOTIFY_WEBHOOK='<your webhook URL>' -e NOTIFY_FORMAT=wecom   # 或 dingtalk、feishu
```

请把真实 webhook 当作密钥，不要提交到仓库。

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
tail -f data/logs/check-and-build.log
tail -f data/logs/build-node-*-linux-*.log
```

脚本默认按 CPU 核数和每个编译任务约 2 GiB 内存估算并行度，同时考虑宿主机内存与
cgroup v1 或 v2 上限。内存紧张时可以通过 `JOBS=1` 手动覆盖。所有版本都传
`--fully-static`，只有上游仍在帮助中列出 `--enable-static` 时才附加该参数。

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
使用配置时请将 OpenSSL 写在 `dependencies` 内，清空 `OPENSSL_VERSION`。
启用 `WITHOUT_NPM` 或 `WITHOUT_COREPACK` 时，去掉对应的依赖项。

定制包位于 `data/output/node-vX.Y.Z-linux-<架构>-custom-<配置摘要>.tar.xz`，
附带 `.sha256`，即使配置了 `PUBLISH_GITHUB_REPO` 也只保存在本机。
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

### 缓存与重试

指定 `OPENSSL_VERSION=3.5.10` 时，构建结果存放在 `output/openssl-3.5.10/`，
文件名保持不变。复用前会核对程序实际使用的 OpenSSL 版本。旧脚本曾把自定义
OpenSSL 产物放在默认目录，切回内置版本前请先移走这类旧产物。

`--check` 与正常运行都会核对已有校验文件和 manifest。若至少一份记录有效，或
已有签名能通过 `SIGN_KEY_ID` 验证，正常运行会保留原压缩包并补齐缺失的记录。
补齐完整包元数据前还会检查压缩包里的 npm 结构。没有这些凭据时才从安装目录重新打包。
校验冲突时停止并保留现场。需要从源码重编时，移走对应的安装目录再运行。

## 分发产物

成品可以发布到本仓库的 [GitHub Releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)，
不必自建对象存储。

设置 `PUBLISH_GITHUB_REPO` 为 `owner/repo`，并把令牌放到 `GH_TOKEN`（或
`GITHUB_TOKEN`）里。使用[细粒度个人访问令牌](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token)，
对该仓库授予 **Contents: Read and write**。不要把令牌提交进仓库。

脚本按需创建 `node-v<version>` Release，上传压缩包、SHA-256 校验文件、完整包
manifest 和启用签名后验证通过的分离签名。x64 和 arm64 构建机可将各自的包追加到同一个 Release。

发布中断后重跑，脚本会核对 GitHub 记录的压缩包 SHA-256 与已有校验文件、manifest。
如果包已上传但附属文件缺失，脚本会先确认该摘要对应的压缩包包含完整的 Node 和
npm 目录，再补传缺少的文件。无法取得摘要、包结构不完整或已有元数据冲突时，
任务会报错，并保留原有资产。同名远端包与本地包内容不同时，自托管上传会保留两边的文件并返回失败。

这些标签有意与项目自身的版本标签（例如 `0.1.0`）分开。创建时带
`--latest=false`，避免 Node 产物变成仓库的 "Latest" Release。

不设置 `PUBLISH_GITHUB_REPO` 时行为与原来相同，产物只留在 `/data/output`。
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
压缩包及配套文件，共 **6 个文件**。在可信的
`main` 检出目录中使用 Python 3.11+、GnuPG 2.4 和支持
`gh attestation verify` 的新版 GitHub CLI。

```sh
version=v24.24.0
arch=arm64
archive="node-${version}-linux-${arch}.tar.xz"
gh release download "node-${version}" --repo zackzergzeng/node-static-build-service \
  --pattern "$archive*" --dir downloads
python3 .github/scripts/sign-node.py verify "downloads/$archive"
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

ARM64 包及后续双架构构建还会为压缩包本身生成 GitHub 构建证明。
沿用上面的 `archive` 变量，执行以下命令核对发布工作流身份和压缩包摘要。

```sh
repo=zackzergzeng/node-static-build-service
gh attestation verify "downloads/$archive" --repo "$repo" \
  --cert-identity "https://github.com/$repo/.github/workflows/publish-node.yml@refs/heads/main" \
  --source-ref refs/heads/main --deny-self-hosted-runners
```

v22.24.0、v24.24.0、v26.15.0 的首发 x64 包构建时尚未启用压缩包证明，
请用上面的六文件验签命令验证这些原件。

## GitHub 托管构建

工作流合入公开仓库默认分支后，GitHub Actions 每天 UTC 04:15（北京时间 12:15）
检查 Node.js 22、24、26。每次推送到 `main` 的改动包含
`.github/workflows/build-node.yml` 时也会启动检查，包括引入该工作流的首次合并。
工作流从 Node.js 发行索引为每个主版本选择最新稳定源码，
分别检查 Linux x64 和 ARM64，只编译缺少的架构，发布到同一个 `node-vX.Y.Z` Release。已发布且校验完整的包
会跳过。定时任务跟踪各主版本的最新版本，不回填历史补丁版本。

同一公开仓库内的 PR 如果改到了镜像、构建脚本或托管构建工作流，会为两种架构
完整编译固定版本 `v26.13.1`。编译作业只有仓库读权限，解压并验证成品后上传
Actions artifact，发布作业会跳过。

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
Actions artifact 保留 1 天；正式发布的文件可在对应版本的 Release 下载。

每个版本的每种架构有独立的编译作业，超时为 300 分钟，只有仓库读权限。
[发布工作流](.github/workflows/publish-node.yml)按顺序向同一标签上传两种架构的包，
为每个验收通过的包独立签名并生成构建证明。私有仓库跳过版本查询、编译与发布。

### 如何获取构建

**不要**用仓库的 "Latest" Release 或
`/repos/{owner}/{repo}/releases/latest` 来下载这些二进制。"Latest" 留给
像 `0.1.0` 这样的项目版本。

下载已知的 Node 版本：

```sh
# 浏览器或 curl：
# https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v24.24.0
# https://github.com/zackzergzeng/node-static-build-service/releases/download/node-v24.24.0/node-v24.24.0-linux-x64.tar.xz

gh release download node-v24.24.0 \
  --repo zackzergzeng/node-static-build-service \
  --pattern 'node-v24.24.0-linux-x64.tar.xz*'
```

要查看已经发布的 Node 构建，打开仓库的 Releases 页面，或列出以 `node-v`
开头的标签：

```sh
gh release list --repo zackzergzeng/node-static-build-service
curl -fsSL https://api.github.com/repos/zackzergzeng/node-static-build-service/releases \
  | jq -r '.[] | select(.tag_name | startswith("node-v")) | .tag_name'
```

### 托管签名与补签

编译作业在上传前将已通过烟测的压缩包 SHA-256 记入作业摘要。发布后，签名作业
用该摘要核对线上原件，签名后清理临时私钥。
工作流验签并确认证明有效后才上传三个签名相关文件。Release 刚出现时签名可能
仍在执行。若签名失败，请重跑失败作业。每日检查发现签名、公钥或证明缺失时会告警。

如果只缺校验文件或 manifest，发布作业会核验远端原件并补齐元数据，无需编译。
若签名仍不完整且没有原始验收包，修复作业会提示手动补签。重新构建得到的不同摘要
不能用于批准原包签名。

补签历史版本时，维护者可在 **Actions → Sign static Node.js** 选择 `main`，
填写精确版本号、架构和已验收构建记录中的压缩包 SHA-256（小写）。不要只凭待签名下载包
自身提供的摘要批准签名。重试会核验并复用已有签名，补齐缺失的证明或公钥，发现
冲突立即停止。补签和元数据修复都不会为旧包生成新的构建证明。

### 自托管构建的可选签名

将专用的 `GNUPGHOME` 目录放在仓库之外，权限设为 `700`，以可写方式挂载到容器中。
GPG 代理需要在该目录中创建套接字和锁文件。
将 `SIGN_KEY_ID` 设为可非交互签名的密钥完整指纹。
主密钥指纹允许使用其签名子密钥。要限定某把子密钥，在该子密钥指纹后加 `!`。
新生成或缓存的 `*.tar.xz.asc` 都要核对签名者和压缩包。密钥不可用或验签失败时
停止上传。若目录中已有 `.asc`，发布时也需要配置 `SIGN_KEY_ID`。
签名或上传失败会返回非零退出码，保留本地产物。

## CentOS 7 与较老的 Docker

Alpine 3.14 及以后会用到 `faccessat2`。Docker 20.10 之前的版本（包括 CentOS 7
自带的 docker 1.13）默认 seccomp 策略会拦截它，表现为 `make`、`[ -x ]` 等报
`Operation not permitted`。推荐从 Docker 官方源安装 docker-ce 20.10 或更新版本；
或者 `docker run` 时加 `--security-opt seccomp=unconfined`。Dockerfile 没有使用
`--platform`、多阶段构建、BuildKit 等新特性，老版本 docker 也能构建镜像。

## 查看测试和发布结果

按提交查验对应的记录：

- **CI** 运行 ShellCheck、Hadolint、构建选项、签名和发布恢复的离线测试。镜像作业构建 Dockerfile 并启动容器执行 `--help`。[CI 运行记录](https://github.com/zackzergzeng/node-static-build-service/actions/workflows/ci.yml)
- **Build static Node.js** 按 Node 版本和架构列出编译作业。打开作业可查看压缩包解压后的运行结果和 Actions artifact。[构建记录](https://github.com/zackzergzeng/node-static-build-service/actions/workflows/build-node.yml)
- **Releases** 列出实际发布的版本及其压缩包、校验文件和 manifest。[发布文件](https://github.com/zackzergzeng/node-static-build-service/releases)

## 许可证

本仓库中的脚本、Dockerfile 和文档使用 MIT License，见 [LICENSE](LICENSE)。

源码树提供构建服务，Release 压缩包包含 Node.js、npm 和上游许可声明。若你分发本工具编出的
静态 `node`，或公开发布预构建的服务镜像，需要自行遵守相应上游许可证。每个
产物包已包含 Node.js 的 `LICENSE` 和一份 `NOTICE`（开启 npm 时还有
`LICENSE.npm`）。更完整的说明见英文 README 的 License 一节。
