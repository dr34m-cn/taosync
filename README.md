<p align="center">
  <a href="./README_EN.md">English</a> | <strong>简体中文</strong>
</p>

<div align="center">
  <a href="https://github.com/dr34m-cn/taosync">
    <img height="64" alt="TaoSync" src="./taosync-logo.svg"/>
  </a>
  <p><em>TaoSync 是一个支持内置存储引擎与 OpenList/AList v3+ 的自动化同步工具。</em></p>
  <p><strong><a href="https://demo.20240303.xyz/" target="_blank" rel="noopener noreferrer">🚀 在线演示网站</a></strong></p>
  <div>
    <a href="https://github.com/dr34m-cn/taosync/blob/main/LICENSE">
      <img src="https://img.shields.io/github/license/dr34m-cn/taosync" alt="License" />
    </a>
    <a href="https://github.com/dr34m-cn/taosync/actions/workflows/build.yml">
      <img src="https://img.shields.io/github/actions/workflow/status/dr34m-cn/taosync/build.yml?branch=main" alt="Build status" />
    </a>
    <a href="https://www.python.org/">
      <img src="https://img.shields.io/badge/backend-python-326c9c.svg" alt="Python" />
    </a>
    <a href="https://vuejs.org/">
      <img src="https://img.shields.io/badge/frontend-vue-42b883.svg" alt="Vue" />
    </a>
    <a href="https://github.com/dr34m-cn/taosync/releases">
      <img src="https://img.shields.io/github/release/dr34m-cn/taosync" alt="latest version" />
    </a>
    <a href="https://github.com/dr34m-cn/taosync/releases">
      <img src="https://img.shields.io/github/downloads/dr34m-cn/taosync/total?color=%239F7AEA&logo=github" alt="Downloads" />
    </a>
    <a href="https://hub.docker.com/r/dr34m/tao-sync">
      <img src="https://img.shields.io/docker/pulls/dr34m/tao-sync?color=%2348BB78&logo=docker&label=pulls" alt="DockerHub" />
    </a>
  </div>
</div>

---

桃桃是我女儿的乳名。

本程序开发之初，主要是为了保存桃桃成长的照片，故名`taoSync`

