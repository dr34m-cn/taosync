import test from "node:test";
import assert from "node:assert/strict";
import { DEMO_READONLY_CODE } from "../src/demo/mode.js";
import { createDemoEngine } from "../src/demo/simulator.js";
import { createDemoAxiosAdapter } from "../src/demo/adapter.js";
import { evaluateCronSchedule } from "../src/utils/apschedulerCron.js";
import { buildJobLinkGraph } from "../src/utils/jobLinkGraph.js";

test("demo engine returns rich localized read-only datasets", () => {
  const engine = createDemoEngine({
    now: () => 1796123456000,
    version: "v0.5.4",
    enableTimers: false,
  });

  const userRes = engine.handleRequest({ method: "get", url: "/user" });
  assert.equal(userRes.code, 200);
  assert.equal(userRes.data.userName, "demo");

  const zhJobs = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { pageNum: 1, pageSize: 50 },
    headers: { "Accept-Language": "zh-CN" },
  });
  assert.equal(zhJobs.code, 200);
  assert.equal(zhJobs.data.schedulerTimezone, "Asia/Shanghai");
  assert.equal(zhJobs.data.count, 32);
  assert.equal(zhJobs.data.dataList.length, 32);
  assert.match(zhJobs.data.dataList[0].remark, /相册/);
  assert.ok(zhJobs.data.dataList[0].lastTask);
  assert.equal(typeof zhJobs.data.dataList[0].lastTask.successFileNum, "number");

  const enJobs = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { pageNum: 1, pageSize: 50 },
    headers: { "Accept-Language": "en" },
  });
  assert.match(enJobs.data.dataList[0].remark, /Family Photos/);

  const cronJobs = zhJobs.data.dataList.filter((job) => job.isCron === 1);
  assert.ok(cronJobs.length >= 10);
  for (const cronJob of cronJobs) {
    const preview = evaluateCronSchedule(cronJob, { count: 10, now: new Date(1796123456000) });
    assert.equal(preview.valid, true, `demo cron job ${cronJob.id} should be valid`);
    assert.ok(preview.runs.length >= 1, `demo cron job ${cronJob.id} should have upcoming runs`);
  }
  const prodBackupJob = cronJobs.find((job) => job.id === 104);
  assert.equal(prodBackupJob.day_of_week, "mon-fri");
  assert.match(prodBackupJob.start_date, /^\d{4}-\d{2}-\d{2} 00:00:00$/);

  const groupsRes = engine.handleRequest({
    method: "get",
    url: "/job/groups",
    params: { includeJobs: 1 },
    headers: { "Accept-Language": "en" },
  });
  assert.equal(groupsRes.code, 200);
  assert.equal(groupsRes.data.totalCount, 32);
  assert.equal(groupsRes.data.ungroupedCount, 2);
  assert.equal(groupsRes.data.groups.length, 5);
  assert.equal(groupsRes.data.jobs.length, 32);

  const enginesRes = engine.handleRequest({ method: "get", url: "/alist" });
  assert.equal(enginesRes.code, 200);
  assert.equal(enginesRes.data.length, 2);
  assert.equal(enginesRes.data[0].engineType, "taosync");
  assert.equal(enginesRes.data[0].directoryCount, 7);

  const mountsRes = engine.handleRequest({
    method: "get",
    url: "/storage",
    params: { engineId: 1 },
  });
  assert.equal(mountsRes.code, 200);
  assert.equal(mountsRes.data.length, 7);
  const aliyunMount = mountsRes.data.find((m) => m.driverType === "aliyun");
  assert.equal(aliyunMount.secretState.refresh_token, true);
  assert.equal(aliyunMount.secretState.refresh_proof, true);
  const s3Mount = mountsRes.data.find((m) => m.driverType === "s3");
  assert.equal(s3Mount.config.provider, "r2");
  assert.equal(s3Mount.config.force_path_style, true);
  const webdavMount = mountsRes.data.find((m) => m.driverType === "webdav");
  assert.equal(webdavMount.config.provider, "nextcloud");
  assert.equal(webdavMount.config.verify_tls, true);
  assert.equal(webdavMount.secretState.password, true);

  const typesRes = engine.handleRequest({
    method: "get",
    url: "/storage",
    params: { types: 1 },
  });
  assert.equal(typesRes.code, 200);
  assert.ok(typesRes.data.includes("webdav"));

  const localBrowseRes = engine.handleRequest({
    method: "get",
    url: "/storage",
    params: { action: "localBrowse", path: "/volume1" },
  });
  assert.equal(localBrowseRes.code, 200);
  assert.ok(localBrowseRes.data.roots.every((r) => r && typeof r.path === "string" && typeof r.name === "string"));

  const smbDiscoverRes = engine.handleRequest({
    method: "get",
    url: "/storage",
    params: { action: "smbDiscover" },
  });
  assert.equal(smbDiscoverRes.code, 200);
  assert.ok(smbDiscoverRes.data.length > 0);
  assert.ok(smbDiscoverRes.data.every((d) => typeof d.address === "string" && d.address.length > 0));

  const aliyunBrowseRes = engine.handleRequest({
    method: "post",
    url: "/storage",
    data: { action: "aliyunBrowse", engineId: 1, parentId: "root" },
  });
  assert.equal(aliyunBrowseRes.code, 200);
  assert.ok(Array.isArray(aliyunBrowseRes.data.directories));
  assert.ok(aliyunBrowseRes.data.directories.every((d) => typeof d.id === "string" && typeof d.name === "string"));

  const treeRes = engine.handleRequest({
    method: "get",
    url: "/alist",
    params: { alistId: 1, path: "/" },
  });
  assert.equal(treeRes.code, 200);
  assert.ok(treeRes.data.some((entry) => entry.path === "AliyunDrive"));

  const cloudRes = engine.handleRequest({
    method: "post",
    url: "/storage",
    data: { action: "fileList", engineId: 1, path: "/AliyunDrive" },
  });
  assert.equal(cloudRes.code, 200);
  assert.ok(cloudRes.data.length > 0);

  const linksRes = engine.handleRequest({ method: "get", url: "/job/links" });
  assert.equal(linksRes.code, 200);
  assert.equal(linksRes.data.rules.length, 15);
  const graph = buildJobLinkGraph(linksRes.data.rules, linksRes.data.jobs);
  assert.ok(graph.nodes.length >= 20);
  assert.ok(graph.edges.length >= 20);
  assert.equal(graph.componentCount, 5);
  // Ensure every link target is at a strictly deeper DAG column than its source (acyclic).
  const nodeById = new Map(graph.nodes.map((node) => [node.id, node]));
  for (const edge of graph.edges) {
    assert.ok(
      nodeById.get(edge.target).x > nodeById.get(edge.source).x,
      `expected acyclic forward edge ${edge.source} -> ${edge.target}`,
    );
  }

  const notifyRes = engine.handleRequest({ method: "get", url: "/notify" });
  assert.equal(notifyRes.code, 200);
  assert.equal(notifyRes.data.length, 4);
  const wxPusher = notifyRes.data.find((item) => item.method === 9);
  assert.equal(wxPusher.remark, "夜间备份失败提醒");
  assert.equal(wxPusher.onlyFailed, 1);
  assert.deepEqual(JSON.parse(wxPusher.params), { spt: "", sptConfigured: true, notSendNull: false });
  const enNotify = engine.handleRequest({ method: "get", url: "/notify", headers: { "Accept-Language": "en" } });
  assert.equal(enNotify.data.find((item) => item.method === 9).remark, "Overnight backup failures");
  const testNotify = engine.handleRequest({ method: "post", url: "/notify", data: { notify: { id: wxPusher.id, method: 9, params: wxPusher.params } } });
  assert.equal(testNotify.code, DEMO_READONLY_CODE);

  const updateInfo = engine.handleRequest({ method: "get", url: "/svr/settings/update" });
  assert.equal(updateInfo.code, 200);
  assert.equal(updateInfo.data.version, "v0.5.4");

  const updateCheck = engine.handleRequest({ method: "get", url: "/svr/settings/update/check" });
  assert.equal(updateCheck.code, 200);
  assert.equal(updateCheck.data.currentVersion, "v0.5.4");
  assert.equal(updateCheck.data.latestVersion, "v0.5.5");
  assert.equal(updateCheck.data.hasUpdate, true);
  assert.equal(updateCheck.data.checked, true);

  const updateReleases = engine.handleRequest({ method: "get", url: "/svr/settings/update/releases" });
  assert.equal(updateReleases.code, 200);
  assert.equal(updateReleases.data.latestVersion, "v0.5.5");
  assert.equal(updateReleases.data.hasUpdate, true);
  assert.equal(updateReleases.data.latestAvailable, true);
  assert.equal(updateReleases.data.versions[0].version, "v0.5.5");
  assert.equal(updateReleases.data.versions[0].sources[0].labels["zh-CN"], "Cloudflare R2");

  const devDemoEngine = createDemoEngine({
    now: () => 1796123456000,
    version: "v0.5.5-dev-build1",
    enableTimers: false,
  });
  const devUpdateCheck = devDemoEngine.handleRequest({ method: "get", url: "/svr/settings/update/check" });
  assert.equal(devUpdateCheck.code, 200);
  assert.equal(devUpdateCheck.data.currentVersion, "v0.5.5-dev-build1");
  assert.equal(devUpdateCheck.data.latestVersion, "v0.5.5");
  assert.equal(devUpdateCheck.data.hasUpdate, true);

  const openwrtDemoEngine = createDemoEngine({
    now: () => 1796123456000,
    version: "v0.5.4",
    enableTimers: false,
    updateMode: "openwrt",
  });
  const openwrtInfo = openwrtDemoEngine.handleRequest({ method: "get", url: "/svr/settings/update" });
  assert.equal(openwrtInfo.code, 200);
  assert.equal(openwrtInfo.data.mode, "openwrt");
  assert.equal(openwrtInfo.data.target, "openwrt-arm64");
  assert.equal(openwrtInfo.data.supported, false);
  assert.equal(openwrtInfo.data.onlineSupported, false);
  assert.equal(openwrtInfo.data.manualSupported, false);
  const openwrtCheck = openwrtDemoEngine.handleRequest({ method: "get", url: "/svr/settings/update/check" });
  assert.equal(openwrtCheck.code, 200);
  assert.equal(openwrtCheck.data.hasUpdate, true);
  assert.equal(openwrtCheck.data.latestVersion, "v0.5.5");
  const openwrtReleases = openwrtDemoEngine.handleRequest({ method: "get", url: "/svr/settings/update/releases" });
  assert.equal(openwrtReleases.code, 200);
  assert.equal(openwrtReleases.data.target, "openwrt-arm64");
  assert.match(openwrtReleases.data.versions[0].filename, /openwrt-arm64\.tar\.gz$/);
  assert.equal(openwrtReleases.data.versions[1].channel, "dev");
});

