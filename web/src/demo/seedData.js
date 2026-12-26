import { parseVersion } from "../utils/programUpdate.js";

const MINUTE = 60;
const HOUR = 3600;
const DAY = 86400;
const MB = 1024 * 1024;
const KB = 1024;

function computeDemoReleaseVersions(currentVersion) {
  const parsed = parseVersion(currentVersion);
  if (!parsed) {
    return {
      latestStable: "v0.5.5",
      previewDev: "v0.5.6-dev-build1",
    };
  }
  const [major = 0, minor = 0, patch = 0] = parsed.core;
  const stablePatch = parsed.isStable ? patch + 1 : patch;
  return {
    latestStable: `v${major}.${minor}.${stablePatch}`,
    previewDev: `v${major}.${minor}.${stablePatch + 1}-dev-build1`,
  };
}

export function isEnglishLang(lang) {
  return String(lang || "").toLowerCase().startsWith("en");
}

export function localizeText(value, lang) {
  if (value && typeof value === "object" && ("zh" in value || "en" in value)) {
    return isEnglishLang(lang) ? value.en : value.zh;
  }
  return value;
}

export function getDemoText(key, lang) {
  const en = isEnglishLang(lang);
  const dict = {
    readonly: en
      ? "Online demo site: editing and configuration changes are disabled."
      : "当前为在线演示站点，无法进行编辑或修改操作",
    runStarted: en
      ? "Demo sync started. Simulating live progress..."
      : "已启动演示作业，正在模拟同步进度",
    runAllStarted: en
      ? "Started simulated sync for enabled jobs."
      : "已启动范围内已启用作业的模拟同步",
    alreadyRunning: en
      ? "This demo job is already running."
      : "该作业正在模拟运行中",
    disabledRun: en
      ? "Disabled jobs cannot be executed."
      : "已禁用的作业无法执行",
    abortSent: en
      ? "Demo sync task aborted."
      : "已中止当前演示任务",
    noRunningTask: en
      ? "No running task to abort."
      : "当前没有正在运行的任务",
    loginSuccess: en
      ? "Signed in to demo workspace."
      : "演示账号登录成功",
    logoutSuccess: en
      ? "Signed out."
      : "已退出登录",
    retrySubmitted: en
      ? "Added failed files to demo retry queue."
      : "已将失败文件加入演示重试队列",
    notFound: en
      ? "Demo resource not found."
      : "未找到对应的演示数据",
  };
  return dict[key] || dict.readonly;
}

function makeItem(id, taskId, overrides) {
  return {
    id,
    taskId,
    srcPath: "/",
    dstPath: "/",
    fileName: "sample.dat",
    fileSize: 12 * MB,
    status: 2,
    type: 0,
    isPath: 0,
    progress: 100,
    rapidUpload: 0,
    errMsg: null,
    createTime: 0,
    retry: null,
    ...overrides,
  };
}