**如果好用，请Star！非常感谢！**  [GitHub](https://github.com/dr34m-cn/taosync) [CNB](https://cnb.cool/dr34m/taosync) [DockerHub](https://hub.docker.com/r/dr34m/tao-sync)

## 须知

> [!CAUTION]
> **Android 端升级提示**：由于 Android 端环境特殊性以及本程序早期安卓端的设计缺陷，**v0.5.2 之前的 Android 版本在更新后会丢失 TaoSync 的配置数据**（从 v0.5.2 起已修复，后续版本可直接覆盖升级保留数据）。升级前请先做好备份；由于 Android 端存储隔离的特殊性，目前暂无便捷的自动备份方式，建议提前手动记录重要配置（如加密目录密钥、作业与存储设置等）。
>
> **请放心，更新不会影响或丢失你的网盘文件与本地文件**，仅会丢失 TaoSync 自身的配置数据。**Windows、macOS、Linux、Docker 等其他平台完全不受影响，可放心更新。**

> [!IMPORTANT]
> TaoSync 同时支持内置存储引擎与外部引擎：内置 TaoSync 引擎可直接连接本地目录、SMB、FTP、SFTP、阿里云盘、对象存储（S3）、WebDAV 及加密目录，无需额外依赖；如需使用更多网盘或存储驱动，也可另行部署 [OpenList](https://docs.oplist.org/) / [AList](https://github.com/alist-org/alist) 并添加为外部引擎。

> [!WARNING]
> **警告！不要在外网暴露本系统，否则后果自负！**
>
> 如确需远程访问，请使用强密码，并在系统设置或反向代理中启用 HTTPS。

## 用途举例

#### 1. 同步备份

把本地文件备份到多个网盘或FTP之类的存储，或者在多个网盘之间同步文件等；

可以定时扫描指定目录。仅新增模式会补齐目标缺少的文件、更新检测到变化的文件，并保留目标端多余内容。全同步还会按照排除和文件大小过滤规则清理目标端多余内容。

#### 2. 定时下载

可以设置一次性任务（`cron`方式设置年月日时分秒，将在指定时间执行一次），可在闲时自动从特定网盘下载文件到本地

## 特性

### 核心同步与存储

* **双引擎多存储**：内置 TaoSync 引擎支持本地目录、SMB、FTP、SFTP、阿里云盘、对象存储（S3）、WebDAV 及加密目录，也可管理外部 `OpenList/AList` 引擎
* **三种同步模式与断点续传**：支持仅新增、全同步、移动三种模式；源目录模式通过快照减少目标扫描，逐文件保存完成进度，中止或重启后可继续同步
* **精细过滤与并发控制**：支持目录/文件排除规则、文件最小/最大体积过滤，以及可配置的并行复制数（按目标存储目录或外部引擎共享额度）

### 任务调度与可视化

* **灵活定时与作业联动**：支持按间隔、`cron`、手动或 API 触发；作业编辑页内置可视化 Cron 定时生成器（常用预设、分字段配置、起止生效时间与未来最多 10 次执行时间实时预览），展开 Cron 作业即可按服务器时区查看下次及未来执行时间；通过交互式「作业关联」关系图可查看并编排上下游链路，在作业完成或全部成功后立即或延迟触发后续作业
* **分组管理与便捷操作**：适配 PC 与移动端界面；作业列表展示上次结果与传输量，支持作业分组（新建/重命名/删除、按组筛选、搜索与批量分配）、空闲时直接编辑已启用作业，桌面端支持按当前分组批量操作
* **实时进度与失败项重试**：实时可视化单文件与总体进度、同步速度、当前文件及预估时间；任务历史统计耗时与复制/移动/删除/失败的数量及大小，支持单独或一键重试全部失败文件（跳过目录扫描、保留原始失败记录，且不重复触发通知或作业关联）
* **多渠道通知**：支持钉钉群机器人、Server酱、企业微信应用消息、Lark 群机器人、Bark、pushPlus、PushDeer 及自定义通知；各渠道可设「仅失败通知」和接收方备注，高级自定义通知支持请求头、请求体及 `$title`、`$content` 变量

### 全平台部署与安全稳定

* **全平台覆盖与透明构建**：开源免费，通过 [GitHub Actions](https://docs.github.com/zh/actions) 自动构建发布，过程公开透明，无投毒风险；支持 Docker（Docker Hub 官方镜像与 CNB 国内加速多架构镜像）及多平台原生安装包，删掉即可干净卸载，无残留或系统依赖
  * **Windows**：`windows-amd64-desktop` / `windows-amd64`、`windows-arm64-desktop` / `windows-arm64`（推荐桌面版，内置图形化控制台、系统托盘与开机自启）
  * **macOS**：`darwin-arm64` / `darwin-amd64`
  * **Linux**：`linux-amd64` / `arm64` / `386` / `arm-v7` / `arm-v6` / `s390x` / `ppc64le`
  * **OpenWrt**：`openwrt-amd64` / `arm64` / `arm-v7` / `arm-v6` / `386`（提供 LuCI 管理界面与官方 `opkg` 软件源）
  * **Android**：通用安装包
* **安全与稳定可控**：数据库内的登录密码以 PBKDF2 加盐散列保存并支持重置（如通过配置文件或环境变量设置初始密码，请妥善保护相关配置）；完善的错误处理与错误日志记录（可能出错，但永不崩溃——我猜的），可配置任务记录与日志保留天数，让存储占用保持可控

## 使用方法

### 先启动

<details>
<summary><strong>可执行程序</strong></summary>

前往[Release](https://github.com/dr34m-cn/taosync/releases)下载对应平台的可执行程序，直接执行。Windows 桌面用户推荐下载带 `-desktop` 后缀的桌面版，自带图形化控制台，支持开机自启、系统托盘常驻、可视化修改配置与实时查看日志。

</details>

<details>
<summary><strong>Docker</strong></summary>

Docker Hub 官方镜像：

```sh
docker run -d --restart=always -p 8023:8023 -v /opt/data:/app/data --name=taoSync dr34m/tao-sync:latest
```

国内加速镜像（CNB 制品库，同步发布多架构镜像）：

```sh
docker run -d --restart=always -p 8023:8023 -v /opt/data:/app/data --name=taoSync docker.cnb.cool/dr34m/taosync:latest
```

> [!NOTE]
> **注意镜像名称的小横杠差异**：Docker Hub 镜像为 `dr34m/tao-sync`（**带小横杠 `-`**），CNB 国内加速镜像为 `docker.cnb.cool/dr34m/taosync`（**不带小横杠**），拉取镜像或修改 Compose 配置时请勿写错。

或使用 docker-compose（国内用户可将 `image` 替换为 `docker.cnb.cool/dr34m/taosync:latest`，注意没有小横杠）：

```yaml
version: '3.8'

services:
  tao-sync:
    image: dr34m/tao-sync:latest
    container_name: taoSync
    restart: always
    ports:
      - "8023:8023"
    volumes:
      - /opt/data:/app/data
```

把其中`/opt/data`替换为你实际的目录，在部分NAS(如绿联NAS)中，可以使用相对目录，如`./config:/app/data`

使用内置引擎同步宿主机文件时，还需挂载对应目录，例如增加 `-v /mnt/photos:/storage/photos`，再在 TaoSync 中选择容器内的 `/storage/photos`；Compose 中可在 `volumes` 下增加同样的路径映射。

</details>

<details>
<summary><strong>与 OpenList 一起部署的 Docker Compose</strong></summary>

使用以下 Compose 配置可以同时启动 TaoSync 和 OpenList（国内用户可将 TaoSync 的 `image` 替换为 `docker.cnb.cool/dr34m/taosync:latest`，注意 `taosync` 不带小横杠）：

```yaml
services:
  openlist:
    image: openlistteam/openlist:latest
    container_name: openlist
    user: "0:0"
    restart: unless-stopped
    ports:
      - "5244:5244"
    environment:
      UMASK: "022"
      TZ: Asia/Shanghai
    volumes:
      - ./openlist-data:/opt/openlist/data

  tao-sync:
    image: dr34m/tao-sync:latest
    container_name: taoSync
    restart: unless-stopped
    depends_on:
      - openlist
    ports:
      - "8023:8023"
    volumes:
      - ./taosync-data:/app/data
```

启动后，可通过 `http://127.0.0.1:5244` 访问 OpenList，通过 `http://127.0.0.1:8023` 访问 TaoSync。在 TaoSync 中添加引擎时，OpenList 地址应填写 `http://openlist:5244`；Compose 网络内可以直接使用服务名作为主机名。

当前 OpenList 镜像已不再使用 `PUID` 和 `PGID` 环境变量。此示例使用 `user: "0:0"` 以获得较广泛的兼容性；如需按最小权限运行，请将其替换为用于运行 OpenList 的宿主机 UID/GID，并确保该用户对 `./openlist-data` 具有写权限。详情请参阅 [OpenList Docker 文档](https://doc.oplist.org/guide/installation/docker)。

</details>

<details>
<summary><strong>OpenWrt（opkg 软件包 / LuCI，24.10 及以前）</strong></summary>

支持 OpenWrt 24.10 及以前使用 `opkg` 的版本。软件包内置独立运行时与时区数据，无需额外系统依赖。

先在 OpenWrt 后台「状态 → 概览」确认设备架构（常见对应关系：`x86_64` 软路由选 `amd64`；树莓派 3/4/5、NanoPi 等 64 位 ARM 选 `arm64`；32 位 ARMv7 选 `arm-v7`；32 位 ARMv6 选 `arm-v6`；32 位 x86 选 `386`；也可通过 SSH 运行 `opkg print-architecture` 查看精确架构名）。

#### 方式一：通过官方 opkg 软件源安装（推荐）

配置官方软件源后，无需手动挑包，后续也可直接在 LuCI 软件包页面更新升级：

1. **在 LuCI 添加软件源**：进入「系统 → 软件包 → 配置 opkg…」，在 `/etc/opkg/customfeeds.conf` 末尾添加下面一行并保存（将 `<arch>` 替换为 `amd64` / `arm64` / `arm-v7` / `arm-v6` / `386`；如需尝鲜版可将 `stable` 改为 `dev`）：
   - 国内镜像（阿里云 ESA）：
     ```text
     src/gz taosync https://tao-release.dr34m.cn/taosync-release/openwrt/stable/<arch>
     ```
   - 国际镜像（Cloudflare R2）：
     ```text
     src/gz taosync https://cdn.20240303.xyz/taosync-release/openwrt/stable/<arch>
     ```
2. **首次导入软件源公钥**（LuCI 页面暂不支持导入公钥，需通过 SSH 或「系统 → TTYD 终端」执行一次）：
   ```sh
   # 国内镜像（阿里云 ESA）；国际网络可将域名替换为 https://cdn.20240303.xyz
   (trap 'rm -f /tmp/taosync.pub' EXIT; wget -O /tmp/taosync.pub 'https://tao-release.dr34m.cn/taosync-release/openwrt/taosync.pub' && opkg-key add /tmp/taosync.pub)
   ```
3. **在 LuCI 页面安装**：回到「系统 → 软件包」，点击「更新列表…」，更新完成后搜索 `taosync`，依次安装 `taosync`（会自动安装匹配的架构依赖）、`luci-app-taosync` 和 `luci-i18n-taosync-zh-cn`。

<details>
<summary>使用 SSH 命令行一键配置软件源并安装</summary>

```sh
ARCH=amd64  # 按设备架构改为 amd64 / arm64 / arm-v7 / arm-v6 / 386
# 国内默认阿里云 ESA；国际网络可将域名替换为 https://cdn.20240303.xyz
BASE_URL="https://tao-release.dr34m.cn/taosync-release/openwrt"

# 1. 导入软件源公钥
(trap 'rm -f /tmp/taosync.pub' EXIT; wget -O /tmp/taosync.pub "$BASE_URL/taosync.pub" && opkg-key add /tmp/taosync.pub)

# 2. 写入软件源（如需尝鲜版可将 stable 改为 dev）
mkdir -p /etc/opkg &&
([ ! -f /etc/opkg/customfeeds.conf ] || sed -i '/^[[:space:]]*src\/gz[[:space:]]\{1,\}taosync[[:space:]]/d' /etc/opkg/customfeeds.conf) &&
{ [ ! -s /etc/opkg/customfeeds.conf ] || [ -z "$(tail -c 1 /etc/opkg/customfeeds.conf)" ] || printf '\n'; printf 'src/gz taosync %s/stable/%s\n' "$BASE_URL" "$ARCH"; } >> /etc/opkg/customfeeds.conf

# 3. 更新列表并安装（不需要中文界面可省略 luci-i18n-taosync-zh-cn）
opkg update && opkg install taosync luci-app-taosync luci-i18n-taosync-zh-cn
```

</details>

#### 方式二：在 LuCI 页面上传离线包安装

1. 前往 [GitHub Releases](https://github.com/dr34m-cn/taosync/releases) 或 [CNB Releases](https://cnb.cool/dr34m/taosync/-/releases) 下载对应架构的 `taoSync-<version>-openwrt-<arch>.tar.gz`，在电脑上解压得到若干 `.ipk` 文件。
2. 打开 OpenWrt 后台，进入「系统 → 软件包」，点击「上传软件包…」，**按以下顺序逐个上传并安装**：
   1. `taosync-abi-*`：若解压目录内包含多个 `taosync-abi-<arch>_1_<架构>.ipk`，选择后缀与设备架构匹配的那一个安装（选错时系统会安全拦截，换另一个即可）。
   2. `taosync_*.ipk`（主程序）
   3. `luci-app-taosync_*.ipk`（LuCI 管理界面）
   4. `luci-i18n-taosync-zh-cn_*.ipk`（简体中文语言包，可选）
3. 安装完成后刷新浏览器页面，即可在菜单「服务 → TaoSync」中配置并启动。

<details>
<summary>使用 SSH 命令行安装离线包</summary>

将 `taoSync-<version>-openwrt-<arch>.tar.gz` 上传至设备后通过 SSH 执行：

```sh
ARCH=amd64  # 按设备架构改为 amd64 / arm64 / arm-v7 / arm-v6 / 386
ARCHIVE="taoSync-<version>-openwrt-${ARCH}.tar.gz"

dir="$(mktemp -d /tmp/taosync-install.XXXXXX)" && (
  trap 'rm -rf "$dir"' EXIT
  tar -xzf "$ARCHIVE" -C "$dir" &&
  set -- "$dir"/taosync-abi-"$ARCH"_1_*.ipk &&
  if [ -f "$1" ]; then
    abi=""
    for cpu in $(opkg print-architecture | awk '$1 == "arch" && $2 != "all" && $2 != "noarch" {print $3, $2}' | sort -nr | awk '{print $2}'); do
      [ -f "$dir/taosync-abi-${ARCH}_1_$cpu.ipk" ] && abi="$dir/taosync-abi-${ARCH}_1_$cpu.ipk" && break
    done
    [ -n "$abi" ] || { echo "No matching taosync-abi-${ARCH} package found" >&2; exit 1; }
    opkg install "$abi" || exit 1
  fi &&
  opkg install "$dir"/taosync_*.ipk "$dir"/luci-app-taosync_*.ipk "$dir"/luci-i18n-taosync-zh-cn_*.ipk
)
```

</details>

#### 启动与管理

安装后服务默认未启用。打开 LuCI 的「服务 → TaoSync」：

1. 按需修改端口与数据目录（默认 `/etc/taosync`，**建议改到外置存储如 `/mnt/sda1/taosync` 以保护路由器闪存**）。
2. 勾选「启用」并点击「保存并应用」即可启动服务。
3. 启动后可直接在该页面打开 Web 界面，也可随时重置管理员密码或查看运行日志。

<details>
<summary>使用 SSH 命令行启动</summary>

```sh
uci set taosync.main.enabled='1'
uci commit taosync
/etc/init.d/taosync restart
```

</details>

</details>

### 再使用

启动后访问 `http://127.0.0.1:8023`：

* **默认账号与初始密码**：默认用户名为 `admin`。若初始密码配置为 `RANDOM`，请在日志中查看随机密码（Windows 桌面版会直接在控制台概览页展示）；若手动配置了密码，直接使用该值登录。
* **记住密码**：登录页可勾选「记住密码」，仅在当前浏览器本地保存并自动回填账号密码（取消勾选、修改或重置密码时自动清除）。
* **修改与重置密码**：登录后请立即在用户菜单修改密码（也可修改用户名）。忘记密码可在登录页凭 `data/secret.key` 重置；Windows 桌面版、Android 客户端和 OpenWrt LuCI 界面也支持直接本地重置。

> [!NOTE]
> 如果日志中没有看到初始密码，可查看程序同级目录下的 `data/log/sys_xxx.log`（通常位于第一行）。

**基本配置流程：**

1. 在「引擎管理」中选择内置 TaoSync 引擎并在「目录管理」添加存储目录，或添加外部 OpenList/AList 引擎。
2. 在「作业管理」创建同步作业。源目录与所有目标须属于同一引擎，且各路径不能相同或互相包含（旧作业若存在目标重叠，需先调整才能执行或重试）。
3. 源或目标目录选择器支持直接新建子目录（引擎根目录除外）。如需在目标端保留源目录名，请在目标端新建并选中同名目录。

### 内置存储与并发设置

* **本地目录**：选择 TaoSync 进程可访问的路径；程序目录与运行数据目录受保护。
* **SMB / FTP / SFTP**：均支持通过目录选择器浏览并选择根目录。SMB 额外支持设备发现、共享选择或手动填写；SFTP 支持密码和密钥认证。
* **阿里云盘**：
  * 授权方式：默认通过公共授权服务扫码登录，也可使用 **[自建授权服务](./apiServer/README.md)（更推荐，安全性更高）** 或自行配置应用凭据。
  * 功能支持：支持目录选择、选择器内新建子目录、云端重命名和移动。
  * 哈希秒传：开启后可自定义文件大小门槛与单位（`KB` / `MB` / `GB`，默认 `10 MB`，设为 `0` 时所有非空文件均可尝试；阿里云盘之间同步开启秒传时不受该门槛限制）。任务详情可筛选秒传成功项，任务历史单列其数量和大小。
* **对象存储（S3）**：
  * 覆盖范围：阿里云 OSS、腾讯云 COS、华为云 OBS、百度智能云 BOS、七牛云 Kodo、AWS S3、Google Cloud Storage (GCP)、Oracle Cloud (OCI)、IBM Cloud Object Storage、Cloudflare R2、Backblaze B2、MinIO 及其他 S3 兼容存储。
  * 功能支持：按服务商预设默认项并提供中英文接入说明，支持一键连接测试、桶内目录在线浏览与新建子目录、大文件分片上传、同桶服务端复制及挂载加密目录。
* **WebDAV**：
  * 覆盖范围：标准 RFC 4918 WebDAV，内置通用 / 自建、坚果云、Nextcloud、ownCloud、群晖 Synology、AList / OpenList、Koofr 与 InfiniCLOUD 八种常用服务商预设及中英文接入说明。
  * 认证与 TLS：支持匿名访问、HTTP Basic 与 Digest 认证，并提供「校验 TLS 证书」开关（默认开启，连接局域网或 NAS 的自签名 HTTPS 证书时可按目录单独关闭）。
  * 功能支持：支持一键连接测试、远端目录在线浏览与新建子目录、同挂载服务端 `COPY`（不支持时自动回退流式传输）及挂载加密目录。
* **扫描缓存**：每个内置挂载目录默认缓存 30 天（`0` 关闭并立即清除，`-1` 永不过期），可跨作业和重启复用以减少远程列举请求。定期完整比对与全同步清理目标多余文件前仍会实时核对存储；外部直接修改需待缓存过期、关闭缓存或重新扫描后生效。
* **并行复制数**：默认 `5`（范围 `1～100`）。内置引擎在目录管理中按目标存储目录设置，外部 OpenList/AList 在引擎设置中配置；多个作业共享对应额度。

### 加密备份与恢复

* **加密备份**：在内置引擎的「目录管理」添加「加密目录」，选择已有存储上的专用备份目录（可在目录选择器中直接新建子目录），设置密钥并选择是否加密目录名；保存后将其选为作业目标。写入的文件内容和文件名会加密，已有明文文件不会自动转换。
* **明文恢复**：将同一加密目录选为作业源、普通目录选为目标，同步即可恢复原文件名与明文内容。

> [!CAUTION]
> **请单独备份加密密钥！** 密钥与 TaoSync 数据库同时丢失时，备份将无法解密。保存后密钥、底层路径和目录名加密选项会锁定。迁移底层备份时，请复制整个目录，包括长文件名和长目录名配套的名称记录。

### 同步行为

* **源目录模式与增量快照**：首次运行完整比对目标，此后通过源快照判断变化，并默认每 15 天在作业执行时重新完整比对。变化检测依赖存储提供的哈希、修改时间等元数据，不保证识别元数据未变化的同大小文件修改。每个文件在所有目标完成后保存进度，失败文件在后续执行中继续重试。
* **同名文件比对**：若源与目标双方已提供可信、同算法的整文件哈希（如内置阿里云盘的 SHA-1），会据此识别等长文件差异；否则仅按大小判断，不额外读取文件计算哈希。OpenList/AList 的哈希仅用于识别同一源路径的变化，避免因不同存储返回不同哈希而反复同步。
* **保留目标端手动删除**：使用「仅新增 + 源目录模式」，首次同步完成后将完整比对周期设为 `0` 即可避免补传。此行为仅适用于源文件未变化的情况；源文件变化或修改作业导致快照重建时仍会触发同步或重新比对。
* **移动模式安全校验**：删除每个源文件前，会逐一复核所有目标副本，再确认源文件自扫描后未变化；校验失败会保留源文件。移动完成后会清理本次移空的源子目录。
* **全同步与空源保护**：会保留目标端命中排除规则的文件（即使其所在目录仅存在于目标端）。若源根目录为空而目标仍有内容，或源快照从非空变为空，会触发空源保护并记为失败；如需清空目标，请手动处理。

### HTTPS 与 API 密钥

* **HTTPS 证书配置**：在「系统设置」上传或粘贴 PEM 证书链和未加密的 PEM 私钥即可启用或换证。默认端口 `8025`（不可与当前 HTTP 端口或保留端口 `8024` 相同）。Docker 使用默认端口时，在 `docker run` 中添加 `-p 8025:8025`，或在 Compose 的 `ports` 下添加 `"8025:8025"`。访问 HTTPS 地址后需单独登录；关闭 HTTPS 会保留证书和私钥以便下次直接启用。
* **API 密钥**：在「系统设置」可按需启用两种密钥（默认关闭，仅在生成时显示，重置或禁用后旧密钥立即失效）：
  * **执行作业专用密钥**：通过 `Authorization` 请求头立即触发指定作业或全部作业（作业 ID 可在作业列表查看）。
  * **通用 API 密钥**：具有管理员权限。
  * 调用示例见 [curl 调用示例](./web/src/views/pages/setting/api-key.md)。

### 从旧版升级

> [!IMPORTANT]
> **升级前请先备份完整 `data` 目录。** 从 **v0.5.1 或更早版本** 首次升级到 v0.5.2 及以上时，请使用手动更新或沿用原安装方式：Docker 拉取新镜像并用原数据卷重建容器，独立部署则停止服务并替换可执行文件（v0.5.1 可在「系统设置 → 程序更新」手动上传发布包）。从 v0.5.0 之前升级后需重新登录（旧密码自动升级为 PBKDF2 散列）。如需降级，请同时恢复旧程序与升级前的数据备份。

* **在线更新（推荐）**：打开「系统设置」会自动检查官方最新正式版。Docker、独立部署与 Android（v0.5.3+）均可直接使用「系统设置 → 程序更新」在线更新：
  * 默认选中最新正式版与「自动选择源」，支持并发测速选源、实时进度与中途取消，且仅允许升级到严格高于当前版本的版本。
  * 正式版提供 GitHub Release、Cloudflare R2、CNB 国内源与阿里云 ESA 四个源；尝鲜版提供 R2、CNB 与 ESA 三个源（需手动勾选「尝鲜版」复选框后可见）。
* **手动更新**：Docker 与独立部署支持上传对应平台的可执行文件、ZIP 或 tar.gz 发布包（不限制升降级，但降级存在风险，请先备份数据）。
* **校验、回滚与平台差异**：
  * 安装前会按平台、版本号和文件 SHA-256 核对官方授信清单，校验通过后自动重启；新程序启动失败会自动回退到上一版本。
  * Docker 内页面更新在容器重启后保留，但重建容器会恢复为镜像自带版本；长期升级建议直接拉取新镜像。
  * Windows 桌面版与控制台版的在线和手动更新严格各自匹配。从控制台版切换为桌面版时，退出旧程序后用桌面版 `taoSync.exe` 替换同目录文件即可保留原有 `data` 数据。
* **Android 客户端**：自 v0.5.2 起固定签名密钥并使用持久化私有目录，后续版本可直接覆盖升级保留数据；自 v0.5.3 起支持应用内在线下载、校验 APK 并拉起系统安装界面（保留「立即安装」与「下载 APK」兜底）。从 v0.5.2 升至 v0.5.3 需手动覆盖安装一次 APK；从 v0.5.1 或更早版本升级需先按需备份并卸载旧版后重装。
* **OpenWrt / 源码部署**：OpenWrt 环境禁用程序内在线与手动更新，在「系统设置 → 程序更新」保留版本检查，并提供按正式版 / 尝鲜版通道与镜像源切换的 `opkg` 软件源及离线包升级指引。源码部署请沿用原安装方式更新。

## 配置项

<details>
<summary>点击展开配置项</summary>

* **优先级**：按每个选项应用 `data/config.ini` > `环境变量` > `默认值`。文件中缺失的选项仍读取环境变量；无效数值会记录错误并保留已读取的较低优先级值。手动修改后需重启程序或容器。
* **在线修改**：系统设置支持在线修改任务记录保留时间、任务超时、源目录完整比对周期、阿里云盘授权服务地址和匿名统计开关，保存后立即生效并将这五项写入 `data/config.ini`（后续启动时优先于环境变量）。
* **文件位置**：首次启动不要求存在此文件，可在程序工作目录的 `data` 下创建 UTF-8 编码的 `config.ini`，或通过系统设置自动生成（Docker 内路径为 `/app/data/config.ini`）。

```ini
[tao]
# 初始管理员密码，仅首次创建数据库时生效；RANDOM或空值表示随机生成
password=RANDOM
# HTTP 监听端口
port=8023
# 登录有效期，单位天
expires=2
# 日志等级：0-DEBUG，1-INFO，2-WARNING，3-ERROR，4-CRITICAL；数值越大，产生的日志越少，推荐1或2
log_level=1
# 控制台日志等级：适用于v0.2.3及之后版本，与上同
console_level=2
# 系统日志保留天数，该天数之前的日志会自动清理，单位天，0表示不自动清理
log_save=7
# 任务记录保留天数，该天数之前的记录会自动清理，单位天，0表示不自动清理
task_save=0
# 任务执行超时时间，单位小时，0表示不限制；为大批量备份预留足够时间
task_timeout=72
# 源目录模式的完整比对周期，单位天，可用小数；0关闭定期比对，首次仍完整比对
source_full_scan_days=15
# 阿里云盘扫码授权和令牌刷新服务地址
aliyun_auth_server=https://taoapi.dr34m.cn
# 匿名同步统计开关：true开启，false关闭；仅上报每次成功同步的文件数和总大小
anonymous_stats=true
```

**补充说明：**

* `aliyun_auth_server`：可填写 **自建授权服务（更推荐，安全性更高）** 的 HTTPS 地址；配置文件中省略或留空时沿用 `TAO_ALIYUN_AUTH_SERVER`，均未设置时使用 `https://taoapi.dr34m.cn`。在线设置需填写完整地址；切换授权服务后需重新为相关阿里云盘目录扫码授权。
* **旧键兼容**：超时也支持 `timeout`（在线设置使用此键保存；同时存在 `task_timeout` 与 `timeout` 时前者优先）。完整比对周期兼容 `source_full_scan_hours` / `TAO_SOURCE_FULL_SCAN_HOURS`（小时），同一来源优先使用新的天数配置。
* **空密码行为**：`config.ini` 中 `password` 留空仍表示随机密码，不会沿用环境变量中的密码。

| config.ini    | Docker环境变量    | 描述                                                         | 默认值           |
| ------------- | ----------------- | ------------------------------------------------------------ |---------------|
| password      | TAO_PASSWORD      | 初始管理员密码，仅首次创建数据库时生效；`RANDOM`或空值表示随机生成；兼容旧变量`TAO_PASSWD` | RANDOM        |
| port          | TAO_PORT          | HTTP 监听端口                                                | 8023          |
| expires       | TAO_EXPIRES       | 登录有效期，单位天                                           | 2             |
| log_level     | TAO_LOG_LEVEL     | 日志等级：0-DEBUG，1-INFO，2-WARNING，3-ERROR，4-CRITICAL；数值越大，产生的日志越少，推荐1或2 | 1             |
| console_level | TAO_CONSOLE_LEVEL | 控制台日志等级：适用于v0.2.3及之后版本；与上同               | 2             |
| log_save      | TAO_LOG_SAVE      | 系统日志保留天数，该天数之前的日志会自动清理，单位天，0表示不自动清理 | 7             |
| task_save     | TAO_TASK_SAVE     | 任务记录保留天数，该天数之前的记录会自动清理，单位天，0表示不自动清理 | 0             |
| task_timeout / timeout | TAO_TASK_TIMEOUT | 任务执行超时时间，单位小时；0表示不限制 | 72 |
| source_full_scan_days | TAO_SOURCE_FULL_SCAN_DAYS | 源目录模式完整比对周期，单位天，可用小数；0关闭定期比对 | 15 |
| aliyun_auth_server | TAO_ALIYUN_AUTH_SERVER | 阿里云盘扫码授权及令牌刷新服务地址，可使用 **自建 HTTPS 服务（更推荐，安全性更高）** | https://taoapi.dr34m.cn |
| anonymous_stats | TAO_ANONYMOUS_STATS | 匿名同步统计开关（仅后台上报成功同步的文件数和总大小，不含用户或文件信息） | true |
| -             | TAO_DATA_DIR      | 自定义运行数据目录（存放数据库、密钥、`config.ini`、HTTPS 证书、语言配置与日志）；未设置、为空或为 `DEFAULT` 时沿用程序同级 `data` 目录，Windows 桌面版同样共用并自动纳入内置本地存储路径保护 | data |
| -             | TAO_NO_SUPERVISOR | 设为 `1`/`true`/`yes`/`on` 时跳过内置更新守护进程，便于 `procd`、`systemd` 等外部服务管理器直接单进程托管 | 未启用 |
| -             | TZ                | 时区                                                         | Asia/Shanghai |

</details>

## 研发状态

[v0.5.6 更新说明](./doc/changelog/v0.5.6.md) · [全部更新日志](./doc/changelog/)

如想体验研发中的版本(可能存在明显错误或严重bug，不建议小白尝试)，可以尝试到[DockerHub](https://hub.docker.com/r/dr34m/tao-sync)或[Release](https://github.com/dr34m-cn/taosync/releases)找最新的含`dev`或`pre`的tag，例如`v0.1.0-dev-build0`

### 规划中（随时改变or因太难不做了，概不负责）

* 保留历史N个版本（N可自定义，可无限）
* 配置导入导出
* linux一键安装、更新与卸载脚本

## Star History

<a href="https://www.star-history.com/?repos=dr34m-cn%2Ftaosync&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=dr34m-cn/taosync&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=dr34m-cn/taosync&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=dr34m-cn/taosync&type=date&legend=top-left" />
 </picture>
</a>