test("demo engine blocks all edit and configuration write requests cleanly", () => {
  const engine = createDemoEngine({
    now: () => 1796123456000,
    enableTimers: false,
  });

  const blockedRequests = [
    { method: "post", url: "/job", data: { remark: "new" } },
    { method: "put", url: "/job", data: { id: 101, pause: true } },
    { method: "put", url: "/job", data: { id: 106, pause: false } },
    { method: "delete", url: "/job", data: { id: 101 } },
    { method: "delete", url: "/job", data: { taskId: 5001 } },
    { method: "post", url: "/job/groups", data: { name: "New" } },
    { method: "put", url: "/job/groups", data: { action: "rename", id: 1, name: "X" } },
    { method: "delete", url: "/job/groups", data: { id: 1 } },
    { method: "post", url: "/job/links", data: { source: 101, targets: [103], condition: "finished", minutes: 0 } },
    { method: "post", url: "/alist", data: { action: "mkdir", alistId: 1, parent: "/NAS-Photos/", name: "x" } },
    { method: "put", url: "/alist", data: { id: 2, copyConcurrency: 8 } },
    { method: "delete", url: "/alist", data: { id: 2 } },
    { method: "post", url: "/storage", data: { name: "new-mount", driverType: "local" } },
    { method: "post", url: "/storage", data: { action: "fileRename", engineId: 1, path: "/AliyunDrive/a", name: "b" } },
    { method: "put", url: "/storage", data: { id: 101, copyConcurrency: 10 } },
    { method: "delete", url: "/storage", data: { id: 101 } },
    { method: "post", url: "/notify", data: { notify: { enable: 1 } } },
    { method: "put", url: "/notify", data: { notifyId: 1, enable: 0 } },
    { method: "delete", url: "/notify", data: { notifyId: 1 } },
    { method: "put", url: "/settings", data: { settings: { timeout: 12 } } },
    { method: "put", url: "/settings/api-key", data: { action: "reset", scope: "general" } },
    { method: "put", url: "/settings/https", data: { enabled: false, port: 8025 } },
    { method: "delete", url: "/settings/https" },
    { method: "post", url: "/svr/settings/update/online", data: { version: "latest", source: "auto" } },
    { method: "post", url: "/svr/settings/update/upload", data: "binary" },
    { method: "put", url: "/user", data: { userName: "hacker" } },
    { method: "put", url: "/noAuth/login", data: { userName: "demo", key: "k", passwd: "p" } },
  ];

  for (const req of blockedRequests) {
    const res = engine.handleRequest({ ...req, headers: { "Accept-Language": "zh-CN" } });
    assert.equal(res.code, DEMO_READONLY_CODE, `expected readonly block for ${req.method} ${req.url}`);
    assert.match(res.msg, /演示/);
  }
});

