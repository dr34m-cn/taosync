<p align="center">
  <strong>English</strong> | <a href="./README.md">简体中文</a>
</p>

<div align="center">
  <a href="https://github.com/dr34m-cn/taosync">
    <img height="64" alt="TaoSync" src="./taosync-logo.svg"/>
  </a>
  <p><em>TaoSync is an automated synchronization tool with a built-in storage engine and support for OpenList/AList v3+.</em></p>
  <p><strong><a href="https://demo.20240303.xyz/" target="_blank" rel="noopener noreferrer">🚀 Live Demo</a></strong></p>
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
      <img src="https://img.shields.io/github/release/dr34m-cn/taosync" alt="Latest version" />
    </a>
    <a href="https://github.com/dr34m-cn/taosync/releases">
      <img src="https://img.shields.io/github/downloads/dr34m-cn/taosync/total?color=%239F7AEA&logo=github" alt="Downloads" />
    </a>
    <a href="https://hub.docker.com/r/dr34m/tao-sync">
      <img src="https://img.shields.io/docker/pulls/dr34m/tao-sync?color=%2348BB78&logo=docker&label=pulls" alt="Docker Hub pulls" />
    </a>
  </div>
</div>

---

Taotao is my daughter's nickname.

I originally created this project to preserve photos of Taotao as she grows up, hence the name `TaoSync`.