export function createInitialDemoState({
  nowSec = Math.floor(Date.now() / 1000),
  version = "v0.5.4",
  updateMode = "executable",
} = {}) {
  const user = {
    id: 1,
    userName: "demo",
    createTime: nowSec - 48 * DAY,
  };

  const engines = [
    {
      id: 1,
      engineType: "taosync",
      systemKey: "taosync",
      protected: 1,
      url: "",
      userName: "taosync",
      remark: null,
      createTime: nowSec - 48 * DAY,
    },
    {
      id: 2,
      engineType: "alist",
      systemKey: null,
      protected: 0,
      url: "https://openlist.demo.taosync.local",
      userName: "demo_openlist",
      remark: { zh: "家庭 OpenList 节点", en: "Home OpenList Node" },
      copyConcurrency: 5,
      createTime: nowSec - 32 * DAY,
    },
  ];

  const mounts = [
    {
      id: 101,
      engineId: 1,
      name: "NAS-Photos",
      driverType: "local",
      copyConcurrency: 6,
      cacheDays: 30,
      config: {
        root_path: "/volume1/photos",
      },
      secretState: {},
      createTime: nowSec - 45 * DAY,
    },
    {
      id: 102,
      engineId: 1,
      name: "Home-SMB",
      driverType: "smb",
      copyConcurrency: 4,
      cacheDays: 15,
      config: {
        host: "192.168.10.20",
        port: 445,
        share: "Media",
        root_path: "/Library",
        domain: "",
        username: "media_sync",
        password: "",
      },
      secretState: { password: true },
      createTime: nowSec - 42 * DAY,
    },
    {
      id: 103,
      engineId: 1,
      name: "AliyunDrive",
      driverType: "aliyun",
      copyConcurrency: 5,
      cacheDays: 30,
      config: {
        auth_mode: "service",
        auth_service_url: "https://taoapi.dr34m.cn",
        client_id: "",
        client_secret: "",
        refresh_token: "",
        drive_type: "resource",
        root_folder_id: "root",
        root_folder_path: "/",
      },
      secretState: { refresh_token: true, refresh_proof: true },
      createTime: nowSec - 40 * DAY,
    },
    {
      id: 104,
      engineId: 1,
      name: "Cloudflare-R2",
      driverType: "s3",
      copyConcurrency: 8,
      cacheDays: 30,
      config: {
        provider: "r2",
        endpoint: "https://demo-account.r2.cloudflarestorage.com",
        region: "auto",
        bucket: "taosync-archive",
        root_path: "/backup",
        access_key_id: "AKIA_DEMO_R2_READONLY",
        secret_access_key: "",
        force_path_style: true,
      },
      secretState: { secret_access_key: true },
      createTime: nowSec - 35 * DAY,
    },
    {
      id: 105,
      engineId: 1,
      name: "Prod-SFTP",
      driverType: "sftp",
      copyConcurrency: 4,
      cacheDays: 7,
      config: {
        host: "10.0.12.8",
        port: 22,
        username: "backup",
        root_path: "/srv/backups",
        timeout: 30,
        auth_type: "private_key",
        password: "",
        private_key: "",
        private_key_passphrase: "",
        host_key_fingerprint: "SHA256:demoFingerprint9xQ2mK7vL3nP8wR1tY5uZ",
      },
      secretState: { private_key: true },
      createTime: nowSec - 28 * DAY,
    },
    {
      id: 106,
      engineId: 1,
      name: "Encrypted-Vault",
      driverType: "crypt",
      copyConcurrency: 5,
      cacheDays: 30,
      config: {
        target_mount_id: 104,
        target_path: "/vault",
        encryption_key: "",
        encrypt_dir_names: true,
      },
      secretState: { encryption_key: true },
      createTime: nowSec - 24 * DAY,
    },
    {
      id: 107,
      engineId: 1,
      name: "Nextcloud-DAV",
      driverType: "webdav",
      copyConcurrency: 4,
      cacheDays: 14,
      config: {
        provider: "nextcloud",
        url: "https://cloud.demo.taosync.local/remote.php/dav/files/demo",
        root_path: "/TaoSync",
        username: "demo",
        password: "",
        verify_tls: true,
        timeout: 60,
      },
      secretState: { password: true },
      createTime: nowSec - 16 * DAY,
    },
  ];

  const directoryTree = {
    1: {
      "/": ["NAS-Photos", "Home-SMB", "AliyunDrive", "Cloudflare-R2", "Prod-SFTP", "Encrypted-Vault", "Nextcloud-DAV"],
      "/NAS-Photos/": ["2026", "WorkDocs", "Archive2024", "RAW-Originals", "Videos", "Finance", "Notes", "ServerDumps"],
      "/NAS-Photos/2026/": ["Spring-Trip", "Family-Day", "Studio-Shots"],
      "/NAS-Photos/WorkDocs/": ["Architecture", "Proposals", "Design-Assets", "Repos"],
      "/NAS-Photos/ServerDumps/": ["DB", "Redis"],
      "/Home-SMB/": ["NewReleases", "4K-Movies", "Documentaries", "CameraCard", "Music", "Staging"],
      "/AliyunDrive/": ["FamilyPhotos", "FamilyVideos", "Inbox", "ServerBackup", "ServerMetrics", "Work", "Notes", "MusicBackup", "DocMirror"],
      "/AliyunDrive/FamilyPhotos/": ["2026", "2025", "Selected"],
      "/AliyunDrive/Work/": ["Design", "Backup"],
      "/Cloudflare-R2/": ["prod-daily", "prod-configs", "prod-logs", "weekly-cold", "raw-archive", "travel", "work-docs", "media-meta", "temp-sync", "vault", "legacy-2024"],
      "/Prod-SFTP/": ["daily", "weekly", "configs", "db-dumps", "logs", "metrics", "git-bundles"],
      "/Encrypted-Vault/": ["WorkDocs", "Finance", "Keys", "Photos", "ProdDR"],
      "/Nextcloud-DAV/": ["Documents", "Notes", "Shared-Archive"],
    },
    2: {
      "/": ["QuarkDrive", "BaiduNetdisk", "OneDrive"],
      "/QuarkDrive/": ["Resources", "Courses", "Software"],
      "/BaiduNetdisk/": ["Archive", "Shared"],
      "/OneDrive/": ["Backup", "Documents"],
    },
  };

  const cloudFiles = {
    "/AliyunDrive": [
      { name: "FamilyPhotos", is_dir: true, size: 0, created_at: nowSec - 38 * DAY, modified_at: nowSec - 2 * HOUR },
      { name: "Inbox", is_dir: true, size: 0, created_at: nowSec - 30 * DAY, modified_at: nowSec - 5 * HOUR },
      { name: "ServerBackup", is_dir: true, size: 0, created_at: nowSec - 22 * DAY, modified_at: nowSec - 1 * HOUR },
      { name: "README-Backup-Policy.md", is_dir: false, size: 4.2 * KB, created_at: nowSec - 15 * DAY, modified_at: nowSec - 3 * DAY },
    ],
    "/AliyunDrive/FamilyPhotos": [
      { name: "2026", is_dir: true, size: 0, created_at: nowSec - 30 * DAY, modified_at: nowSec - 2 * HOUR },
      { name: "2025", is_dir: true, size: 0, created_at: nowSec - 120 * DAY, modified_at: nowSec - 20 * DAY },
    ],
    "/AliyunDrive/FamilyPhotos/2026": [
      { name: "IMG_20260412_Kyoto_Sunset.heic", is_dir: false, size: 18 * MB, created_at: nowSec - 2 * DAY, modified_at: nowSec - 2 * HOUR },
      { name: "VID_20260412_CherryBlossom_4K.mov", is_dir: false, size: 312 * MB, created_at: nowSec - 2 * DAY, modified_at: nowSec - 2 * HOUR },
      { name: "RAW_20260415_Mountain_Panorama.dng", is_dir: false, size: 74 * MB, created_at: nowSec - 1 * DAY, modified_at: nowSec - 2 * HOUR },
      { name: "Album-Metadata.json", is_dir: false, size: 128 * KB, created_at: nowSec - 1 * DAY, modified_at: nowSec - 2 * HOUR },
    ],
    "/AliyunDrive/Inbox": [
      { name: "Planet.Earth.S03E01.2160p.mkv", is_dir: false, size: 840 * MB, created_at: nowSec - 1 * DAY, modified_at: nowSec - 5 * HOUR },
      { name: "Symphony.Live.Flac.24bit.tar", is_dir: false, size: 420 * MB, created_at: nowSec - 1 * DAY, modified_at: nowSec - 5 * HOUR },
    ],
    "/AliyunDrive/ServerBackup": [
      { name: "postgres-prod-20261130.sql.zst", is_dir: false, size: 286 * MB, created_at: nowSec - 12 * HOUR, modified_at: nowSec - 1 * HOUR },
      { name: "redis-dump-20261130.rdb.zst", is_dir: false, size: 94 * MB, created_at: nowSec - 12 * HOUR, modified_at: nowSec - 1 * HOUR },
    ],
  };

  const groups = [
    { id: 1, name: { zh: "相册与媒体", en: "Photos & Media" }, sortOrder: 1, createTime: nowSec - 45 * DAY },
    { id: 2, name: { zh: "工作与加密", en: "Work & Vault" }, sortOrder: 2, createTime: nowSec - 40 * DAY },
    { id: 3, name: { zh: "生产与容灾", en: "Production & DR" }, sortOrder: 3, createTime: nowSec - 35 * DAY },
    { id: 4, name: { zh: "影音娱乐库", en: "Media Library" }, sortOrder: 4, createTime: nowSec - 30 * DAY },
    { id: 5, name: { zh: "跨网盘分发", en: "Cloud Sync" }, sortOrder: 5, createTime: nowSec - 25 * DAY },
  ];

  const formatDemoDateStart = (epochSec) => {
    const d = new Date(epochSec * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} 00:00:00`;
  };

  const formatDemoDateEnd = (epochSec) => {
    const d = new Date(epochSec * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} 23:59:59`;
  };

  const emptyCron = {
    year: null,
    month: null,
    day: null,
    week: null,
    day_of_week: null,
    hour: null,
    minute: null,
    second: null,
    start_date: null,
    end_date: null,
  };

  const makeJob = (overrides) => ({
    enable: 1,
    alistId: 1,
    useCacheT: 1,
    scanIntervalT: 1,
    useCacheS: 0,
    scanIntervalS: 0,
    method: 0,
    sourceMode: 0,
    interval: 1440,
    isCron: 0,
    exclude: null,
    minFileSize: null,
    maxFileSize: null,
    groupId: null,
    ...emptyCron,
    ...overrides,
  });

  const jobs = [
    makeJob({
      id: 101,
      remark: { zh: "相册日常备份", en: "Family Photos" },
      srcPath: "/NAS-Photos/2026/",
      dstPath: "/AliyunDrive/FamilyPhotos/2026/",
      sourceMode: 1,
      interval: 360,
      isCron: 0,
      exclude: "*.tmp:.DS_Store:Thumbs.db",
      groupId: 1,
      createTime: nowSec - 38 * DAY,
    }),
    makeJob({
      id: 102,
      remark: { zh: "工作文档镜像", en: "Work Docs Mirror" },
      srcPath: "/NAS-Photos/WorkDocs/",
      dstPath: "/Encrypted-Vault/WorkDocs/",
      method: 1,
      isCron: 1,
      exclude: "node_modules:*.log:*.cache",
      minFileSize: 1024,
      maxFileSize: 512 * MB,
      groupId: 2,
      createTime: nowSec - 24 * DAY,
      hour: "2",
      minute: "30",
    }),
    makeJob({
      id: 103,
      remark: { zh: "影音入库整理", en: "Media Intake" },
      srcPath: "/AliyunDrive/Inbox/",
      dstPath: "/Home-SMB/NewReleases/",
      scanIntervalT: 0,
      method: 2,
      isCron: 2,
      exclude: "*.part:*.aria2",
      minFileSize: 10 * MB,
      groupId: 4,
      createTime: nowSec - 21 * DAY,
    }),
    makeJob({
      id: 104,
      remark: { zh: "生产备份容灾", en: "Prod Backup" },
      srcPath: "/Prod-SFTP/daily/",
      dstPath: "/Cloudflare-R2/prod-daily/:/AliyunDrive/ServerBackup/",
      sourceMode: 1,
      isCron: 1,
      exclude: "*.lock:*.swp",
      groupId: 3,
      createTime: nowSec - 18 * DAY,
      day_of_week: "mon-fri",
      hour: "4",
      minute: "0",
      start_date: formatDemoDateStart(nowSec - 18 * DAY),
    }),
    makeJob({
      id: 105,
      remark: { zh: "多网盘资源分发", en: "Multi-Cloud Sync" },
      srcPath: "/QuarkDrive/Resources/",
      dstPath: "/BaiduNetdisk/Archive/:/OneDrive/Backup/",
      alistId: 2,
      scanIntervalT: 2,
      useCacheS: 1,
      scanIntervalS: 1,
      interval: 720,
      isCron: 0,
      exclude: "*.nfo:*.url",
      groupId: 5,
      createTime: nowSec - 15 * DAY,
    }),
    makeJob({
      id: 106,
      enable: 0,
      remark: { zh: "2024 历史归档", en: "2024 Archive" },
      srcPath: "/NAS-Photos/Archive2024/",
      dstPath: "/Cloudflare-R2/legacy-2024/",
      useCacheS: 1,
      scanIntervalS: 1,
      interval: 1440,
      isCron: 0,
      groupId: null,
      createTime: nowSec - 40 * DAY,
    }),
    makeJob({
      id: 107,
      remark: { zh: "相机原片导入", en: "RAW Import" },
      srcPath: "/Home-SMB/CameraCard/",
      dstPath: "/NAS-Photos/RAW-Originals/",
      method: 2,
      isCron: 1,
      exclude: "*.thm:*.ctg",
      minFileSize: 5 * MB,
      groupId: 1,
      createTime: nowSec - 37 * DAY,
      hour: "22",
      minute: "0",
    }),
    makeJob({
      id: 108,
      remark: { zh: "RAW 云端备份", en: "RAW Cloud Backup" },
      srcPath: "/NAS-Photos/RAW-Originals/",
      dstPath: "/Cloudflare-R2/raw-archive/",
      sourceMode: 1,
      isCron: 2,
      exclude: "*.xmp",
      groupId: 1,
      createTime: nowSec - 36 * DAY,
    }),
    makeJob({
      id: 109,
      remark: { zh: "精选相片归档", en: "Curated Photos" },
      srcPath: "/NAS-Photos/2026/Studio-Shots/",
      dstPath: "/AliyunDrive/FamilyPhotos/Selected/",
      isCron: 2,
      groupId: 1,
      createTime: nowSec - 35 * DAY,
    }),
    makeJob({
      id: 110,
      remark: { zh: "相册加密镜像", en: "Photos Vault" },
      srcPath: "/NAS-Photos/2026/",
      dstPath: "/Encrypted-Vault/Photos/",
      method: 1,
      isCron: 2,
      exclude: "*.tmp:.DS_Store",
      groupId: 1,
      createTime: nowSec - 34 * DAY,
    }),
    makeJob({
      id: 111,
      remark: { zh: "家庭视频备份", en: "Family Videos" },
      srcPath: "/NAS-Photos/Videos/",
      dstPath: "/AliyunDrive/FamilyVideos/",
      sourceMode: 1,
      isCron: 1,
      minFileSize: 20 * MB,
      groupId: 1,
      createTime: nowSec - 33 * DAY,
      day_of_week: "mon,wed,fri",
      hour: "3",
      minute: "0",
    }),
    makeJob({
      id: 112,
      remark: { zh: "旅行素材归档", en: "Travel Archive" },
      srcPath: "/NAS-Photos/2026/Spring-Trip/",
      dstPath: "/Cloudflare-R2/travel/",
      isCron: 1,
      groupId: 1,
      createTime: nowSec - 32 * DAY,
      day: "last",
      hour: "23",
      minute: "0",
    }),
    makeJob({
      id: 113,
      remark: { zh: "设计稿同步", en: "Design Assets" },
      srcPath: "/NAS-Photos/WorkDocs/Design-Assets/",
      dstPath: "/AliyunDrive/Work/Design/",
      interval: 180,
      isCron: 0,
      exclude: "*.bak:*.tmp",
      groupId: 2,
      createTime: nowSec - 31 * DAY,
    }),
    makeJob({
      id: 114,
      remark: { zh: "代码仓库快照", en: "Git Snapshots" },
      srcPath: "/Prod-SFTP/git-bundles/",
      dstPath: "/NAS-Photos/WorkDocs/Repos/",
      isCron: 1,
      groupId: 2,
      createTime: nowSec - 30 * DAY,
      day_of_week: "mon-fri",
      hour: "1",
      minute: "30",
    }),
    makeJob({
      id: 115,
      remark: { zh: "财务票据加密", en: "Finance Vault" },
      srcPath: "/NAS-Photos/Finance/",
      dstPath: "/Encrypted-Vault/Finance/",
      method: 1,
      isCron: 1,
      groupId: 2,
      createTime: nowSec - 29 * DAY,
      day: "1",
      hour: "2",
      minute: "0",
    }),
    makeJob({
      id: 116,
      remark: { zh: "文档异地双备", en: "Docs Offsite" },
      srcPath: "/NAS-Photos/WorkDocs/",
      dstPath: "/Cloudflare-R2/work-docs/:/AliyunDrive/Work/Backup/",
      sourceMode: 1,
      isCron: 2,
      exclude: "node_modules:*.cache",
      groupId: 2,
      createTime: nowSec - 28 * DAY,
    }),
    makeJob({
      id: 117,
      remark: { zh: "合同资料归档", en: "Contracts Backup" },
      srcPath: "/NAS-Photos/WorkDocs/Proposals/",
      dstPath: "/Encrypted-Vault/Keys/",
      isCron: 2,
      groupId: 2,
      createTime: nowSec - 27 * DAY,
    }),
    makeJob({
      id: 118,
      remark: { zh: "笔记库同步", en: "Obsidian Sync" },
      srcPath: "/NAS-Photos/Notes/",
      dstPath: "/AliyunDrive/Notes/",
      method: 1,
      interval: 60,
      isCron: 0,
      exclude: ".obsidian/workspace*.json",
      groupId: 2,
      createTime: nowSec - 26 * DAY,
    }),
    makeJob({
      id: 119,
      remark: { zh: "数据库导出", en: "DB Dump Sync" },
      srcPath: "/Prod-SFTP/db-dumps/",
      dstPath: "/NAS-Photos/ServerDumps/DB/",
      isCron: 1,
      exclude: "*.tmp",
      groupId: 3,
      createTime: nowSec - 25 * DAY,
      hour: "3",
      minute: "0",
    }),
    makeJob({
      id: 120,
      remark: { zh: "服务配置备份", en: "Config Backup" },
      srcPath: "/Prod-SFTP/configs/",
      dstPath: "/Cloudflare-R2/prod-configs/",
      method: 1,
      isCron: 1,
      groupId: 3,
      createTime: nowSec - 23 * DAY,
      day_of_week: "tue,thu,sat",
      hour: "3",
      minute: "0",
    }),
    makeJob({
      id: 121,
      remark: { zh: "日志压缩归档", en: "Logs Archive" },
      srcPath: "/Prod-SFTP/logs/",
      dstPath: "/Cloudflare-R2/prod-logs/",
      method: 2,
      isCron: 2,
      maxFileSize: 2048 * MB,
      groupId: 3,
      createTime: nowSec - 22 * DAY,
    }),
    makeJob({
      id: 122,
      remark: { zh: "容灾加密封存", en: "DR Vault Mirror" },
      srcPath: "/Prod-SFTP/daily/",
      dstPath: "/Encrypted-Vault/ProdDR/",
      sourceMode: 1,
      isCron: 2,
      groupId: 3,
      createTime: nowSec - 20 * DAY,
    }),
    makeJob({
      id: 123,
      remark: { zh: "周度离线归档", en: "Weekly Archive" },
      srcPath: "/Prod-SFTP/weekly/",
      dstPath: "/Cloudflare-R2/weekly-cold/",
      isCron: 1,
      groupId: 3,
      createTime: nowSec - 19 * DAY,
      day_of_week: "sun",
      hour: "4",
      minute: "30",
    }),
    makeJob({
      id: 124,
      remark: { zh: "监控快照备份", en: "Metrics Backup" },
      srcPath: "/Prod-SFTP/metrics/",
      dstPath: "/AliyunDrive/ServerMetrics/",
      interval: 720,
      isCron: 0,
      groupId: 3,
      createTime: nowSec - 17 * DAY,
    }),
    makeJob({
      id: 125,
      remark: { zh: "4K 电影同步", en: "4K Movies" },
      srcPath: "/Home-SMB/NewReleases/",
      dstPath: "/Home-SMB/4K-Movies/",
      isCron: 2,
      minFileSize: 500 * MB,
      groupId: 4,
      createTime: nowSec - 16 * DAY,
    }),
    makeJob({
      id: 126,
      remark: { zh: "纪录片归档", en: "Documentaries" },
      srcPath: "/Home-SMB/NewReleases/",
      dstPath: "/Home-SMB/Documentaries/",
      isCron: 2,
      exclude: "*.sample.*",
      groupId: 4,
      createTime: nowSec - 14 * DAY,
    }),
    makeJob({
      id: 127,
      remark: { zh: "无损音乐备份", en: "FLAC Music" },
      srcPath: "/Home-SMB/Music/",
      dstPath: "/AliyunDrive/MusicBackup/",
      isCron: 1,
      groupId: 4,
      createTime: nowSec - 13 * DAY,
      day_of_week: "mon,wed,fri",
      hour: "3",
      minute: "0",
    }),
    makeJob({
      id: 128,
      remark: { zh: "字幕与海报", en: "Media Artwork" },
      srcPath: "/Home-SMB/4K-Movies/",
      dstPath: "/Cloudflare-R2/media-meta/",
      isCron: 2,
      maxFileSize: 50 * MB,
      groupId: 4,
      createTime: nowSec - 12 * DAY,
    }),
    makeJob({
      id: 129,
      remark: { zh: "影库离线镜像", en: "Media Mirror" },
      srcPath: "/Home-SMB/Documentaries/",
      dstPath: "/AliyunDrive/DocMirror/",
      method: 1,
      isCron: 1,
      groupId: 4,
      createTime: nowSec - 11 * DAY,
      day_of_week: "sat-sun",
      hour: "5",
      minute: "0",
    }),
    makeJob({
      id: 130,
      remark: { zh: "课程资料同步", en: "Courses Sync" },
      srcPath: "/QuarkDrive/Courses/",
      dstPath: "/OneDrive/Documents/",
      alistId: 2,
      scanIntervalT: 2,
      isCron: 1,
      groupId: 5,
      createTime: nowSec - 10 * DAY,
      day_of_week: "tue,thu,sat",
      hour: "3",
      minute: "0",
    }),
    makeJob({
      id: 131,
      remark: { zh: "软件安装包镜像", en: "Software Mirror" },
      srcPath: "/QuarkDrive/Software/",
      dstPath: "/BaiduNetdisk/Shared/",
      alistId: 2,
      method: 1,
      scanIntervalT: 2,
      isCron: 1,
      groupId: 5,
      createTime: nowSec - 9 * DAY,
      day: "1st fri",
      hour: "6",
      minute: "0",
    }),
    makeJob({
      id: 132,
      enable: 0,
      remark: { zh: "临时中转同步", en: "Temp Transfer" },
      srcPath: "/Home-SMB/Staging/",
      dstPath: "/Cloudflare-R2/temp-sync/",
      isCron: 1,
      groupId: null,
      createTime: nowSec - 5 * DAY,
      hour: "23",
      minute: "30",
      start_date: formatDemoDateStart(nowSec - 2 * DAY),
      end_date: formatDemoDateEnd(nowSec + 6 * DAY),
    }),
  ];

  const tasks = [
    // Job 101 history
    {
      id: 5001,
      jobId: 101,
      status: 2,
      errMsg: null,
      fileRetry: false,
      createTime: nowSec - 2 * HOUR - 45,
      runTime: nowSec - 2 * HOUR - 45,
      endTime: nowSec - 2 * HOUR,
      duration: 45,
      items: [
        makeItem(9001, 5001, {
          srcPath: "/NAS-Photos/2026/Spring-Trip/",
          dstPath: "/AliyunDrive/FamilyPhotos/2026/Spring-Trip/",
          fileName: "VID_20260412_CherryBlossom_4K.mov",
          fileSize: 312 * MB,
          rapidUpload: 1,
          createTime: nowSec - 2 * HOUR - 42,
        }),
        makeItem(9002, 5001, {
          srcPath: "/NAS-Photos/2026/Spring-Trip/",
          dstPath: "/AliyunDrive/FamilyPhotos/2026/Spring-Trip/",
          fileName: "IMG_20260412_Kyoto_Sunset.heic",
          fileSize: 18 * MB,
          rapidUpload: 1,
          createTime: nowSec - 2 * HOUR - 38,
        }),
        makeItem(9003, 5001, {
          srcPath: "/NAS-Photos/2026/Studio-Shots/",
          dstPath: "/AliyunDrive/FamilyPhotos/2026/Studio-Shots/",
          fileName: "RAW_20260415_Mountain_Panorama.dng",
          fileSize: 74 * MB,
          createTime: nowSec - 2 * HOUR - 31,
        }),
        makeItem(9004, 5001, {
          srcPath: "/NAS-Photos/2026/Family-Day/",
          dstPath: "/AliyunDrive/FamilyPhotos/2026/Family-Day/",
          fileName: "IMG_20260418_Park_Picnic.heic",
          fileSize: 22 * MB,
          createTime: nowSec - 2 * HOUR - 19,
        }),
        makeItem(9005, 5001, {
          srcPath: "/NAS-Photos/2026/Family-Day/",
          dstPath: "/AliyunDrive/FamilyPhotos/2026/Family-Day/",
          fileName: "VID_20260418_Drone_Coastline.mp4",
          fileSize: 248 * MB,
          createTime: nowSec - 2 * HOUR - 8,
        }),
      ],
    },
    {
      id: 5000,
      jobId: 101,
      status: 2,
      errMsg: null,
      fileRetry: false,
      createTime: nowSec - 1 * DAY - 2 * HOUR,
      runTime: nowSec - 1 * DAY - 2 * HOUR,
      endTime: nowSec - 1 * DAY - 2 * HOUR + 32,
      duration: 32,
      items: [
        makeItem(9006, 5000, {
          srcPath: "/NAS-Photos/2026/Spring-Trip/",
          dstPath: "/AliyunDrive/FamilyPhotos/2026/Spring-Trip/",
          fileName: "IMG_20260410_Harbor_Night.heic",
          fileSize: 16 * MB,
          rapidUpload: 1,
          createTime: nowSec - 1 * DAY - 2 * HOUR + 5,
        }),
        makeItem(9007, 5000, {
          srcPath: "/NAS-Photos/2026/Spring-Trip/",
          dstPath: "/AliyunDrive/FamilyPhotos/2026/Spring-Trip/",
          fileName: "VID_20260410_Timelapse_Skyline.mp4",
          fileSize: 186 * MB,
          createTime: nowSec - 1 * DAY - 2 * HOUR + 24,
        }),
      ],
    },

    // Job 102 history (Full Mirror + Encrypted Vault, with copy + delete)
    {
      id: 5002,
      jobId: 102,
      status: 2,
      errMsg: null,
      fileRetry: false,
      createTime: nowSec - 6 * HOUR - 28,
      runTime: nowSec - 6 * HOUR - 28,
      endTime: nowSec - 6 * HOUR,
      duration: 28,
      items: [
        makeItem(9010, 5002, {
          srcPath: "/NAS-Photos/WorkDocs/Architecture/",
          dstPath: "/Encrypted-Vault/WorkDocs/Architecture/",
          fileName: "TaoSync-v0.5-Storage-Design.pdf",
          fileSize: 14 * MB,
          createTime: nowSec - 6 * HOUR - 24,
        }),
        makeItem(9011, 5002, {
          srcPath: "/NAS-Photos/WorkDocs/Design-Assets/",
          dstPath: "/Encrypted-Vault/WorkDocs/Design-Assets/",
          fileName: "UI-Design-System-2026.fig",
          fileSize: 96 * MB,
          createTime: nowSec - 6 * HOUR - 17,
        }),
        makeItem(9012, 5002, {
          srcPath: "/NAS-Photos/WorkDocs/Proposals/",
          dstPath: "/Encrypted-Vault/WorkDocs/Proposals/",
          fileName: "Q4-Infrastructure-Budget.xlsx",
          fileSize: 6 * MB,
          createTime: nowSec - 6 * HOUR - 10,
        }),
        makeItem(9013, 5002, {
          srcPath: "/NAS-Photos/WorkDocs/Proposals/",
          dstPath: "/Encrypted-Vault/WorkDocs/Proposals/",
          fileName: "Draft-Deprecated-v1.docx",
          fileSize: 3 * MB,
          type: 1,
          createTime: nowSec - 6 * HOUR - 4,
        }),
      ],
    },

    // Job 103 history (Move mode)
    {
      id: 5003,
      jobId: 103,
      status: 2,
      errMsg: null,
      fileRetry: false,
      createTime: nowSec - 5 * HOUR - 64,
      runTime: nowSec - 5 * HOUR - 64,
      endTime: nowSec - 5 * HOUR,
      duration: 64,
      items: [
        makeItem(9020, 5003, {
          srcPath: "/AliyunDrive/Inbox/",
          dstPath: "/Home-SMB/NewReleases/",
          fileName: "Planet.Earth.S03E01.2160p.mkv",
          fileSize: 840 * MB,
          type: 2,
          createTime: nowSec - 5 * HOUR - 58,
        }),
        makeItem(9021, 5003, {
          srcPath: "/AliyunDrive/Inbox/",
          dstPath: "/Home-SMB/NewReleases/",
          fileName: "Symphony.Live.Flac.24bit.tar",
          fileSize: 420 * MB,
          type: 2,
          createTime: nowSec - 5 * HOUR - 22,
        }),
      ],
    },

    // Job 104 history (Multi-target with 2 failed items to showcase Failure Detail & Retry!)
    {
      id: 5004,
      jobId: 104,
      status: 3,
      errMsg: null,
      fileRetry: false,
      createTime: nowSec - 4 * HOUR - 52,
      runTime: nowSec - 4 * HOUR - 52,
      endTime: nowSec - 4 * HOUR,
      duration: 52,
      items: [
        makeItem(9030, 5004, {
          srcPath: "/Prod-SFTP/daily/",
          dstPath: "/Cloudflare-R2/prod-daily/",
          fileName: "postgres-prod-20261130.sql.zst",
          fileSize: 286 * MB,
          createTime: nowSec - 4 * HOUR - 48,
        }),
        makeItem(9031, 5004, {
          srcPath: "/Prod-SFTP/daily/",
          dstPath: "/AliyunDrive/ServerBackup/",
          fileName: "postgres-prod-20261130.sql.zst",
          fileSize: 286 * MB,
          rapidUpload: 1,
          createTime: nowSec - 4 * HOUR - 41,
        }),
        makeItem(9032, 5004, {
          srcPath: "/Prod-SFTP/daily/",
          dstPath: "/Cloudflare-R2/prod-daily/",
          fileName: "redis-dump-20261130.rdb.zst",
          fileSize: 94 * MB,
          createTime: nowSec - 4 * HOUR - 32,
        }),
        makeItem(9033, 5004, {
          srcPath: "/Prod-SFTP/daily/",
          dstPath: "/AliyunDrive/ServerBackup/",
          fileName: "redis-dump-20261130.rdb.zst",
          fileSize: 94 * MB,
          createTime: nowSec - 4 * HOUR - 25,
        }),
        makeItem(9034, 5004, {
          srcPath: "/Prod-SFTP/daily/",
          dstPath: "/Cloudflare-R2/prod-daily/",
          fileName: "nginx-access-archive-20261130.tar.gz",
          fileSize: 64 * MB,
          status: 7,
          progress: 62,
          errMsg: {
            zh: "远端对象存储连接超时（点击右侧「重试」可体验演示重试）",
            en: "Remote object storage connection timed out (click Retry to simulate recovery)",
          },
          createTime: nowSec - 4 * HOUR - 16,
        }),
        makeItem(9035, 5004, {
          srcPath: "/Prod-SFTP/daily/",
          dstPath: "/AliyunDrive/ServerBackup/",
          fileName: "grafana-snapshots-20261130.tar.gz",
          fileSize: 48 * MB,
          status: 7,
          progress: 35,
          errMsg: {
            zh: "云盘接口短暂限流（HTTP 429），可重试恢复",
            en: "Cloud API temporarily rate-limited (HTTP 429); retry available",
          },
          createTime: nowSec - 4 * HOUR - 8,
        }),
      ],
    },

    // Job 105 history (OpenList multi-cloud)
    {
      id: 5005,
      jobId: 105,
      status: 2,
      errMsg: null,
      fileRetry: false,
      createTime: nowSec - 8 * HOUR - 36,
      runTime: nowSec - 8 * HOUR - 36,
      endTime: nowSec - 8 * HOUR,
      duration: 36,
      items: [
        makeItem(9040, 5005, {
          srcPath: "/QuarkDrive/Resources/",
          dstPath: "/BaiduNetdisk/Archive/",
          fileName: "OpenSource-DevTools-Pack-2026.zip",
          fileSize: 168 * MB,
          rapidUpload: 1,
          createTime: nowSec - 8 * HOUR - 30,
        }),
        makeItem(9041, 5005, {
          srcPath: "/QuarkDrive/Resources/",
          dstPath: "/OneDrive/Backup/",
          fileName: "OpenSource-DevTools-Pack-2026.zip",
          fileSize: 168 * MB,
          createTime: nowSec - 8 * HOUR - 18,
        }),
        makeItem(9042, 5005, {
          srcPath: "/QuarkDrive/Resources/",
          dstPath: "/BaiduNetdisk/Archive/",
          fileName: "Docker-Offline-Images-amd64.tar.zst",
          fileSize: 342 * MB,
          createTime: nowSec - 8 * HOUR - 6,
        }),
      ],
    },

    // Job 106 history (Disabled, zero files needed sync)
    {
      id: 5006,
      jobId: 106,
      status: 2,
      errMsg: null,
      fileRetry: false,
      createTime: nowSec - 7 * DAY,
      runTime: nowSec - 7 * DAY,
      endTime: nowSec - 7 * DAY + 4,
      duration: 4,
      items: [],
    },
  ];

  // Add realistic recent task histories for jobs 107..131 (leaving 132 with no runs yet).
  const extraTaskSeeds = [
    { jobId: 107, ago: 3 * HOUR, duration: 38, files: ["DSC08412.ARW", "DSC08413.ARW", "DSC08414.ARW"], sizeMb: 62, type: 2 },
    { jobId: 108, ago: 3 * HOUR - 45, duration: 54, files: ["DSC08412.ARW", "DSC08413.ARW", "DSC08414.ARW"], sizeMb: 62, type: 0 },
    { jobId: 109, ago: 2 * HOUR - 5 * MINUTE, duration: 19, files: ["Studio_01.jpg", "Studio_02.jpg"], sizeMb: 18, type: 0, rapid: true },
    { jobId: 110, ago: 2 * HOUR - 6 * MINUTE, duration: 42, files: ["IMG_20260412.heic", "VID_20260412.mov"], sizeMb: 145, type: 0 },
    { jobId: 111, ago: 1 * DAY + 2 * HOUR, duration: 92, files: ["Family_Trip_4K.mp4", "Kids_Recital.mp4"], sizeMb: 420, type: 0, rapid: true },
    { jobId: 112, ago: 5 * DAY, duration: 31, files: ["Kyoto_Vlog_Master.mov"], sizeMb: 280, type: 0 },
    { jobId: 113, ago: 1 * HOUR + 20 * MINUTE, duration: 22, files: ["Landing-v3.fig", "Banner-Pack.zip"], sizeMb: 48, type: 0, rapid: true },
    { jobId: 114, ago: 7 * HOUR, duration: 18, files: ["taosync-main.bundle", "infra-ops.bundle"], sizeMb: 64, type: 0 },
    { jobId: 115, ago: 3 * DAY, duration: 14, files: ["2026-Q4-Invoices.pdf", "Tax-Ledger.xlsx"], sizeMb: 11, type: 0 },
    { jobId: 116, ago: 6 * HOUR - 5 * MINUTE, duration: 47, files: ["Architecture.pdf", "Design-System.fig"], sizeMb: 88, type: 0, rapid: true },
    { jobId: 117, ago: 6 * HOUR - 6 * MINUTE, duration: 12, files: ["Partner-MSA-2026.pdf"], sizeMb: 9, type: 0 },
    { jobId: 118, ago: 40 * MINUTE, duration: 6, files: ["Weekly-Review.md", "Architecture-Notes.md"], sizeMb: 1, type: 0 },
    { jobId: 119, ago: 5 * HOUR, duration: 61, files: ["pg-prod-0300.sql.zst", "pg-analytics-0300.sql.zst"], sizeMb: 310, type: 0 },
    { jobId: 120, ago: 5 * HOUR - 2 * MINUTE, duration: 9, files: ["nginx.conf", "compose.yaml", "traefik.toml"], sizeMb: 1, type: 0 },
    { jobId: 121, ago: 4 * HOUR - 10 * MINUTE, duration: 34, files: ["access-20261202.log.zst", "worker-20261202.log.zst"], sizeMb: 126, type: 2 },
    { jobId: 122, ago: 4 * HOUR - 5 * MINUTE, duration: 58, files: ["postgres-prod.sql.zst", "redis-dump.rdb.zst"], sizeMb: 215, type: 0 },
    { jobId: 123, ago: 3 * DAY + 4 * HOUR, duration: 112, files: ["weekly-full-2026W48.tar.zst"], sizeMb: 780, type: 0 },
    { jobId: 124, ago: 9 * HOUR, duration: 15, files: ["prom-snapshot-20261203.tar.gz"], sizeMb: 72, type: 0, rapid: true },
    { jobId: 125, ago: 5 * HOUR - 2 * MINUTE, duration: 76, files: ["Planet.Earth.S03E01.2160p.mkv"], sizeMb: 840, type: 0 },
    { jobId: 126, ago: 5 * HOUR - 3 * MINUTE, duration: 48, files: ["Deep.Ocean.2160p.mkv"], sizeMb: 520, type: 0 },
    { jobId: 127, ago: 1 * DAY + 5 * HOUR, duration: 39, files: ["Symphony.Live.24bit.flac.tar"], sizeMb: 420, type: 0, rapid: true },
    { jobId: 128, ago: 5 * HOUR - 12 * MINUTE, duration: 7, files: ["poster.jpg", "fanart.jpg", "chs.ass"], sizeMb: 4, type: 0 },
    { jobId: 129, ago: 2 * DAY + 4 * HOUR, duration: 64, files: ["Deep.Ocean.2160p.mkv"], sizeMb: 520, type: 0, rapid: true },
    { jobId: 130, ago: 8 * HOUR - 5 * MINUTE, duration: 29, files: ["Distributed-Systems-Slides.pdf", "Lab-Pack.zip"], sizeMb: 92, type: 0 },
    { jobId: 131, ago: 6 * DAY, duration: 43, files: ["NAS-Toolbox-2026.12.tar.gz"], sizeMb: 210, type: 0 },
  ];

  let nextSeedTaskId = 5007;
  let nextSeedItemId = 9100;
  for (const seed of extraTaskSeeds) {
    const job = jobs.find((j) => j.id === seed.jobId);
    if (!job) continue;
    const taskId = nextSeedTaskId++;
    const primaryDst = String(job.dstPath).split(":")[0];
    const runAt = nowSec - seed.ago;
    const items = seed.files.map((fileName, idx) =>
      makeItem(nextSeedItemId++, taskId, {
        srcPath: job.srcPath,
        dstPath: primaryDst,
        fileName,
        fileSize: seed.sizeMb * MB,
        type: seed.type,
        rapidUpload: seed.rapid && idx === 0 ? 1 : 0,
        createTime: runAt + Math.min(seed.duration - 1, (idx + 1) * 4),
      }),
    );
    tasks.push({
      id: taskId,
      jobId: seed.jobId,
      status: 2,
      errMsg: null,
      fileRetry: false,
      createTime: runAt,
      runTime: runAt,
      endTime: runAt + seed.duration,
      duration: seed.duration,
      items,
    });
  }

  // Multi-pipeline acyclic DAG job links showcasing fan-out, fan-in, skip-edges, and multi-hop relays.
  const jobLinks = [
    // Pipeline 1: Photos & Media (4 layers + diamond convergence)
    { id: 1, source: 107, targets: [108, 101], condition: "success", minutes: 0 },
    { id: 2, source: 101, targets: [109, 110], condition: "success", minutes: 5 },
    { id: 3, source: 108, targets: [110], condition: "finished", minutes: 10 },
    { id: 4, source: 109, targets: [112], condition: "success", minutes: 15 },
    // Pipeline 2: Work & Vault (multi-root fan-in + skip edge + fan-out)
    { id: 5, source: 114, targets: [102], condition: "success", minutes: 0 },
    { id: 6, source: 113, targets: [102, 116], condition: "finished", minutes: 5 },
    { id: 7, source: 102, targets: [116, 117], condition: "success", minutes: 5 },
    // Pipeline 3: Production & DR (4 layers + diamond convergence + cold archive)
    { id: 8, source: 119, targets: [104, 120], condition: "success", minutes: 0 },
    { id: 9, source: 104, targets: [122, 121], condition: "finished", minutes: 5 },
    { id: 10, source: 120, targets: [122], condition: "success", minutes: 5 },
    { id: 11, source: 122, targets: [123], condition: "success", minutes: 30 },
    // Pipeline 4: Media Library (1-to-3 fan-out + downstream branches)
    { id: 12, source: 103, targets: [125, 126, 127], condition: "success", minutes: 0 },
    { id: 13, source: 125, targets: [128], condition: "finished", minutes: 10 },
    { id: 14, source: 126, targets: [129], condition: "success", minutes: 15 },
    // Pipeline 5: OpenList Cross-Cloud Fan-Out
    { id: 15, source: 105, targets: [130, 131], condition: "success", minutes: 5 },
  ];

  const jobLinkLogs = {
    1: [
      {
        id: 101,
        linkId: 1,
        target: 108,
        runTime: nowSec - 3 * HOUR + 39,
        result: "executed",
        detail: { zh: "相机原片导入成功，已立即触发 RAW 云端备份", en: "RAW import succeeded; triggered RAW cloud backup immediately" },
      },
      {
        id: 102,
        linkId: 1,
        target: 101,
        runTime: nowSec - 3 * HOUR + 40,
        result: "executed",
        detail: { zh: "相机原片导入成功，已立即触发相册日常备份", en: "RAW import succeeded; triggered family photos backup immediately" },
      },
    ],
    2: [
      {
        id: 103,
        linkId: 2,
        target: 109,
        runTime: nowSec - 2 * HOUR + 5 * MINUTE,
        result: "executed",
        detail: { zh: "延迟 5 分钟后已派发精选相片归档", en: "Dispatched curated photos archive after 5 min delay" },
      },
      {
        id: 104,
        linkId: 2,
        target: 110,
        runTime: nowSec - 2 * HOUR + 5 * MINUTE + 1,
        result: "executed",
        detail: { zh: "延迟 5 分钟后已派发相册加密镜像", en: "Dispatched photos vault mirror after 5 min delay" },
      },
    ],
    3: [
      {
        id: 105,
        linkId: 3,
        target: 110,
        runTime: nowSec - 3 * HOUR + 11 * MINUTE,
        result: "skipped",
        detail: { zh: "目标作业正在执行中，已跳过重复触发", en: "Target job already running; skipped duplicate trigger" },
      },
    ],
    7: [
      {
        id: 106,
        linkId: 7,
        target: 116,
        runTime: nowSec - 6 * HOUR + 5 * MINUTE,
        result: "executed",
        detail: { zh: "工作文档镜像完成后已触发异地双备", en: "Triggered offsite backup after work docs mirror finished" },
      },
      {
        id: 107,
        linkId: 7,
        target: 117,
        runTime: nowSec - 6 * HOUR + 5 * MINUTE + 1,
        result: "executed",
        detail: { zh: "工作文档镜像完成后已触发合同资料归档", en: "Triggered contracts backup after work docs mirror finished" },
      },
    ],
    8: [
      {
        id: 108,
        linkId: 8,
        target: 104,
        runTime: nowSec - 5 * HOUR + 62,
        result: "executed",
        detail: { zh: "数据库导出成功，已立即触发生产备份容灾", en: "DB dump succeeded; triggered prod backup immediately" },
      },
      {
        id: 109,
        linkId: 8,
        target: 120,
        runTime: nowSec - 5 * HOUR + 63,
        result: "executed",
        detail: { zh: "数据库导出成功，已立即触发服务配置备份", en: "DB dump succeeded; triggered config backup immediately" },
      },
    ],
    9: [
      {
        id: 110,
        linkId: 9,
        target: 122,
        runTime: nowSec - 4 * HOUR + 5 * MINUTE,
        result: "executed",
        detail: { zh: "生产备份容灾完成（含部分失败），按规则触发容灾加密封存", en: "Prod backup finished (partial failure); dispatched DR vault mirror" },
      },
      {
        id: 111,
        linkId: 9,
        target: 121,
        runTime: nowSec - 4 * HOUR + 5 * MINUTE + 1,
        result: "executed",
        detail: { zh: "延迟 5 分钟后已自动派发日志压缩归档", en: "Dispatched logs archive after 5 min delay" },
      },
    ],
    12: [
      {
        id: 112,
        linkId: 12,
        target: 125,
        runTime: nowSec - 5 * HOUR + 65,
        result: "executed",
        detail: { zh: "影音入库整理成功，已派发 4K 电影同步", en: "Media intake succeeded; dispatched 4K movies sync" },
      },
      {
        id: 113,
        linkId: 12,
        target: 126,
        runTime: nowSec - 5 * HOUR + 66,
        result: "executed",
        detail: { zh: "影音入库整理成功，已派发纪录片归档", en: "Media intake succeeded; dispatched documentaries sync" },
      },
      {
        id: 114,
        linkId: 12,
        target: 127,
        runTime: nowSec - 5 * HOUR + 67,
        result: "executed",
        detail: { zh: "影音入库整理成功，已派发无损音乐备份", en: "Media intake succeeded; dispatched FLAC music backup" },
      },
    ],
    15: [
      {
        id: 115,
        linkId: 15,
        target: 130,
        runTime: nowSec - 8 * HOUR + 5 * MINUTE,
        result: "executed",
        detail: { zh: "多网盘资源分发完成后已派发课程资料同步", en: "Dispatched courses sync after multi-cloud sync succeeded" },
      },
    ],
  };

  const notifications = [
    {
      id: 1,
      enable: 1,
      onlyFailed: 0,
      remark: { zh: "企业微信运维群", en: "WeCom Ops Group" },
      method: 3,
      params: JSON.stringify({
        corpid: "ww_demo_corp_id_01",
        agentid: "1000002",
        corpsecret: "demo-secret-placeholder",
        touser: "@all",
        notSendNull: true,
      }),
      createTime: nowSec - 30 * DAY,
    },
    {
      id: 2,
      enable: 1,
      onlyFailed: 1,
      remark: { zh: "飞书失败告警机器人", en: "Feishu Failure Alert Bot" },
      method: 4,
      params: JSON.stringify({
        url: "https://open.feishu.cn/open-apis/bot/v2/hook/demo-token-placeholder",
        notSendNull: false,
      }),
      createTime: nowSec - 20 * DAY,
    },
    {
      id: 3,
      enable: 0,
      onlyFailed: 0,
      remark: { zh: "iPhone Bark 推送", en: "iPhone Bark Push" },
      method: 6,
      params: JSON.stringify({
        push: "https://api.day.app/demo-device-key/",
        notSendNull: true,
      }),
      createTime: nowSec - 12 * DAY,
    },
    {
      id: 4,
      enable: 1,
      onlyFailed: 1,
      remark: { zh: "夜间备份失败提醒", en: "Overnight backup failures" },
      method: 9,
      params: JSON.stringify({ spt: "SPT_demo", notSendNull: false }),
      createTime: nowSec - 3 * DAY,
    },
  ];

  const settings = {
    task_save: 30,
    timeout: 72,
    source_full_scan_days: 15,
    anonymous_stats: true,
    aliyun_auth_server: "https://taoapi.dr34m.cn",
  };

  const httpsStatus = {
    enabled: true,
    configured: true,
    autoStart: true,
    port: 8025,
    httpPort: 8023,
  };

  const apiKeys = {
    general: { enabled: true },
    execute: { enabled: true },
  };

  const isOpenWrtDemo = String(updateMode || "").toLowerCase() === "openwrt";
  const updateInfo = isOpenWrtDemo
    ? {
        architecture: "aarch64",
        target: "openwrt-arm64",
        version,
        supported: false,
        onlineSupported: false,
        manualSupported: false,
        mode: "openwrt",
        maxBytes: 256 * MB,
        container: false,
        result: {},
      }
    : {
        architecture: "x86_64",
        target: "linux-amd64",
        version,
        supported: true,
        onlineSupported: true,
        manualSupported: true,
        mode: "executable",
        maxBytes: 256 * MB,
        container: false,
        result: {},
      };

  const demoReleaseVersions = computeDemoReleaseVersions(version);

  const releaseTarget = updateInfo.target || "linux-amd64";
  const updateReleases = {
    currentVersion: version,
    latestVersion: demoReleaseVersions.latestStable,
    hasUpdate: true,
    latestAvailable: true,
    target: releaseTarget,
    versions: [
      {
        version: demoReleaseVersions.latestStable,
        channel: "stable",
        isLatestStable: true,
        publishedAt: new Date((nowSec - 6 * HOUR) * 1000).toISOString(),
        filename: `taoSync-${demoReleaseVersions.latestStable}-${releaseTarget}.tar.gz`,
        sources: [
          { id: "r2", name: "Cloudflare R2", labels: { "zh-CN": "Cloudflare R2", en: "Cloudflare R2" } },
          { id: "github", name: "GitHub Release", labels: { "zh-CN": "GitHub Release", en: "GitHub Release" } },
        ],
      },
      {
        version: demoReleaseVersions.previewDev,
        channel: "dev",
        isLatestStable: false,
        publishedAt: new Date((nowSec - 2 * HOUR) * 1000).toISOString(),
        filename: `taoSync-${demoReleaseVersions.previewDev}-${releaseTarget}.tar.gz`,
        sources: [
          { id: "r2", name: "Cloudflare R2", labels: { "zh-CN": "Cloudflare R2", en: "Cloudflare R2" } },
        ],
      },
    ],
  };

  return {
    authenticated: true,
    user,
    engines,
    mounts,
    directoryTree,
    cloudFiles,
    groups,
    jobs,
    tasks,
    jobLinks,
    jobLinkLogs,
    notifications,
    settings,
    schedulerTimezone: "Asia/Shanghai",
    httpsStatus,
    apiKeys,
    updateInfo,
    updateReleases,
    nextTaskId: 6000,
    nextItemId: 12000,
    runCounters: {},
  };
}