test("demo engine simulates live job execution from scanning to completion and records history details", () => {
  let clock = 1796123456000;
  const engine = createDemoEngine({
    now: () => clock,
    enableTimers: false,
  });

  // Trigger manual run on Job 101
  const runRes = engine.handleRequest({
    method: "put",
    url: "/job",
    data: { id: 101, pause: null },
  });
  assert.equal(runRes.code, 200);
  const newTaskId = runRes.data.taskId;
  assert.ok(newTaskId >= 6000);

  // Phase 0: immediate starting snapshot right after trigger (t = +0ms)
  const starting = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, current: 1 },
  });
  assert.equal(starting.code, 200);
  assert.equal(starting.data.starting, true);
  assert.equal(starting.data.scanFinish, false);
  assert.equal(starting.data.firstSync, null);
  assert.equal(starting.data.doingTask.length, 0);

  const startingQueue = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, current: 1, status: 0 },
  });
  assert.equal(startingQueue.code, 200);
  assert.deepEqual(startingQueue.data, []);

  const startingPagedQueue = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, current: 1, status: 0, pageNum: 1, pageSize: 2 },
  });
  assert.equal(startingPagedQueue.code, 200);
  assert.deepEqual(startingPagedQueue.data, { dataList: [], count: 0 });

  // Phase 1: scanning only (t = +500ms)
  clock += 500;
  const scanning = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, current: 1 },
  });
  assert.equal(scanning.code, 200);
  assert.equal(Boolean(scanning.data.starting), false);
  assert.equal(scanning.data.scanFinish, false);
  assert.equal(scanning.data.firstSync, null);
  assert.equal(scanning.data.doingTask.length, 0);

  // Phase 2: actively transferring (t = +3000ms)
  clock += 2500;
  const active = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, current: 1 },
  });
  assert.equal(active.code, 200);
  assert.equal(active.data.scanFinish, true);
  assert.notEqual(active.data.firstSync, null);
  assert.ok(Number.isInteger(active.data.duration));
  assert.ok(active.data.doingTask.length > 0);
  assert.ok(active.data.num.running > 0 || active.data.num.success > 0);

  // Query waiting / completed queue tabs
  const waitQueue = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, current: 1, status: 0 },
  });
  assert.equal(waitQueue.code, 200);
  assert.ok(Array.isArray(waitQueue.data));

  const waitQueuePaged = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, current: 1, status: 0, pageNum: 1, pageSize: 2 },
  });
  assert.equal(waitQueuePaged.code, 200);
  assert.equal(waitQueuePaged.data.count, waitQueue.data.length);
  assert.ok(waitQueuePaged.data.dataList.length <= 2);

  // Step forward until complete (30s in 1s increments)
  for (let i = 0; i < 30; i += 1) {
    clock += 1000;
    engine.advanceAll(clock);
  }

  // Live current should now be null
  const afterDone = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, current: 1 },
  });
  assert.equal(afterDone.code, 200);
  assert.equal(afterDone.data, null);

  // Task history should show the newly completed task at the top with full stats
  const history = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, pageNum: 1, pageSize: 10 },
  });
  assert.equal(history.code, 200);
  const topTask = history.data.dataList[0];
  assert.equal(topTask.id, newTaskId);
  assert.equal(topTask.status, 2);
  assert.ok(topTask.allNum >= 6);
  assert.equal(topTask.successNum, topTask.allNum);
  assert.equal(topTask.failNum, 0);
  assert.ok(topTask.fileStats.copy.count >= 6);
  assert.ok(topTask.fileStats.rapidUpload.count >= 1);

  // Task detail items should be queryable and filterable
  const details = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { taskId: newTaskId, pageNum: 1, pageSize: 20 },
  });
  assert.equal(details.code, 200);
  assert.equal(details.data.count, topTask.allNum);

  const rapidOnly = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { taskId: newTaskId, rapidUpload: 1, pageNum: 1, pageSize: 20 },
  });
  assert.ok(rapidOnly.data.count >= 1);
  assert.ok(rapidOnly.data.dataList.every((row) => row.rapidUpload === 1));
});