**If you find TaoSync useful, please star the repository. Thank you!** [GitHub](https://github.com/dr34m-cn/taosync) [CNB](https://cnb.cool/dr34m/taosync) [Docker Hub](https://hub.docker.com/r/dr34m/tao-sync)

## Before You Begin

> [!CAUTION]
> **Android Upgrade Notice**: Due to Android platform constraints and an earlier design flaw in the Android build, **upgrading from an Android version earlier than v0.5.2 will clear TaoSync's configuration data** (fixed in v0.5.2 so future in-place upgrades preserve data). Please back up before updating; because of Android's storage isolation, there is currently no convenient built-in backup method, so please record important settings manually beforehand (such as encrypted directory keys, jobs, and storage settings).
>
> **Rest assured, your cloud drive files and local files will NOT be affected or lost**—only TaoSync's own configuration data is reset. **All other platforms (Windows, macOS, Linux, Docker, etc.) are completely unaffected and safe to update.**

> [!IMPORTANT]
> TaoSync supports both its built-in storage engine and external engines: the built-in TaoSync engine connects directly to local directories, SMB, FTP, SFTP, Aliyun Drive, S3-compatible object storage, WebDAV, and encrypted directories with no extra dependencies; if you need additional cloud drives or storage drivers, you can also deploy [OpenList](https://docs.oplist.org/) / [AList](https://github.com/alist-org/alist) separately and add it as an external engine.

> [!WARNING]
> **Do not expose TaoSync directly to the public internet. You do so at your own risk!**
>
> If you need remote access, use a strong password and enable HTTPS in System Settings or on your reverse proxy.

## Use Cases

#### 1. Synchronized Backups

Back up local files to multiple cloud drives, FTP servers, or similar storage services, or synchronize files between multiple cloud drives.

TaoSync can scan directories on a schedule. Add only mode copies missing files, updates files when it detects changes, and keeps extra files at the destination. Full sync also removes extra destination content according to the job’s exclusion and file-size rules.

#### 2. Scheduled Downloads

You can create a one-time job by specifying the year, month, day, hour, minute, and second using `cron`. This lets TaoSync automatically download files from a specific cloud drive to local storage during off-peak hours.

## Features

### Core Sync & Storage

* **Dual-engine multi-storage**: The built-in TaoSync engine supports local directories, SMB, FTP, SFTP, Aliyun Drive, S3-compatible object storage, WebDAV, and encrypted directories; external `OpenList/AList` engines can also be managed
* **Three sync modes with resume**: Add only, Full sync, and Move mode; Source directory mode reduces destination scans through snapshots, saves completed progress per file, and resumes after interruption or restart
* **Fine-grained filtering & concurrency**: Directory/file exclusion rules, independent minimum/maximum file-size filters, and configurable concurrent copies (shared per destination storage directory or external engine)

### Scheduling & Visualization

* **Flexible schedules & job chaining**: Trigger jobs on an interval, `cron`, manually, or via API; includes a visual Cron schedule generator (presets, per-field tabs, effective date range, and live preview of up to the next 10 runs in the server scheduler's timezone) and an interactive **Job links** relationship graph to trigger follow-up jobs immediately or after a delay on completion or full success
* **Grouping & responsive management**: Responsive desktop and mobile UI; the job list shows each job's last result and transfer totals, with job grouping (create, rename, delete, filter, search, and batch-assign), idle editing for enabled jobs, and group-scoped bulk actions on desktop
* **Live progress & failure retries**: Real-time visualization of per-file and overall progress, speed, active file, and ETA; task history tracks duration plus copy, move, deletion, and failure counts and sizes, with single-file or one-click full retries (skips directory scans, preserves original errors, and avoids duplicate notifications or linked jobs)
* **Multi-channel notifications**: DingTalk group bots, ServerChan, WeCom application messages, Lark group bots, Bark, pushPlus, PushDeer, and custom requests; supports failure-only alerts, recipient notes, and custom headers/bodies with `$title` and `$content` variables

### Cross-Platform & Reliability

* **Broad platform support & transparent builds**: Free and open source, automatically built and released via [GitHub Actions](https://docs.github.com/en/actions) to minimize tampering risk; ready-to-use multi-architecture Docker images (Docker Hub and CNB China mirror) plus native packages with clean removal and zero leftover dependencies
  * **Windows**: `windows-amd64-desktop` / `windows-amd64`, `windows-arm64-desktop` / `windows-arm64` (Desktop edition recommended, with graphical console, system tray, and startup launch)
  * **macOS**: `darwin-arm64` / `darwin-amd64`
  * **Linux**: `linux-amd64` / `arm64` / `386` / `arm-v7` / `arm-v6` / `s390x` / `ppc64le`
  * **OpenWrt**: `openwrt-amd64` / `arm64` / `arm-v7` / `arm-v6` / `386` (with LuCI management UI and official `opkg` feeds)
  * **Android**: Universal APK
* **Secure, resilient & storage-controllable**: Login passwords are stored in the database as salted PBKDF2 hashes with reset support (protect any initial password set via config file or environment variables); comprehensive error handling and full error logging (errors may happen, but crashes never do—or so I think), with configurable task record and log retention periods to keep disk usage bounded

## Usage

### Start TaoSync

<details>
<summary><strong>Standalone executable</strong></summary>

Download the executable for your platform from [Releases](https://github.com/dr34m-cn/taosync/releases) and run it directly. Windows desktop users are recommended to download the `-desktop` edition, which provides a graphical console with launch at startup, system tray support, visual configuration editing, and live logs.

</details>

<details>
<summary><strong>Docker</strong></summary>

Official Docker Hub image:

```sh
docker run -d --restart=always -p 8023:8023 -v /opt/data:/app/data --name=taoSync dr34m/tao-sync:latest
```

China mirror (CNB Registry, synced multi-architecture images):

```sh
docker run -d --restart=always -p 8023:8023 -v /opt/data:/app/data --name=taoSync docker.cnb.cool/dr34m/taosync:latest
```

> [!NOTE]
> **Note the hyphen difference in the image name**: the Docker Hub image is `dr34m/tao-sync` (**with a hyphen `-`**), whereas the CNB China mirror image is `docker.cnb.cool/dr34m/taosync` (**without a hyphen**). Double-check the spelling when pulling or updating Compose files.

Or use Docker Compose (users in China can replace `image` with `docker.cnb.cool/dr34m/taosync:latest`—note there is no hyphen):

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

Replace `/opt/data` with the directory you want to use. On some NAS devices, such as UGREEN NAS, you can use a relative path, for example `./config:/app/data`.

To synchronize host files with the built-in engine, also mount the relevant directory, for example with `-v /mnt/photos:/storage/photos`, then select `/storage/photos` inside TaoSync. For Compose, add the same mapping under `volumes`.

</details>

<details>
<summary><strong>Docker Compose with OpenList</strong></summary>

Use the following Compose file to start TaoSync and OpenList together (users in China can replace TaoSync's `image` with `docker.cnb.cool/dr34m/taosync:latest`—note `taosync` has no hyphen):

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

After startup, open OpenList at `http://127.0.0.1:5244` and TaoSync at `http://127.0.0.1:8023`. When adding the engine in TaoSync, use `http://openlist:5244` as the OpenList URL. The service name works as the hostname inside the Compose network.

Current OpenList images no longer use the `PUID` and `PGID` environment variables. This example uses `user: "0:0"` for broad compatibility; for least-privilege operation, replace it with the host UID/GID that should run OpenList and ensure that user can write to `./openlist-data`. See the [OpenList Docker documentation](https://doc.oplist.org/guide/installation/docker) for details.

</details>

<details>
<summary><strong>OpenWrt (opkg packages / LuCI, 24.10 and earlier)</strong></summary>

Supports OpenWrt 24.10 and earlier releases using `opkg`. The package bundles a self-contained runtime and timezone data with no extra system library dependencies.

First check your device architecture in LuCI under **Status → Overview** (typical mapping: `x86_64` routers → `amd64`; 64-bit ARM devices such as Raspberry Pi 3/4/5 or NanoPi → `arm64`; 32-bit ARMv7 → `arm-v7`; 32-bit ARMv6 → `arm-v6`; 32-bit x86 → `386`; you can also run `opkg print-architecture` over SSH to see the exact architecture name).

#### Option 1: Install from the official opkg feed (recommended)

After adding the official feed, you do not need to pick individual `.ipk` files manually and can upgrade directly from LuCI **System → Software**:

1. **Add the feed in LuCI**: open **System → Software → Configure opkg…**, add the following line to `/etc/opkg/customfeeds.conf`, and save (replace `<arch>` with `amd64`, `arm64`, `arm-v7`, `arm-v6`, or `386`; replace `stable` with `dev` for preview builds):
   - Global mirror (Cloudflare R2):
     ```text
     src/gz taosync https://cdn.20240303.xyz/taosync-release/openwrt/stable/<arch>
     ```
   - China mirror (Alibaba Cloud ESA):
     ```text
     src/gz taosync https://tao-release.dr34m.cn/taosync-release/openwrt/stable/<arch>
     ```
2. **Import the feed public key once** (LuCI does not provide a UI button for importing opkg keys; run this once over SSH or in **System → TTYD Terminal**):
   ```sh
   # Global mirror (Cloudflare R2); users in China can replace the domain with https://tao-release.dr34m.cn
   (trap 'rm -f /tmp/taosync.pub' EXIT; wget -O /tmp/taosync.pub 'https://cdn.20240303.xyz/taosync-release/openwrt/taosync.pub' && opkg-key add /tmp/taosync.pub)
   ```
3. **Install from LuCI**: return to **System → Software**, click **Update lists…**, search for `taosync`, and install `taosync` (automatically pulls the matching architecture dependency) and `luci-app-taosync` (plus `luci-i18n-taosync-zh-cn` if you want Simplified Chinese).

<details>
<summary>Configure feed and install via SSH command line</summary>

```sh
ARCH=amd64  # Change to amd64 / arm64 / arm-v7 / arm-v6 / 386 for your device
# Global Cloudflare R2 mirror; users in China can replace the domain with https://tao-release.dr34m.cn
BASE_URL="https://cdn.20240303.xyz/taosync-release/openwrt"

# 1. Import the feed public key
(trap 'rm -f /tmp/taosync.pub' EXIT; wget -O /tmp/taosync.pub "$BASE_URL/taosync.pub" && opkg-key add /tmp/taosync.pub)

# 2. Add the feed (replace stable with dev for preview builds)
mkdir -p /etc/opkg &&
([ ! -f /etc/opkg/customfeeds.conf ] || sed -i '/^[[:space:]]*src\/gz[[:space:]]\{1,\}taosync[[:space:]]/d' /etc/opkg/customfeeds.conf) &&
{ [ ! -s /etc/opkg/customfeeds.conf ] || [ -z "$(tail -c 1 /etc/opkg/customfeeds.conf)" ] || printf '\n'; printf 'src/gz taosync %s/stable/%s\n' "$BASE_URL" "$ARCH"; } >> /etc/opkg/customfeeds.conf

# 3. Update package lists and install (add luci-i18n-taosync-zh-cn for Simplified Chinese LuCI)
opkg update && opkg install taosync luci-app-taosync
```

</details>

#### Option 2: Upload offline packages in LuCI

1. Download the matching `taoSync-<version>-openwrt-<arch>.tar.gz` archive from [GitHub Releases](https://github.com/dr34m-cn/taosync/releases) or [CNB Releases](https://cnb.cool/dr34m/taosync/-/releases) and extract the `.ipk` files on your computer.
2. Open LuCI, go to **System → Software**, click **Upload Package…**, and **install the files in this order**:
   1. `taosync-abi-*`: if the extracted folder contains multiple `taosync-abi-<arch>_1_<cpu>.ipk` files, upload the one whose suffix matches your device's package architecture (if you pick the wrong one, OpenWrt safely rejects it so you can try another).
   2. `taosync_*.ipk` (core service)
   3. `luci-app-taosync_*.ipk` (LuCI web interface)
   4. `luci-i18n-taosync-zh-cn_*.ipk` (Simplified Chinese LuCI translation, optional)
3. Refresh the browser page, then open **Services → TaoSync** to configure and start the service.

<details>
<summary>Install offline bundle via SSH command line</summary>

Upload `taoSync-<version>-openwrt-<arch>.tar.gz` to the device and run over SSH:

```sh
ARCH=amd64  # Change to amd64 / arm64 / arm-v7 / arm-v6 / 386 for your device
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
  opkg install "$dir"/taosync_*.ipk "$dir"/luci-app-taosync_*.ipk
)
```

(Include `"$dir"/luci-i18n-taosync-zh-cn_*.ipk` if you also want the Simplified Chinese LuCI translation.)

</details>

#### Enable and manage

The service is disabled by default after installation. Open LuCI under **Services → TaoSync**:

1. Adjust the port and data directory as needed (defaults to `/etc/taosync`; **placing it on external storage such as `/mnt/sda1/taosync` is recommended to preserve router flash**).
2. Check **Enable** and click **Save & Apply** to start the service.
3. From the same page you can open the Web UI, reset the administrator password, or view logs.

<details>
<summary>Enable and start via SSH command line</summary>

```sh
uci set taosync.main.enabled='1'
uci commit taosync
/etc/init.d/taosync restart
```

</details>

</details>

### Use TaoSync

Open `http://127.0.0.1:8023` after startup:

* **Default account & initial password**: The default username is `admin`. If the initial password is configured as `RANDOM`, find the generated password in the logs (on Windows Desktop, it is also shown directly on the console Overview page). If you configured a password manually, use that value to sign in.
* **Remember password**: You can optionally check **Remember password** on the sign-in page to store and auto-fill credentials locally in your browser (automatically cleared when unchecked, or when changing or resetting the password).
* **Change & reset password**: After signing in, change the password immediately through the user menu, which also lets you change your username. If you forget your password, reset it on the sign-in page using `data/secret.key`; Windows Desktop, Android, and the OpenWrt LuCI interface also let you reset the admin password locally.

> [!NOTE]
> If the password does not appear in the console output, check `data/log/sys_xxx.log` in the same directory. It is usually on the first line.

**Basic setup:**

1. Open **Engine Management**, select the built-in TaoSync engine and add storage under **Directory Management**, or add an external OpenList/AList engine.
2. Create a job in **Job Management**. Its source and destinations must belong to the same engine, and no two paths may be identical or contain one another (adjust any overlapping destinations in existing jobs before running or retrying them).
3. You can create subdirectories directly in the source and destination pickers, except at the engine root. To keep the source directory name at the destination, create and select a destination subdirectory with that name.

### Built-in Storage and Concurrency

* **Local storage**: Select a path accessible to the TaoSync process. The program and runtime data directories are protected.
* **SMB / FTP / SFTP**: All three support browsing and selecting root directories through the folder picker. SMB also supports device discovery, share selection, and manual entry; SFTP supports password and key authentication.
* **Aliyun Drive**:
  * Authorization: Uses QR authorization through the public service by default. You can also use a **[self-hosted authorization service](./apiServer/README.md) (preferred for greater security)** or supply your own application credentials.
  * Features: Supports directory selection, creating subdirectories in the picker, and cloud renames and moves.
  * Rapid upload: When enabled, configure the file-size threshold in `KB`, `MB`, or `GB` (default `10 MB`; `0` enables attempts for all non-empty files; Aliyun Drive-to-Aliyun Drive sync with rapid upload enabled bypasses this threshold). Filter successful rapid uploads in task details and view their count and size in task history.
* **Object Storage (S3)**:
  * Providers: Alibaba Cloud OSS, Tencent Cloud COS, Huawei Cloud OBS, Baidu Cloud BOS, Qiniu Kodo, AWS S3, Google Cloud Storage (GCP), Oracle Cloud (OCI), IBM Cloud Object Storage, Cloudflare R2, Backblaze B2, MinIO, and other S3-compatible services.
  * Features: Prefills provider defaults with bilingual setup guides, and supports one-click connection testing, online bucket folder browsing and subfolder creation, multipart uploads, server-side same-bucket copying, and mounting encrypted directories on top.
* **WebDAV**:
  * Providers: Standard RFC 4918 WebDAV with 8 built-in presets and bilingual setup guides—Generic / Self-Hosted WebDAV, Jianguoyun (Nutstore), Nextcloud, ownCloud, Synology NAS, AList / OpenList, Koofr, and InfiniCLOUD.
  * Auth & TLS: Supports anonymous access, HTTP Basic, and Digest authentication, with a per-mount **Verify TLS Certificate** toggle (enabled by default; disable for LAN or NAS self-signed HTTPS certificates).
  * Features: Supports one-click connection testing, online directory browsing and subfolder creation, server-side same-mount `COPY` (with automatic streaming fallback when unsupported), and mounting encrypted directories on top.
* **Directory listing cache**: Each built-in storage mount caches listings for 30 days by default (`0` disables and clears immediately; `-1` never expires). Cached listings are reused across jobs and restarts to reduce remote listing queries, while scheduled full comparisons and full-sync mirror deletions still check live storage. External changes outside TaoSync require cache expiration, disabling the cache, or a fresh scan to be detected.
* **Concurrent copies**: Defaults to `5`, with a range of `1` to `100`. Configure each destination storage directory in directory management for the built-in engine, or configure the external engine for OpenList/AList. Jobs share the corresponding limit.

### Encrypted Backups and Recovery

* **Encrypt & back up**: In the built-in engine’s **Directory Management**, add an **Encrypted Directory**, select a dedicated backup folder on an existing storage mount (you can create subdirectories directly in the picker), set an encryption key, and choose whether to encrypt directory names. Save it and select it as your job’s destination. File contents and filenames are encrypted on write; existing plaintext files stay as they are.
* **Restore**: Use the encrypted directory as the job source and copy to a regular directory to recover the original names and plaintext contents.

> [!CAUTION]
> **Back up the encryption key separately!** If you lose both the key and the TaoSync database, you cannot decrypt the backup. Saving locks the key, the underlying path, and the directory-name encryption setting. When migrating the underlying backup, copy the entire directory, including the companion name records for long file and directory names.

### Synchronization Behavior

* **Source directory mode & snapshots**: Compares against the destination on the first run, then detects changes through source snapshots and performs another full comparison during a job run every 15 days by default. Change detection relies on storage metadata such as hashes and modification times; it cannot guarantee detection of same-size changes when that metadata stays unchanged. Progress is saved per file after all destinations complete, and failed files are retried on subsequent runs.
* **Same-name file comparison**: When both sides already provide trusted whole-file hashes using the same algorithm (such as SHA-1 from the built-in Aliyun Drive mount), TaoSync detects different contents at the same size; otherwise it compares sizes without reading files to compute a hash. OpenList/AList hashes are used only to detect changes at the same source path, avoiding repeated transfers across providers.
* **Keep manual destination deletions**: Use **Add only** with **Source directory mode**, and set the full comparison interval to `0` after the first successful sync. This applies while the source file remains unchanged; source changes or job edits that reset the snapshot still trigger syncs or full comparisons.
* **Move-mode verification**: Before deleting each source file, TaoSync rechecks every destination copy and verifies that the source has not changed since the scan; if verification fails, the source file is kept. Source subdirectories emptied by that run are removed afterward.
* **Full sync & empty-source protection**: Preserves excluded destination files even inside directories found only at the destination. When the source root is empty while the destination still has content, or a previously nonempty source snapshot becomes empty, empty-source protection stops the run as failed. Clear the destination manually if that is your intention.

### HTTPS and API Keys

* **HTTPS certificates**: In **System Settings**, upload or paste a PEM certificate chain and its unencrypted PEM private key to enable HTTPS or replace a certificate. Defaults to port `8025` (cannot match the current HTTP port or the reserved port `8024`). For Docker, add `-p 8025:8025` to `docker run` or `"8025:8025"` under `ports` in Compose. Sign in separately after opening the HTTPS URL; disabling HTTPS keeps the certificate and key for reuse.
* **API keys**: Two optional keys can be enabled in **System Settings** (both disabled by default, shown only once on generation; resetting or disabling immediately invalidates the old value):
  * **Job execution key**: Sent in the `Authorization` header to start one job by ID or start all jobs (find the ID in the job list).
  * **General API key**: Grants administrator access.
  * See the [curl example](./web/src/views/pages/setting/api-key.en.md).

### Upgrading from Older Versions

> [!IMPORTANT]
> **Back up the entire `data` directory before upgrading.** For your first upgrade from **v0.5.1 or earlier** to v0.5.2 or later, use manual update or your original installation method: pull the new Docker image and recreate the container with the original data volume, or stop the standalone binary and replace it (v0.5.1 can also upload the release archive under **System Settings → Program update**). Upgrading from before v0.5.0 requires signing in again to migrate the old password hash to PBKDF2. To downgrade, restore both the old program and the pre-upgrade data backup.

* **Online update (recommended)**: Opening **System Settings** automatically checks for the latest official release. Docker, standalone deployments, and Android (v0.5.3+) can update directly under **System Settings → Program update**:
  * Defaults to the latest official release and **Auto-select source**, with concurrent fastest-source probing, live progress, and cancellation. Only allows upgrading to versions strictly newer than the running build.
  * Official releases offer GitHub Release, Cloudflare R2, CNB China Mirror, and Alibaba Cloud ESA; preview builds offer R2, CNB, and ESA (shown only when **Preview builds** is checked).
* **Manual update**: Docker and standalone installations support uploading the matching executable, ZIP, or tar.gz archive (unrestricted version direction; downgrade risk warnings apply—back up data first).
* **Verification, rollback & platform notes**:
  * TaoSync verifies the platform, version, and file SHA-256 against the official trusted build registry before restarting, and rolls back automatically if the new build fails to start.
  * In Docker, a page-installed update survives container restarts, whereas recreating the container reverts to the image version; pulling a newer image is recommended for persistent upgrades.
  * Online and manual updates strictly separate Windows Desktop and Console editions. To switch from Console to Desktop, exit the running executable and replace `taoSync.exe` in the same folder with the Desktop build to keep your existing `data` directory.
* **Android**: Starting with v0.5.2, official APKs use a fixed signing key and store runtime data in a persistent private directory for data-preserving upgrades. Starting with v0.5.3, Android supports in-app APK download, verification, and automatic installer handoff (with **Install now** and **Download APK** fallbacks). Upgrading from v0.5.2 to v0.5.3 requires installing the v0.5.3 APK once (direct overwrite preserves data); upgrading from v0.5.1 or earlier requires backing up needed data and uninstalling the older version first.
* **OpenWrt / source installs**: On OpenWrt, in-app online and manual updates are disabled; **System Settings → Program update** keeps update checking and provides `opkg` feed and offline bundle upgrade instructions with channel and mirror selectors. For source installations, keep using your original update method.

## Configuration

<details>
<summary>Click to view configuration options</summary>

* **Precedence**: Applied per option as `data/config.ini` > `environment variables` > `default values`. Options absent from the file still use environment variables; invalid numeric settings are logged and retain the lower-priority value already loaded. Restart TaoSync or its container after manual changes.
* **Online editing**: System Settings lets you edit task record retention, task timeout, source directory full comparison interval, Aliyun Drive authorization service URL, and anonymous sync statistics without restarting. Saving writes all five current values to `data/config.ini`, taking precedence over environment variables on subsequent starts.
* **File path**: Not required on first startup. Create a UTF-8 `config.ini` under `data` in the program's working directory, or let System Settings create it (inside Docker: `/app/data/config.ini`).

```ini
[tao]
# Initial administrator password; only used when the database is first created.
# RANDOM or an empty value generates a random password.
password=RANDOM
# HTTP listening port
port=8023
# Login session lifetime in days
expires=2
# Log level: 0-DEBUG, 1-INFO, 2-WARNING, 3-ERROR, 4-CRITICAL.
# Higher values produce fewer logs; 1 or 2 is recommended.
log_level=1
# Console log level; available in v0.2.3 and later. Uses the same levels as above.
console_level=2
# System log retention period in days. Older logs are removed automatically; 0 disables automatic cleanup.
log_save=7
# Task record retention period in days. Older records are removed automatically; 0 disables automatic cleanup.
task_save=0
# Task execution timeout in hours; 0 disables it. Allow enough time for large backups.
task_timeout=72
# Full comparison interval for Source directory mode, in days; fractions are allowed.
# 0 disables periodic comparisons, but the first run still performs a full comparison.
source_full_scan_days=15
# Aliyun Drive QR authorization and token refresh service URL.
aliyun_auth_server=https://taoapi.dr34m.cn
# Optional anonymous sync statistics: true to enable, false to disable.
# Reports only the synced file count and total bytes per run.
anonymous_stats=true
```

**Additional notes:**

* `aliyun_auth_server`: Accepts the HTTPS URL of a **self-hosted authorization service (preferred for greater security)**. If omitted or empty in `config.ini`, it retains `TAO_ALIYUN_AUTH_SERVER`; if that is also unset or empty, it uses `https://taoapi.dr34m.cn`. System Settings requires a complete URL; authorize affected Aliyun Drive directories again after switching services.
* **Legacy keys**: Timeout also accepts `timeout` (used by System Settings; `task_timeout` takes precedence if both are present). Full comparison interval still accepts `source_full_scan_hours` / `TAO_SOURCE_FULL_SCAN_HOURS` (hours); within each source, the days option takes precedence.
* **Empty password**: An empty `password` in `config.ini` still generates a random password and does not fall back to environment variables.

| config.ini    | Docker environment variable | Description | Default |
| ------------- | --------------------------- | ----------- | ------- |
| password      | TAO_PASSWORD                | Initial administrator password; only used when the database is first created. `RANDOM` or an empty value generates a random password. The legacy `TAO_PASSWD` variable is also supported | RANDOM |
| port          | TAO_PORT                    | HTTP listening port | 8023 |
| expires       | TAO_EXPIRES                 | Login session lifetime, in days | 2 |
| log_level     | TAO_LOG_LEVEL               | Log level: 0-DEBUG, 1-INFO, 2-WARNING, 3-ERROR, 4-CRITICAL. Higher values produce fewer logs; 1 or 2 is recommended | 1 |
| console_level | TAO_CONSOLE_LEVEL           | Console log level; available in v0.2.3 and later. Uses the same levels as above | 2 |
| log_save      | TAO_LOG_SAVE                | System log retention period, in days. Older logs are removed automatically; 0 disables automatic cleanup | 7 |
| task_save     | TAO_TASK_SAVE               | Task record retention period, in days. Older records are removed automatically; 0 disables automatic cleanup | 0 |
| task_timeout / timeout | TAO_TASK_TIMEOUT | Task execution timeout, in hours; 0 disables it | 72 |
| source_full_scan_days | TAO_SOURCE_FULL_SCAN_DAYS | Full comparison interval for Source directory mode, in days; fractions are allowed, and 0 disables periodic comparisons | 15 |
| aliyun_auth_server | TAO_ALIYUN_AUTH_SERVER | Aliyun Drive QR authorization and token refresh service URL; supports a **self-hosted HTTPS service (preferred for greater security)** | https://taoapi.dr34m.cn |
| anonymous_stats | TAO_ANONYMOUS_STATS | Optional anonymous sync statistics (reports only synced file count and total bytes in the background, with no user or file details) | true |
| -             | TAO_DATA_DIR                | Custom runtime data directory (stores the database, secret key, `config.ini`, HTTPS certificate, language preference, and logs). When unset, empty, or `DEFAULT`, falls back to `data` next to the executable; shared by Windows Desktop and automatically covered by built-in local storage path protection | data |
| -             | TAO_NO_SUPERVISOR           | Set to `1`/`true`/`yes`/`on` to bypass the built-in update supervisor for direct single-process hosting under service managers such as `procd` or `systemd` | Disabled |
| -             | TZ                          | Time zone | Asia/Shanghai |

</details>

## Development Status

[v0.5.6 release notes](./doc/changelog/v0.5.6.md#-features) · [All changelogs](./doc/changelog/)

To try a development build, look for the latest tag containing `dev` or `pre` on [Docker Hub](https://hub.docker.com/r/dr34m/tao-sync) or [Releases](https://github.com/dr34m-cn/taosync/releases), such as `v0.1.0-dev-build0`. Development builds may contain obvious errors or serious bugs and are not recommended for beginners.

### Planned (subject to change or cancellation if implementation proves too difficult; no promises)

* Retain the latest N historical versions, with a configurable and potentially unlimited value for N
* Import and export configuration
* One-command scripts to install, update, and uninstall TaoSync on Linux

## Star History

<a href="https://www.star-history.com/?repos=dr34m-cn%2Ftaosync&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=dr34m-cn/taosync&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=dr34m-cn/taosync&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=dr34m-cn/taosync&type=date&legend=top-left" />
 </picture>
</a>
