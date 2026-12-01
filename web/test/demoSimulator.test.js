import test from "node:test";
import assert from "node:assert/strict";
import { DEMO_READONLY_CODE } from "../src/demo/mode.js";
import { createDemoEngine } from "../src/demo/simulator.js";
import { createDemoAxiosAdapter } from "../src/demo/adapter.js";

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
    params: { pageNum: 1, pageSize: 10 },
    headers: { "Accept-Language": "zh-CN" },
  });
  assert.equal(zhJobs.code, 200);
  assert.equal(zhJobs.data.count, 6);
  assert.match(zhJobs.data.dataList[0].remark, /家庭相册/);
  assert.ok(zhJobs.data.dataList[0].lastTask);
  assert.equal(typeof zhJobs.data.dataList[0].lastTask.successFileNum, "number");

  const enJobs = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { pageNum: 1, pageSize: 10 },
    headers: { "Accept-Language": "en" },
  });
  assert.match(enJobs.data.dataList[0].remark, /Family Photos/);

  const groupsRes = engine.handleRequest({
    method: "get",
    url: "/job/groups",
    params: { includeJobs: 1 },
    headers: { "Accept-Language": "en" },
  });
  assert.equal(groupsRes.code, 200);
  assert.equal(groupsRes.data.totalCount, 6);
  assert.equal(groupsRes.data.ungroupedCount, 1);
  assert.equal(groupsRes.data.groups.length, 3);
  assert.equal(groupsRes.data.jobs.length, 6);

  const enginesRes = engine.handleRequest({ method: "get", url: "/alist" });
  assert.equal(enginesRes.code, 200);
  assert.equal(enginesRes.data.length, 2);
  assert.equal(enginesRes.data[0].engineType, "taosync");
  assert.equal(enginesRes.data[0].directoryCount, 6);

  const mountsRes = engine.handleRequest({
    method: "get",
    url: "/storage",
    params: { engineId: 1 },
  });
  assert.equal(mountsRes.code, 200);
  assert.equal(mountsRes.data.length, 6);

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
  assert.equal(linksRes.data.rules.length, 2);

  const notifyRes = engine.handleRequest({ method: "get", url: "/notify" });
  assert.equal(notifyRes.code, 200);
  assert.equal(notifyRes.data.length, 3);

  const updateInfo = engine.handleRequest({ method: "get", url: "/svr/settings/update" });
  assert.equal(updateInfo.code, 200);
  assert.equal(updateInfo.data.version, "v0.5.4");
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

  // Phase 1: scanning only (t = +500ms)
  clock += 500;
  const scanning = engine.handleRequest({
    method: "get",
    url: "/job",
    params: { id: 101, current: 1 },
  });
  assert.equal(scanning.code, 200);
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