test("demo engine supports aborting an active run and retrying failed items", () => {
  let clock = 1796123456000;
  const engine = createDemoEngine({
    now: () => clock,
    enableTimers: false,
  });

  // Abort active run
  const start = engine.handleRequest({ method: "put", url: "/job", data: { id: 102, pause: null } });
  clock += 2500;
  engine.advanceAll(clock);
  const abort = engine.handleRequest({ method: "put", url: "/job", data: { id: 102, pause: true, abort: true } });
  assert.equal(abort.code, 200);
  assert.equal(engine.getActiveRunCount(), 0);
  const history = engine.handleRequest({ method: "get", url: "/job", params: { id: 102, pageNum: 1, pageSize: 10 } });
  assert.equal(history.data.dataList[0].id, start.data.taskId);
  assert.equal(history.data.dataList[0].status, 7);

  // Retry failed item in task 5004 (Job 104)
  const retryRes = engine.handleRequest({
    method: "put",
    url: "/job",
    data: { action: "retryAll", taskId: 5004 },
  });
  assert.equal(retryRes.code, 200);
  assert.equal(retryRes.data.count, 2);

  for (let i = 0; i < 10; i += 1) {
    clock += 1000;
    engine.advanceAll(clock);
  }
  const taskItems = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { taskId: 5004, status: 7, pageNum: 1, pageSize: 10 },
  });
  assert.equal(taskItems.data.count, 0);
});