export function buildSimulationFilesForJob(job, runIndex = 1) {
  const dstRoots = String(job.dstPath || "/Target/").split(":").filter(Boolean);
  const primaryDst = dstRoots[0] || "/Target/";
  const secondaryDst = dstRoots[1] || null;
  const srcRoot = job.srcPath || "/Source/";
  const tag = String(runIndex).padStart(2, "0");

  if (job.id === 101) {
    return [
      { sub: "Spring-Trip/", fileName: `IMG_2026_Batch${tag}_Sunrise.heic`, fileSize: 24 * MB, type: 0, rapidUpload: 1 },
      { sub: "Spring-Trip/", fileName: `VID_2026_Batch${tag}_Harbor_4K.mov`, fileSize: 340 * MB, type: 0, rapidUpload: 0 },
      { sub: "Spring-Trip/", fileName: `IMG_2026_Batch${tag}_Street.heic`, fileSize: 19 * MB, type: 0, rapidUpload: 1 },
      { sub: "Studio-Shots/", fileName: `RAW_2026_Batch${tag}_Portrait.dng`, fileSize: 82 * MB, type: 0, rapidUpload: 0 },
      { sub: "Family-Day/", fileName: `VID_2026_Batch${tag}_Aerial_60fps.mp4`, fileSize: 265 * MB, type: 0, rapidUpload: 0 },
      { sub: "Family-Day/", fileName: `IMG_2026_Batch${tag}_Garden.heic`, fileSize: 21 * MB, type: 0, rapidUpload: 1 },
      { sub: "Studio-Shots/", fileName: `Export_2026_Batch${tag}_Print.tiff`, fileSize: 148 * MB, type: 0, rapidUpload: 0 },
      { sub: "Family-Day/", fileName: `Album_Batch${tag}_Highlights.mp4`, fileSize: 195 * MB, type: 0, rapidUpload: 0 },
    ].map((f) => ({ ...f, srcPath: `${srcRoot}${f.sub}`, dstPath: `${primaryDst}${f.sub}` }));
  }

  if (job.id === 102) {
    return [
      { sub: "Architecture/", fileName: `Sync-Engine-Spec-r${tag}.pdf`, fileSize: 18 * MB, type: 0, rapidUpload: 0 },
      { sub: "Design-Assets/", fileName: `TaoSync-Brand-Kit-r${tag}.fig`, fileSize: 128 * MB, type: 0, rapidUpload: 0 },
      { sub: "Design-Assets/", fileName: `Icons-Vector-Bundle-r${tag}.zip`, fileSize: 54 * MB, type: 0, rapidUpload: 0 },
      { sub: "Proposals/", fileName: `Annual-Security-Audit-r${tag}.docx`, fileSize: 12 * MB, type: 0, rapidUpload: 0 },
      { sub: "Architecture/", fileName: `Cluster-Topology-r${tag}.drawio`, fileSize: 26 * MB, type: 0, rapidUpload: 0 },
      { sub: "Design-Assets/", fileName: `Prototype-Walkthrough-r${tag}.mp4`, fileSize: 210 * MB, type: 0, rapidUpload: 0 },
      { sub: "Proposals/", fileName: `Obsolete-Draft-r${tag}.pdf`, fileSize: 8 * MB, type: 1, rapidUpload: 0 },
    ].map((f) => ({ ...f, srcPath: `${srcRoot}${f.sub}`, dstPath: `${primaryDst}${f.sub}` }));
  }

  if (job.id === 103) {
    return [
      { sub: "", fileName: `Cosmos.Episode.${tag}.2160p.HDR.mkv`, fileSize: 460 * MB, type: 2, rapidUpload: 0 },
      { sub: "", fileName: `Acoustic.Sessions.Vol${tag}.flac.tar`, fileSize: 230 * MB, type: 2, rapidUpload: 0 },
      { sub: "", fileName: `Nature.Documentary.Part${tag}.mkv`, fileSize: 390 * MB, type: 2, rapidUpload: 0 },
      { sub: "", fileName: `Concert.Master.Tape.${tag}.wav`, fileSize: 175 * MB, type: 2, rapidUpload: 0 },
      { sub: "", fileName: `Director.Cut.Extras.${tag}.mp4`, fileSize: 280 * MB, type: 2, rapidUpload: 0 },
      { sub: "", fileName: `Subtitles.Collection.${tag}.zip`, fileSize: 14 * MB, type: 2, rapidUpload: 0 },
    ].map((f) => ({ ...f, srcPath: `${srcRoot}${f.sub}`, dstPath: `${primaryDst}${f.sub}` }));
  }

  if (job.id === 104 || secondaryDst) {
    const baseFiles = [
      { fileName: `postgres-snapshot-${tag}.sql.zst`, fileSize: 240 * MB, rapidSecond: 1 },
      { fileName: `redis-state-${tag}.rdb.zst`, fileSize: 96 * MB, rapidSecond: 0 },
      { fileName: `app-uploads-${tag}.tar.zst`, fileSize: 184 * MB, rapidSecond: 1 },
      { fileName: `metrics-wal-${tag}.tar.gz`, fileSize: 78 * MB, rapidSecond: 0 },
    ];
    const list = [];
    for (const f of baseFiles) {
      list.push({
        srcPath: srcRoot,
        dstPath: primaryDst,
        fileName: f.fileName,
        fileSize: f.fileSize,
        type: job.method === 2 ? 2 : 0,
        rapidUpload: 0,
      });
      if (secondaryDst) {
        list.push({
          srcPath: srcRoot,
          dstPath: secondaryDst,
          fileName: f.fileName,
          fileSize: f.fileSize,
          type: job.method === 2 ? 2 : 0,
          rapidUpload: f.rapidSecond,
        });
      }
    }
    return list;
  }

  return [
    { fileName: `Dataset-Bundle-${tag}-A.tar.zst`, fileSize: 165 * MB, type: 0, rapidUpload: 1 },
    { fileName: `Dataset-Bundle-${tag}-B.tar.zst`, fileSize: 220 * MB, type: 0, rapidUpload: 0 },
    { fileName: `Release-Assets-${tag}.zip`, fileSize: 118 * MB, type: 0, rapidUpload: 0 },
    { fileName: `Checksum-Manifest-${tag}.json`, fileSize: 4 * MB, type: 0, rapidUpload: 1 },
    { fileName: `Media-Preview-${tag}.mp4`, fileSize: 275 * MB, type: 0, rapidUpload: 0 },
    { fileName: `Archive-Index-${tag}.sqlite`, fileSize: 64 * MB, type: 0, rapidUpload: 0 },
  ].map((f) => ({ ...f, srcPath: srcRoot, dstPath: primaryDst }));
}
