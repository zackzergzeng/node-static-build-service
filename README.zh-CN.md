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

同一版本只编一次。想重编就删掉对应的 `output/node-…` 目录。编译失败不会留下半成品，
看 `data/logs/` 下的日志排查，修好后再手动触发一次。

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

## 产物

宿主机数据目录（例如 `./data` 或 `/opt/node-static-build`）下：

```
output/node-v24.22.3-linux-x64/bin/node
output/node-v24.22.3-linux-x64/bin/npm      # 指向随包的 npm
output/node-v24.22.3-linux-x64/bin/npx
output/node-v24.22.3-linux-x64/lib/node_modules/npm/
output/node-v24.22.3-linux-x64/LICENSE
output/node-v24.22.3-linux-x64/LICENSE.npm
output/node-v24.22.3-linux-x64/NOTICE
output/node-v24.22.3-linux-x64.tar.xz
output/node-v24.22.3-linux-x64.tar.xz.sha256
output/node-v24.22.3-linux-x64.tar.xz.asc   # 仅在设置了 SIGN_KEY_ID 时生成
logs/check-and-build.log
logs/build-node-v24.22.3-linux-x64.log
work/
```

默认包名就是 `node-vX.Y.Z-linux-x64.tar.xz`（arm 为 `linux-arm64`），内容是
静态 `node` 加上这份 Node 自带的 npm 和 npx。`WITHOUT_NPM=1`（或原来的
`WITH_NPM=0`）或 `WITHOUT_COREPACK=1` 会写成同名的 `-local` 目录，只留在本机，不会当作
规范 Release 资产上传。旧的本地目录如果叫这个规范名、但里面没有 npm、npx
和许可证文件，会被拒绝。删掉那个目录再编。不会拿它冒充完整包。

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

## 分发产物

成品可以发布到本仓库的 [GitHub Releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)，
不必自建对象存储。

设置 `PUBLISH_GITHUB_REPO` 为 `owner/repo`，并把令牌放到 `GH_TOKEN`（或
`GITHUB_TOKEN`）里。使用[细粒度个人访问令牌](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token)，
对该仓库授予 **Contents: Read and write**。不要把令牌提交进仓库。

打包成功后，脚本如有需要会创建一个名为 `node-v<version>` 的 Release（例如
`node-v24.22.3`），再上传 `.tar.xz`、`.sha256` 以及（如已签名）`.asc`。
x64 和 arm64 构建机会把各自的产物追加到同一个 Release。已存在的同名资产
会被跳过，不会覆盖（调用 `gh release upload` 时不加 `--clobber`）。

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
说明，同时记录本次构建使用的 Alpine 和 OpenSSL 版本。

### 校验下载

```sh
sha256sum -c node-v24.22.3-linux-x64.tar.xz.sha256   # macOS 用 shasum -a 256 -c

# 如果发布了 GPG 分离签名（SIGN_KEY_ID），先导入你在仓库里公开的公钥，再：
gpg --verify node-v24.22.3-linux-x64.tar.xz.asc node-v24.22.3-linux-x64.tar.xz
```

请把公钥放在同一个仓库（例如 README 或 Release 说明）里，方便使用者验签。

## GitHub 托管构建（手动，休眠）

`.github/workflows/build-node.yml` 是给将来**公开**仓库准备的手动工作流。
它还没有被执行过，没有可以引用的编译或发布时间。

唯一的触发方式是 `workflow_dispatch`。push、pull request 和定时任务都不会
启动它。把仓库改成公开也不会启动它。仓库公开之后，需要手动运行：
**Actions → Build static Node.js → Run workflow**。

仓库仍是私有（`repository.private` 为 true）时，手动运行会跳过版本解析、
编译和发布。plan 作业仍会启动，只为了在日志里写明跳过原因；编译和发布作业
不会启动。按 GitHub 文档，公开仓库使用标准托管 runner 不收费，私有仓库会计入
账户的 Actions 分钟数。跳过编译和发布的是这个私有仓库守卫，不是另一套计费开关。

输入 `major` 默认是 `all`。运行时读取
<https://nodejs.org/dist/index.json>，按与 `check-and-build.sh` 相同的规则
（`v主版本.次版本.修订号`，且文件列表包含 `src`）为 22、24、26 各选最新稳定
源码版本。选中的完整版本号会通过已有的 `NODE_VERSION` 固定在这一次运行里。
想先试一条线，把 `major` 选成 `22`、`24` 或 `26`。某个主版本还没有稳定源码时，
这一条会被跳过。GitHub 上这条工作流只编规范的完整包，没有精简包选项。
Release 上如果已经有同名 tar，并且有对得上的 `.sha256` 和
`distribution=full` 的 `.manifest.json`，就不会重编。只有旧 tar、没有这份
清单时，运行失败，资产留在原地，不会覆盖。需要自行删掉该资产后再跑。