test("demo axios adapter returns axios-compatible JSON responses", async () => {
  const engine = createDemoEngine({
    now: () => 1796123456000,
    enableTimers: false,
  });
  const adapter = createDemoAxiosAdapter(engine, { delayMs: 0 });
  const response = await adapter({
    method: "get",
    url: "/user",
    headers: { "Accept-Language": "en" },
  });
  assert.equal(response.status, 200);
  assert.equal(response.data.code, 200);
  assert.equal(response.data.data.userName, "demo");
});

test("demo engine simulates successful sftpTest and s3Test connection probes", () => {
  const engine = createDemoEngine({
    now: () => 1796123456000,
    enableTimers: false,
  });

  const sftpRes = engine.handleRequest({
    method: "post",
    url: "/storage",
    data: {
      action: "sftpTest",
      engineId: 1,
      mountId: 105,
      config: {
        host: "10.0.12.8",
        port: 22,
        username: "backup",
        root_path: "/srv/backups/",
        host_key_fingerprint: "",
      },
    },
  });
  assert.equal(sftpRes.code, 200);
  assert.equal(sftpRes.data.rootPath, "/srv/backups");
  assert.equal(sftpRes.data.fingerprint, "SHA256:demoFingerprint9xQ2mK7vL3nP8wR1tY5uZ");
  assert.ok(Array.isArray(sftpRes.data.directories));
  assert.equal(sftpRes.data.directories[0].path, "/srv/backups");
  assert.ok(sftpRes.data.directories.some((dir) => dir.path === "/srv/backups/daily"));

  const sftpRootRes = engine.handleRequest({
    method: "post",
    url: "/storage",
    data: {
      action: "sftpTest",
      engineId: 1,
      config: {
        host: "10.0.12.9",
        username: "ops",
        root_path: "/",
        host_key_fingerprint: "SHA256:customFingerprint123",
      },
    },
  });
  assert.equal(sftpRootRes.code, 200);
  assert.equal(sftpRootRes.data.rootPath, "/");
  assert.equal(sftpRootRes.data.fingerprint, "SHA256:customFingerprint123");
  assert.equal(sftpRootRes.data.directories[0].name, "/");
  assert.equal(sftpRootRes.data.directories[1].path, "/daily");

  const s3Res = engine.handleRequest({
    method: "post",
    url: "/storage",
    data: {
      action: "s3Test",
      engineId: 1,
      mountId: 104,
      config: {
        provider: "r2",
        endpoint: "https://demo-account.r2.cloudflarestorage.com",
        bucket: "taosync-archive",
        root_path: "/backup/",
      },
    },
  });
  assert.equal(s3Res.code, 200);
  assert.equal(s3Res.data.rootPath, "/backup");
  assert.equal(s3Res.data.endpoint, "https://demo-account.r2.cloudflarestorage.com");

  const webdavRes = engine.handleRequest({
    method: "post",
    url: "/storage",
    data: {
      action: "webdavTest",
      engineId: 1,
      mountId: 107,
      config: {
        provider: "nextcloud",
        url: "https://cloud.demo.taosync.local/remote.php/dav/files/demo/",
        root_path: "/TaoSync/",
      },
    },
  });
  assert.equal(webdavRes.code, 200);
  assert.equal(webdavRes.data.rootPath, "/TaoSync");
  assert.equal(webdavRes.data.url, "https://cloud.demo.taosync.local/remote.php/dav/files/demo");

  const webdavBrowse = engine.handleRequest({
    method: "post",
    url: "/storage",
    data: {
      action: "remoteBrowse",
      driverType: "webdav",
      engineId: 1,
      mountId: 107,
      path: "/",
      config: { root_path: "/" },
    },
  });
  assert.equal(webdavBrowse.code, 200);
  assert.ok(webdavBrowse.data.directories.some((dir) => dir.path === "/TaoSync"));
});
