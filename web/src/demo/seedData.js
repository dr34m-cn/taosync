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

export function createInitialDemoState({ nowSec = Math.floor(Date.now() / 1000), version = "v0.5.4" } = {}) {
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
  ];

  const directoryTree = {
    1: {
      "/": ["NAS-Photos", "Home-SMB", "AliyunDrive", "Cloudflare-R2", "Prod-SFTP", "Encrypted-Vault"],
      "/NAS-Photos/": ["2026", "WorkDocs", "Archive2024", "RAW-Originals"],
      "/NAS-Photos/2026/": ["Spring-Trip", "Family-Day", "Studio-Shots"],
      "/NAS-Photos/WorkDocs/": ["Architecture", "Proposals", "Design-Assets"],
      "/Home-SMB/": ["NewReleases", "4K-Movies", "Documentaries"],
      "/AliyunDrive/": ["FamilyPhotos", "Inbox", "ServerBackup"],
      "/AliyunDrive/FamilyPhotos/": ["2026", "2025"],
      "/Cloudflare-R2/": ["prod-daily", "vault", "legacy-2024"],
      "/Prod-SFTP/": ["daily", "weekly", "configs"],
      "/Encrypted-Vault/": ["WorkDocs", "Finance", "Keys"],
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
    { id: 1, name: { zh: "家庭影音与相册", en: "Photos & Media" }, sortOrder: 1, createTime: nowSec - 40 * DAY },
    { id: 2, name: { zh: "工作与加密归档", en: "Work & Encrypted Vault" }, sortOrder: 2, createTime: nowSec - 35 * DAY },
    { id: 3, name: { zh: "异地容灾备份", en: "Offsite Recovery" }, sortOrder: 3, createTime: nowSec - 28 * DAY },
  ];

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

  const jobs = [
    {
      id: 101,
      enable: 1,
      remark: { zh: "家庭相册 → 阿里云盘", en: "Family Photos → Aliyun Drive" },
      srcPath: "/NAS-Photos/2026/",
      dstPath: "/AliyunDrive/FamilyPhotos/2026/",
      alistId: 1,
      useCacheT: 1,
      scanIntervalT: 1,
      useCacheS: 0,
      scanIntervalS: 0,
      method: 0,
      sourceMode: 1,
      interval: 360,
      isCron: 0,
      exclude: "*.tmp:.DS_Store:Thumbs.db",
      minFileSize: null,
      maxFileSize: null,
      groupId: 1,
      createTime: nowSec - 38 * DAY,
      ...emptyCron,
    },
    {
      id: 102,
      enable: 1,
      remark: { zh: "工作文档加密镜像 → 保险箱", en: "Work Docs Mirror → Encrypted Vault" },
      srcPath: "/NAS-Photos/WorkDocs/",
      dstPath: "/Encrypted-Vault/WorkDocs/",
      alistId: 1,
      useCacheT: 1,
      scanIntervalT: 1,
      useCacheS: 0,
      scanIntervalS: 0,
      method: 1,
      sourceMode: 0,
      interval: 1440,
      isCron: 1,
      exclude: "node_modules:*.log:*.cache",
      minFileSize: 1024,
      maxFileSize: 512 * MB,
      groupId: 2,
      createTime: nowSec - 24 * DAY,
      ...emptyCron,
      hour: "2",
      minute: "30",
    },
    {
      id: 103,
      enable: 1,
      remark: { zh: "影音下载整理 → 家庭 SMB", en: "Media Inbox → Home SMB" },
      srcPath: "/AliyunDrive/Inbox/",
      dstPath: "/Home-SMB/NewReleases/",
      alistId: 1,
      useCacheT: 1,
      scanIntervalT: 0,
      useCacheS: 0,
      scanIntervalS: 0,
      method: 2,
      sourceMode: 0,
      interval: 1440,
      isCron: 2,
      exclude: "*.part:*.aria2",
      minFileSize: 10 * MB,
      maxFileSize: null,
      groupId: 1,
      createTime: nowSec - 21 * DAY,
      ...emptyCron,
    },
    {
      id: 104,
      enable: 1,
      remark: { zh: "生产备份多目标容灾 (R2 + 阿里云盘)", en: "Prod Backup Multi-Target (R2 + Aliyun)" },
      srcPath: "/Prod-SFTP/daily/",
      dstPath: "/Cloudflare-R2/prod-daily/:/AliyunDrive/ServerBackup/",
      alistId: 1,
      useCacheT: 1,
      scanIntervalT: 1,
      useCacheS: 0,
      scanIntervalS: 0,
      method: 0,
      sourceMode: 1,
      interval: 1440,
      isCron: 1,
      exclude: "*.lock:*.swp",
      minFileSize: null,
      maxFileSize: null,
      groupId: 3,
      createTime: nowSec - 18 * DAY,
      ...emptyCron,
      hour: "4",
      minute: "0",
    },
    {
      id: 105,
      enable: 1,
      remark: { zh: "OpenList 多网盘同步分发", en: "OpenList Multi-Cloud Sync" },
      srcPath: "/QuarkDrive/Resources/",
      dstPath: "/BaiduNetdisk/Archive/:/OneDrive/Backup/",
      alistId: 2,
      useCacheT: 1,
      scanIntervalT: 2,
      useCacheS: 1,
      scanIntervalS: 1,
      method: 0,
      sourceMode: 0,
      interval: 720,
      isCron: 0,
      exclude: "*.nfo:*.url",
      minFileSize: null,
      maxFileSize: null,
      groupId: 3,
      createTime: nowSec - 15 * DAY,
      ...emptyCron,
    },
    {
      id: 106,
      enable: 0,
      remark: { zh: "2024 历史归档快照（已停用）", en: "2024 Legacy Archive (Disabled)" },
      srcPath: "/NAS-Photos/Archive2024/",
      dstPath: "/Cloudflare-R2/legacy-2024/",
      alistId: 1,
      useCacheT: 1,
      scanIntervalT: 1,
      useCacheS: 1,
      scanIntervalS: 1,
      method: 0,
      sourceMode: 0,
      interval: 1440,
      isCron: 0,
      exclude: null,
      minFileSize: null,
      maxFileSize: null,
      groupId: null,
      createTime: nowSec - 40 * DAY,
      ...emptyCron,
    },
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

  const jobLinks = [
    { id: 1, source: 101, targets: [102], condition: "success", minutes: 0 },
    { id: 2, source: 102, targets: [104, 105], condition: "finished", minutes: 5 },
  ];

  const jobLinkLogs = {
    1: [
      {
        id: 11,
        linkId: 1,
        target: 102,
        runTime: nowSec - 2 * HOUR + 2,
        result: "executed",
        detail: { zh: "源作业成功完成，已立即触发下游加密镜像作业", en: "Source succeeded; triggered encrypted mirror immediately" },
      },
      {
        id: 10,
        linkId: 1,
        target: 102,
        runTime: nowSec - 1 * DAY - 2 * HOUR + 35,
        result: "executed",
        detail: { zh: "源作业成功完成，已立即触发下游作业", en: "Source succeeded; downstream job triggered" },
      },
    ],
    2: [
      {
        id: 22,
        linkId: 2,
        target: 104,
        runTime: nowSec - 6 * HOUR + 5 * MINUTE,
        result: "executed",
        detail: { zh: "延迟 5 分钟后已自动派发容灾备份", en: "Dispatched offsite backup after 5 min delay" },
      },
      {
        id: 21,
        linkId: 2,
        target: 105,
        runTime: nowSec - 6 * HOUR + 5 * MINUTE + 1,
        result: "skipped",
        detail: { zh: "目标作业正在运行中，已自动跳过重复触发", en: "Target job already running; duplicate trigger skipped" },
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

  const updateInfo = {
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

  const updateReleases = {
    currentVersion: version,
    latestVersion: demoReleaseVersions.latestStable,
    hasUpdate: true,
    latestAvailable: true,
    target: "linux-amd64",
    versions: [
      {
        version: demoReleaseVersions.latestStable,
        channel: "stable",
        isLatestStable: true,
        publishedAt: new Date((nowSec - 6 * HOUR) * 1000).toISOString(),
        filename: `taoSync-${demoReleaseVersions.latestStable}-linux-amd64.tar.gz`,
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
        filename: `taoSync-${demoReleaseVersions.previewDev}-linux-amd64.tar.gz`,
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