构建使用 `ubuntu-latest`（Linux x64）和本仓库的 Alpine 镜像。编译作业只有
仓库读权限，容器里没有 `GH_TOKEN` 或 `GITHUB_TOKEN`。上游签名和 SHA-256
校验、静态链接检查、`LICENSE` / `NOTICE` 打包仍由 `check-and-build.sh` 完成。
发布作业的权限是 `contents: write`，使用本次运行自带的 `GITHUB_TOKEN`。
不需要个人访问令牌，也不新增签名密钥。只有构建已经产出 `.tar.xz.asc` 时才会一并上传。

Release 标签形如 `node-v24.11.1`，与项目自身的 `0.1.0` 这类标签分开，创建时带
`--latest=false`。调用 `gh release upload` 时不加 `--clobber`，已有同名资产
（包括此前只上传了一部分的情况）不会被覆盖。每个编译作业的超时是 300 分钟，
低于托管 runner 的 6 小时上限。三个主版本是独立作业，不共用这一次超时。
`.tar.xz` 和 `.sha256` 以保留 1 天的 Actions artifact 交给发布作业。对外下载
以 GitHub Release 为准。

`tests/offline-build-workflow.sh` 用本地夹具检查这些判断。它不编译 Node.js，
不访问 GitHub，也不创建 Release。

### 如何获取构建

**不要**用仓库的 "Latest" Release 或
`/repos/{owner}/{repo}/releases/latest` 来下载这些二进制。"Latest" 留给
像 `0.1.0` 这样的项目版本。

下载已知的 Node 版本：

```sh
# 浏览器或 curl：
# https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v24.22.3
# https://github.com/zackzergzeng/node-static-build-service/releases/download/node-v24.22.3/node-v24.22.3-linux-x64.tar.xz

gh release download node-v24.22.3 \
  --repo zackzergzeng/node-static-build-service \
  --pattern 'node-v24.22.3-linux-x64.tar.xz*'
```

要查看已经发布的 Node 构建，打开仓库的 Releases 页面，或列出以 `node-v`
开头的标签：

```sh
gh release list --repo zackzergzeng/node-static-build-service
curl -fsSL https://api.github.com/repos/zackzergzeng/node-static-build-service/releases \
  | jq -r '.[] | select(.tag_name | startswith("node-v")) | .tag_name'
```

### 可选签名

设置了 `SIGN_KEY_ID`，并且 `GNUPGHOME` 里能用到对应私钥（只读挂载密钥环，
目录权限 700）时，脚本会生成分离的 ASCII 签名 `*.tar.xz.asc`。密钥需要能
在非交互环境下签名（无密码，或已经预热过的 gpg-agent）。签名或发布失败
都不会删除本地产物。

## CentOS 7 与较老的 Docker

Alpine 3.14 及以后会用到 `faccessat2`。Docker 20.10 之前的版本（包括 CentOS 7
自带的 docker 1.13）默认 seccomp 策略会拦截它，表现为 `make`、`[ -x ]` 等报
`Operation not permitted`。推荐从 Docker 官方源安装 docker-ce 20.10 或更新版本；
或者 `docker run` 时加 `--security-opt seccomp=unconfined`。Dockerfile 没有使用
`--platform`、多阶段构建、BuildKit 等新特性，老版本 docker 也能构建镜像。

## 测试情况

这是一份尚未正式发布的公开草稿。

**已覆盖**（在 bubblewrap 拉起的 Alpine rootfs 里，不是真实 Docker 守护进程）：
`--check`、GPG 验签、`configure` 及开始编译、失败清理、拒绝动态链接的二进制。

**离线已覆盖**（不编译 Node.js）：`tests/offline-build-workflow.sh` 检查版本固定、
私有仓库守卫、缺失 Release 的判断、规范资产名、Corepack 的 configure 参数，
以及 `build-node.yml` 的结构。

**尚未测试：** `.github/workflows/build-node.yml` 编规范完整包的真实运行
（没有测量过完整编译或发布）、真实的 `docker build` / `docker run`、完整编译、arm64、
`OPENSSL_VERSION`、`WITH_NPM=0` 的本地包、真实 webhook、GitHub Release 发布、
`SIGN_KEY_ID` 签名，以及在完整编译产物中打包 `LICENSE` / `NOTICE`。

本仓库的 CI 只跑 ShellCheck、Hadolint 和一次 `docker build` 冒烟（验证镜像能构建、
`--help` 能运行），**不会**完整编译 Node.js。

## 许可证

本仓库中的脚本、Dockerfile 和文档使用 MIT License，见 [LICENSE](LICENSE)。

本项目本身不分发 Node.js、OpenSSL、npm 或 Alpine 软件包。若你分发本工具编出的
静态 `node`，或公开发布预构建的服务镜像，需要自行遵守相应上游许可证。每个
产物包已包含 Node.js 的 `LICENSE` 和一份 `NOTICE`（开启 npm 时还有
`LICENSE.npm`）。更完整的说明见英文 README 的 License 一节。
