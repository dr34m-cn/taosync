import { DEMO_READONLY_CODE, getDemoVersion } from "./mode.js";
import {
  buildSimulationFilesForJob,
  createInitialDemoState,
  getDemoText,
  localizeText,
} from "./seedData.js";

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function normalizePath(path) {
  if (!path || path === "/") return "/";
  let clean = String(path).replace(/\/+/g, "/");
  if (!clean.startsWith("/")) clean = `/${clean}`;
  if (!clean.endsWith("/")) clean = `${clean}/`;
  return clean;
}

function normalizeNoTrailingSlash(path) {
  const clean = normalizePath(path);
  return clean === "/" ? "/" : clean.slice(0, -1);
}

function parseJsonBody(data) {
  if (data == null) return {};
  if (typeof data === "string") {
    try {
      return JSON.parse(data);
    } catch {
      return {};
    }
  }
  if (typeof data === "object") return data;
  return {};
}

function paginate(list, pageNum, pageSize) {
  const size = Math.max(1, Number(pageSize) || 10);
  const page = Math.max(1, Number(pageNum) || 1);
  const start = (page - 1) * size;
  return {
    dataList: list.slice(start, start + size),
    count: list.length,
  };
}

function computeFileStats(items) {
  const stats = {};
  const add = (key, size) => {
    if (!stats[key]) stats[key] = { count: 0, size: 0 };
    stats[key].count += 1;
    stats[key].size += Number(size) || 0;
  };
  for (const item of items) {
    if (item.isPath) continue;
    if (![2, 7].includes(item.status) || ![0, 1, 2].includes(item.type)) continue;
    const op = item.status === 7 ? "failed" : item.type === 0 ? "copy" : item.type === 1 ? "delete" : "move";
    add(op, item.fileSize);
    if (item.rapidUpload === 1 && (op === "copy" || op === "move")) {
      add("rapidUpload", item.fileSize);
    }
  }
  return stats;
}

function countItems(items) {
  let waitNum = 0;
  let runningNum = 0;
  let successNum = 0;
  let failNum = 0;
  let otherNum = 0;
  for (const item of items) {
    if (item.status === 0) waitNum += 1;
    else if (item.status === 1) runningNum += 1;
    else if (item.status === 2) successNum += 1;
    else if (item.status === 7) failNum += 1;
    else otherNum += 1;
  }
  return {
    waitNum,
    runningNum,
    successNum,
    failNum,
    otherNum,
    allNum: items.length,
  };
}

function summarizeLastTask(task, lang) {
  if (!task) return null;
  const counts = countItems(task.items);
  let successFileNum = 0;
  let successFileSize = 0;
  let failFileSize = 0;
  for (const item of task.items) {
    if (item.isPath) continue;
    if (item.status === 2 && (item.type === 0 || item.type === 2)) {
      successFileNum += 1;
      successFileSize += Number(item.fileSize) || 0;
    } else if (item.status === 7) {
      failFileSize += Number(item.fileSize) || 0;
    }
  }
  return {
    id: task.id,
    jobId: task.jobId,
    status: task.status,
    errMsg: localizeText(task.errMsg, lang),
    runTime: task.runTime,
    createTime: task.createTime,
    endTime: task.endTime ?? null,
    duration: task.duration ?? null,
    allNum: counts.allNum,
    successNum: counts.successNum,
    failNum: counts.failNum,
    otherNum: counts.otherNum,
    successFileNum,
    successFileSize,
    failFileSize,
  };
}

function stripInternalFields(item, lang) {
  const clean = {
    id: item.id,
    taskId: item.taskId,
    srcPath: item.srcPath,
    dstPath: item.dstPath,
    fileName: item.fileName,
    fileSize: item.fileSize,
    status: item.status,
    type: item.type,
    isPath: item.isPath ?? 0,
    progress: item.progress,
    rapidUpload: item.rapidUpload ?? 0,
    errMsg: localizeText(item.errMsg, lang),
    createTime: item.createTime,
  };
  if (item.retry) {
    clean.retry = {
      ...item.retry,
      errMsg: localizeText(item.retry.errMsg, lang),
    };
  }
  return clean;
}

export function createDemoEngine({
  now = () => Date.now(),
  version = getDemoVersion(),
  enableTimers = true,
  updateMode = "executable",
} = {}) {
  let state = createInitialDemoState({ nowSec: Math.floor(now() / 1000), version, updateMode });
  const activeRuns = new Map();
  const activeRetries = new Map();
  let heartbeatTimer = null;

  const ok = (data = null, msg = "") => ({ code: 200, data, msg });
  const readonly = (lang) => ({
    code: DEMO_READONLY_CODE,
    data: null,
    msg: getDemoText("readonly", lang),
  });
  const fail = (code, msg) => ({ code, data: null, msg });

  function ensureHeartbeat() {
    if (!enableTimers || heartbeatTimer) return;
    if (activeRuns.size === 0 && activeRetries.size === 0) return;
    heartbeatTimer = setInterval(() => {
      advanceAll(now());
      if (activeRuns.size === 0 && activeRetries.size === 0 && heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
    }, 500);
  }

  function stopHeartbeat() {
    if (heartbeatTimer) {
      clearInterval(heartbeatTimer);
      heartbeatTimer = null;
    }
  }

  function advanceRun(run, nowMs) {
    const deltaMs = Math.max(0, nowMs - run.lastTickMs);
    run.lastTickMs = nowMs;
    const elapsedMs = Math.max(0, nowMs - run.startMs);

    if (elapsedMs < run.scanPhaseMs) {
      return;
    }

    if (run.firstSyncMs == null) {
      run.firstSyncMs = run.startMs + run.scanPhaseMs;
    }
    if (elapsedMs >= run.scanFinishMs) {
      run.scanFinish = true;
    }

    // Advance currently running items
    const runningItems = run.items.filter((item) => item.status === 1);
    for (const item of runningItems) {
      item._elapsedMs += deltaMs;
      const pct = Math.min(100, Math.floor((item._elapsedMs / item._durationMs) * 100));
      item.progress = Math.max(1, pct);
      if (item._elapsedMs >= item._durationMs) {
        item.status = 2;
        item.progress = 100;
      }
    }

    // Fill available concurrency slots from waiting queue
    let activeCount = run.items.filter((item) => item.status === 1).length;
    const nowSec = Math.floor(nowMs / 1000);
    for (const item of run.items) {
      if (activeCount >= run.concurrency) break;
      if (item.status === 0) {
        item.status = 1;
        item.progress = Math.max(2, Math.min(18, Math.floor((deltaMs / item._durationMs) * 100) || 4));
        item.createTime = nowSec;
        item._elapsedMs = Math.min(deltaMs, item._durationMs * 0.15);
        activeCount += 1;
      }
    }

    // Check completion
    const allDone = run.items.every((item) => item.status === 2);
    if (allDone) {
      const endSec = Math.floor(nowMs / 1000);
      run.task.status = 2;
      run.task.endTime = endSec;
      run.task.duration = Math.max(1, endSec - run.task.createTime);
      run.task.items = run.items.map((item) => stripInternalFields(item, "zh-CN"));
      activeRuns.delete(run.jobId);
    }
  }

  function advanceRetry(retryRun, nowMs) {
    const deltaMs = Math.max(0, nowMs - retryRun.lastTickMs);
    retryRun.lastTickMs = nowMs;

    let running = retryRun.entries.find((e) => e.state === "running");
    if (running) {
      running.elapsedMs += deltaMs;
      const pct = Math.min(100, Math.floor((running.elapsedMs / running.durationMs) * 100));
      running.item.retry = {
        id: retryRun.retryTaskId,
        status: 1,
        queued: false,
        progress: Math.max(5, pct),
        errMsg: null,
      };
      if (running.elapsedMs >= running.durationMs) {
        running.state = "done";
        running.item.retry = {
          id: retryRun.retryTaskId,
          status: 2,
          queued: false,
          progress: 100,
          errMsg: null,
        };
        running.item.status = 2;
        running.item.progress = 100;
        running.item.errMsg = null;
        running = null;
      }
    }

    if (!running) {
      const next = retryRun.entries.find((e) => e.state === "queued");
      if (next) {
        next.state = "running";
        next.elapsedMs = Math.min(deltaMs, 250);
        next.item.retry = {
          id: retryRun.retryTaskId,
          status: 1,
          queued: false,
          progress: 8,
          errMsg: null,
        };
      }
    }

    if (retryRun.entries.every((e) => e.state === "done")) {
      const remainingFailures = retryRun.sourceTask.items.filter((i) => i.status === 7).length;
      if (remainingFailures === 0 && retryRun.sourceTask.status === 3) {
        retryRun.sourceTask.status = 2;
      }
      activeRetries.delete(retryRun.sourceTask.id);
    }
  }

  function advanceAll(nowMs = now()) {
    for (const run of [...activeRuns.values()]) {
      advanceRun(run, nowMs);
    }
    for (const retryRun of [...activeRetries.values()]) {
      advanceRetry(retryRun, nowMs);
    }
  }

  function startJobSimulation(job) {
    if (activeRuns.has(job.id)) {
      return { started: false, alreadyRunning: true };
    }
    const nowMs = now();
    const nowSec = Math.floor(nowMs / 1000);
    const runIndex = (state.runCounters[job.id] || 0) + 1;
    state.runCounters[job.id] = runIndex;

    const taskId = state.nextTaskId++;
    const blueprint = buildSimulationFilesForJob(job, runIndex);
    const simItems = blueprint.map((entry) => {
      const sizeMb = (entry.fileSize || 0) / (1024 * 1024);
      const durationMs =
        entry.type === 1
          ? 600
          : entry.rapidUpload === 1
            ? 750
            : Math.round(1800 + Math.min(2500, sizeMb * 6));
      return {
        id: state.nextItemId++,
        taskId,
        srcPath: entry.srcPath,
        dstPath: entry.dstPath,
        fileName: entry.fileName,
        fileSize: entry.fileSize,
        status: 0,
        type: entry.type,
        isPath: 0,
        progress: 0,
        rapidUpload: entry.rapidUpload || 0,
        errMsg: null,
        createTime: nowSec,
        _durationMs: durationMs,
        _elapsedMs: 0,
      };
    });

    const task = {
      id: taskId,
      jobId: job.id,
      status: 1,
      errMsg: null,
      fileRetry: false,
      createTime: nowSec,
      runTime: nowSec,
      endTime: null,
      duration: null,
      items: [],
    };
    state.tasks.unshift(task);

    activeRuns.set(job.id, {
      jobId: job.id,
      task,
      startMs: nowMs,
      lastTickMs: nowMs,
      startPhaseMs: 300,
      scanPhaseMs: 1200,
      scanFinishMs: 2400,
      firstSyncMs: null,
      scanFinish: false,
      concurrency: 3,
      items: simItems,
    });

    ensureHeartbeat();
    return { started: true, taskId };
  }

  function abortJobSimulation(jobId) {
    const run = activeRuns.get(jobId);
    if (!run) return false;
    const nowMs = now();
    advanceRun(run, nowMs);
    if (!activeRuns.has(jobId)) return false;

    const endSec = Math.floor(nowMs / 1000);
    for (const item of run.items) {
      if (item.status === 0 || item.status === 1) {
        item.status = 4;
      }
    }
    run.task.status = 7;
    run.task.endTime = endSec;
    run.task.duration = Math.max(1, endSec - run.task.createTime);
    run.task.items = run.items.map((item) => stripInternalFields(item, "zh-CN"));
    activeRuns.delete(jobId);
    return true;
  }

  function startRetrySimulation(taskId, itemId = null) {
    const task = state.tasks.find((t) => t.id === Number(taskId));
    if (!task) return { id: null, count: 0 };

    const targets = task.items.filter((item) => {
      if (item.status !== 7 || item.isPath) return false;
      if (item.retry && item.retry.status < 2) return false;
      if (itemId != null && item.id !== Number(itemId)) return false;
      return true;
    });
    if (targets.length === 0) return { id: null, count: 0 };

    const nowMs = now();
    let retryRun = activeRetries.get(task.id);
    if (!retryRun) {
      retryRun = {
        retryTaskId: state.nextTaskId++,
        sourceTask: task,
        lastTickMs: nowMs,
        entries: [],
      };
      activeRetries.set(task.id, retryRun);
    }

    for (const item of targets) {
      item.retry = {
        id: retryRun.retryTaskId,
        status: 0,
        queued: true,
        progress: 0,
        errMsg: null,
      };
      retryRun.entries.push({
        item,
        state: "queued",
        elapsedMs: 0,
        durationMs: 2200,
      });
    }

    ensureHeartbeat();
    return { id: retryRun.retryTaskId, count: targets.length };
  }

  function buildCurrentSnapshot(run, statusFilter, lang, pageNum = null, pageSize = null) {
    const nowMs = now();
    const elapsedMs = Math.max(0, nowMs - run.startMs);
    const isStarting = elapsedMs < (run.startPhaseMs || 0);
    const isScanningOnly = run.firstSyncMs == null;

    if (statusFilter != null && statusFilter !== "") {
      const targetStatus = Number(statusFilter);
      const paginated = pageNum != null && pageNum !== "" && pageSize != null && pageSize !== "";
      const list = isScanningOnly
        ? []
        : run.items
            .filter((item) => {
              if (targetStatus === -1) return ![0, 1, 2, 7].includes(item.status);
              return item.status === targetStatus;
            })
            .map((item) => stripInternalFields(item, lang));
      if (paginated) {
        const size = Math.max(1, Number(pageSize));
        const page = Math.max(1, Number(pageNum));
        const start = (page - 1) * size;
        return {
          dataList: list.slice(start, start + size),
          count: list.length,
        };
      }
      return list;
    }

    const num = { wait: 0, running: 0, success: 0, fail: 0, other: 0 };
    const size = { wait: 0, running: 0, success: 0, fail: 0, other: 0 };
    let rapidUploadBytes = 0;

    if (!isScanningOnly) {
      for (const item of run.items) {
        const bytes = item.type === 1 ? 0 : Number(item.fileSize) || 0;
        if (item.status === 0) {
          num.wait += 1;
          size.wait += bytes;
        } else if (item.status === 1) {
          num.running += 1;
          size.running += bytes;
        } else if (item.status === 2) {
          num.success += 1;
          size.success += bytes;
          if (item.rapidUpload === 1) rapidUploadBytes += bytes;
        } else if (item.status === 7) {
          num.fail += 1;
          size.fail += bytes;
        } else {
          num.other += 1;
          size.other += bytes;
        }
      }
    }

    const doingTask = isScanningOnly
      ? []
      : run.items.filter((item) => item.status === 1).map((item) => stripInternalFields(item, lang));

    const createTime = run.task.createTime;
    const duration = Math.max(0, Math.floor((nowMs - run.startMs) / 1000));
    const firstSync = run.firstSyncMs != null ? Math.floor(run.firstSyncMs / 1000) : null;
    const syncDuration = run.firstSyncMs != null ? Math.max(0.2, (nowMs - run.firstSyncMs) / 1000) : 0;

    return {
      ...(isStarting ? { starting: true } : {}),
      scanFinish: run.scanFinish,
      fileRetry: false,
      doingTask,
      createTime,
      duration,
      syncDuration,
      firstSync,
      rapidUploadBytes,
      num,
      size,
    };
  }

  function getGroupOverview(includeJobs, lang) {
    const counts = new Map();
    let ungroupedCount = 0;
    for (const job of state.jobs) {
      if (job.groupId == null) {
        ungroupedCount += 1;
      } else {
        counts.set(job.groupId, (counts.get(job.groupId) || 0) + 1);
      }
    }
    const result = {
      totalCount: state.jobs.length,
      ungroupedCount,
      groups: state.groups.map((group) => ({
        id: group.id,
        name: localizeText(group.name, lang),
        sortOrder: group.sortOrder,
        createTime: group.createTime,
        jobCount: counts.get(group.id) || 0,
      })),
    };
    if (includeJobs) {
      result.jobs = state.jobs.map((job) => ({
        id: job.id,
        remark: localizeText(job.remark, lang),
        srcPath: job.srcPath,
        dstPath: job.dstPath,
        groupId: job.groupId,
      }));
    }
    return result;
  }

  function handleRequest({ method = "get", url = "", params = {}, data = null, headers = {} }) {
    const verb = String(method || "get").toLowerCase();
    const lang = headers["Accept-Language"] || headers["accept-language"] || "zh-CN";
    const body = parseJsonBody(data);

    // Strip /svr prefix and query string
    let path = String(url || "");
    const queryIdx = path.indexOf("?");
    const mergedParams = { ...(params || {}) };
    if (queryIdx !== -1) {
      const qs = new URLSearchParams(path.slice(queryIdx + 1));
      for (const [k, v] of qs.entries()) {
        if (!(k in mergedParams)) mergedParams[k] = v;
      }
      path = path.slice(0, queryIdx);
    }
    if (path.startsWith("/svr")) path = path.slice(4);
    if (!path.startsWith("/")) path = `/${path}`;

    advanceAll(now());

    // 1. Auth endpoints
    if (path === "/noAuth/login") {
      if (verb === "post") {
        state.authenticated = true;
        return ok(clone(state.user), getDemoText("loginSuccess", lang));
      }
      if (verb === "delete") {
        state.authenticated = false;
        return ok(null, getDemoText("logoutSuccess", lang));
      }
      return readonly(lang);
    }

    if (!state.authenticated) {
      return fail(401, getDemoText("readonly", lang));
    }

    // 2. User endpoints
    if (path === "/user") {
      if (verb === "get") return ok(clone(state.user));
      return readonly(lang);
    }

    // 3. Job groups
    if (path === "/job/groups") {
      if (verb === "get") {
        const includeJobs = ["1", "true"].includes(String(mergedParams.includeJobs ?? "").toLowerCase());
        return ok(getGroupOverview(includeJobs, lang));
      }
      return readonly(lang);
    }

    // 4. Job links
    if (path === "/job/links") {
      if (verb === "get") {
        if (mergedParams.id != null && mergedParams.id !== "") {
          const linkId = Number(mergedParams.id);
          const page = Math.max(1, Number(mergedParams.page) || 1);
          const allLogs = (state.jobLinkLogs[linkId] || []).map((row) => ({
            ...row,
            detail: localizeText(row.detail, lang),
          }));
          const start = (page - 1) * 20;
          return ok({ rows: allLogs.slice(start, start + 20), count: allLogs.length });
        }
        return ok({
          jobs: state.jobs.map((job) => ({
            id: job.id,
            remark: localizeText(job.remark, lang),
          })),
          rules: state.jobLinks.map((rule) => ({ ...rule, targets: [...rule.targets] })),
        });
      }
      return readonly(lang);
    }

    // 5. Engines (AList / OpenList / TaoSync)
    if (path === "/alist") {
      if (verb === "get") {
        if (mergedParams.alistId != null && mergedParams.path != null) {
          const tree = state.directoryTree[Number(mergedParams.alistId)] || {};
          const children = tree[normalizePath(mergedParams.path)] || [];
          return ok(children.map((name) => ({ path: name })));
        }
        return ok(
          state.engines.map((engine) => {
            const remark = localizeText(engine.remark, lang);
            if (engine.engineType === "taosync") {
              return {
                ...engine,
                remark,
                displayName: "TaoSync",
                directoryCount: state.mounts.filter((m) => m.engineId === engine.id).length,
              };
            }
            return {
              ...engine,
              remark,
              displayName: remark || engine.url,
            };
          }),
        );
      }
      return readonly(lang);
    }

    // 6. Built-in storage mounts & read-only directory browsing
    if (path === "/storage") {
      if (verb === "get") {
        const action = mergedParams.action;
        if (action === "localBrowse") {
          const requested = mergedParams.path || "/volume1";
          const demoRoots = [
            { name: "/volume1", path: "/volume1" },
            { name: "/mnt", path: "/mnt" },
            { name: "/data", path: "/data" },
          ];
          const localMap = {
            "/volume1": {
              path: "/volume1",
              parent: "/",
              roots: demoRoots,
              directories: [
                { name: "photos", path: "/volume1/photos" },
                { name: "documents", path: "/volume1/documents" },
                { name: "media", path: "/volume1/media" },
              ],
            },
            "/volume1/photos": {
              path: "/volume1/photos",
              parent: "/volume1",
              roots: demoRoots,
              directories: [
                { name: "2026", path: "/volume1/photos/2026" },
                { name: "WorkDocs", path: "/volume1/photos/WorkDocs" },
                { name: "Archive2024", path: "/volume1/photos/Archive2024" },
              ],
            },
          };
          return ok(
            localMap[requested] || {
              path: requested,
              parent: requested === "/" ? null : "/",
              roots: demoRoots,
              directories: [],
            },
          );
        }
        if (action === "smbDiscover") {
          return ok([
            { address: "192.168.10.20", name: "Home-NAS" },
            { address: "192.168.10.35", name: "Media-Vault" },
          ]);
        }
        if ("types" in mergedParams) {
          return ok(["local", "smb", "ftp", "sftp", "webdav", "aliyun", "s3", "crypt"]);
        }
        const engineId = Number(mergedParams.engineId);
        return ok(clone(state.mounts.filter((m) => m.engineId === engineId)));
      }

      if (verb === "post") {
        const action = body.action;
        if (action === "fileList") {
          const key = normalizeNoTrailingSlash(body.path);
          return ok(clone(state.cloudFiles[key] || []));
        }
        if (action === "smbShares") {
          return ok([
            { name: "Media", comment: "Family Media Library" },
            { name: "Backups", comment: "NAS Backups" },
          ]);
        }
        if (action === "sftpTest") {
          const cfg = body.config && typeof body.config === "object" ? body.config : {};
          const matchedMount = body.mountId != null ? state.mounts.find((m) => m.id === Number(body.mountId)) : null;
          const rawRoot = String(cfg.root_path ?? "").trim();
          const rootPath = rawRoot
            ? normalizeNoTrailingSlash(rawRoot)
            : normalizeNoTrailingSlash(matchedMount?.config?.root_path || "/srv/backups");
          const fingerprint =
            String(cfg.host_key_fingerprint ?? "").trim() ||
            matchedMount?.config?.host_key_fingerprint ||
            "SHA256:demoFingerprint9xQ2mK7vL3nP8wR1tY5uZ";
          const rootName = rootPath === "/" ? "/" : rootPath.split("/").pop();
          const childPrefix = rootPath === "/" ? "" : rootPath;
          return ok({
            fingerprint,
            rootPath,
            directories: [
              { name: rootName, path: rootPath },
              { name: "daily", path: `${childPrefix}/daily` },
              { name: "weekly", path: `${childPrefix}/weekly` },
              { name: "configs", path: `${childPrefix}/configs` },
            ],
          });
        }
        if (action === "s3Test") {
          const cfg = body.config && typeof body.config === "object" ? body.config : {};
          const matchedMount = body.mountId != null ? state.mounts.find((m) => m.id === Number(body.mountId)) : null;
          const rawRoot = String(cfg.root_path ?? "").trim();
          const rootPath = rawRoot
            ? normalizeNoTrailingSlash(rawRoot)
            : normalizeNoTrailingSlash(matchedMount?.config?.root_path || "/");
          const endpoint =
            String(cfg.endpoint ?? "").trim() ||
            matchedMount?.config?.endpoint ||
            "https://demo-account.r2.cloudflarestorage.com";
          return ok({
            rootPath,
            endpoint,
          });
        }
        if (action === "webdavTest") {
          const cfg = body.config && typeof body.config === "object" ? body.config : {};
          const matchedMount = body.mountId != null ? state.mounts.find((m) => m.id === Number(body.mountId)) : null;
          const rawRoot = String(cfg.root_path ?? "").trim();
          const rootPath = rawRoot
            ? normalizeNoTrailingSlash(rawRoot)
            : normalizeNoTrailingSlash(matchedMount?.config?.root_path || "/");
          const url =
            String(cfg.url ?? "").trim().replace(/\/+$/, "") ||
            matchedMount?.config?.url ||
            "https://cloud.demo.taosync.local/remote.php/dav/files/demo";
          return ok({
            rootPath,
            url,
          });
        }
        if (action === "remoteBrowse" || action === "sftpBrowse") {
          if (body.driverType === "webdav") {
            return ok({
              path: body.path || "/",
              directories: [
                { name: "TaoSync", path: "/TaoSync" },
                { name: "Documents", path: "/Documents" },
                { name: "Notes", path: "/Notes" },
              ],
            });
          }
          return ok({
            path: body.path || "/",
            directories: [
              { name: "backup", path: "/backup" },
              { name: "vault", path: "/vault" },
              { name: "daily", path: "/daily" },
            ],
          });
        }
        if (action === "aliyunBrowse") {
          return ok({
            directories: [
              { id: "demo-f1", name: "FamilyPhotos", path: "/FamilyPhotos" },
              { id: "demo-f2", name: "Inbox", path: "/Inbox" },
              { id: "demo-f3", name: "ServerBackup", path: "/ServerBackup" },
            ],
          });
        }
        return readonly(lang);
      }

      return readonly(lang);
    }

    // 7. Jobs, task history, task details, and live simulation
    if (path === "/job") {
      if (verb === "get") {
        if (mergedParams.id != null && mergedParams.id !== "") {
          const jobId = Number(mergedParams.id);
          if ("current" in mergedParams) {
            const run = activeRuns.get(jobId);
            if (!run) return ok(null);
            return ok(
              buildCurrentSnapshot(
                run,
                mergedParams.status,
                lang,
                mergedParams.pageNum,
                mergedParams.pageSize,
              ),
            );
          }
          // Task history list for a job
          const jobTasks = state.tasks
            .filter((t) => t.jobId === jobId)
            .sort((a, b) => b.id - a.id)
            .map((task) => {
              const run = activeRuns.get(jobId);
              const isThisActive = run && run.task.id === task.id;
              const liveItems = isThisActive
                ? run.firstSyncMs == null
                  ? []
                  : run.items
                : task.items;
              const counts = countItems(liveItems);
              const row = {
                id: task.id,
                jobId: task.jobId,
                status: task.status,
                errMsg: localizeText(task.errMsg, lang),
                fileRetry: Boolean(task.fileRetry),
                runTime: task.runTime,
                createTime: task.createTime,
                endTime: task.endTime ?? null,
                duration: task.duration ?? null,
                ...counts,
              };
              if (task.status > 1) {
                row.fileStats = computeFileStats(task.items);
              }
              return row;
            });
          return ok(paginate(jobTasks, mergedParams.pageNum, mergedParams.pageSize));
        }

        if (mergedParams.taskId != null && mergedParams.taskId !== "") {
          const taskId = Number(mergedParams.taskId);
          const task = state.tasks.find((t) => t.id === taskId);
          if (!task) return ok({ dataList: [], count: 0 });
          const activeRun = activeRuns.get(task.jobId);
          const rawItems =
            activeRun && activeRun.task.id === taskId
              ? activeRun.firstSyncMs == null
                ? []
                : activeRun.items
              : task.items;
          let rows = rawItems.map((item) => stripInternalFields(item, lang));
          if (mergedParams.status != null && mergedParams.status !== "") {
            const statusVal = Number(mergedParams.status);
            rows = rows.filter((item) => item.status === statusVal);
          }
          if (mergedParams.type != null && mergedParams.type !== "") {
            const typeVal = Number(mergedParams.type);
            rows = rows.filter((item) => item.type === typeVal);
          }
          if (Number(mergedParams.rapidUpload) === 1) {
            rows = rows.filter((item) => item.rapidUpload === 1);
          }
          return ok(paginate(rows, mergedParams.pageNum, mergedParams.pageSize));
        }

        // Job list
        const groupMap = new Map(state.groups.map((g) => [g.id, localizeText(g.name, lang)]));
        let list = state.jobs;
        const gf = mergedParams.groupId;
        if (gf === "ungrouped") {
          list = list.filter((j) => j.groupId == null);
        } else if (gf != null && gf !== "" && gf !== "all") {
          const gid = Number(gf);
          if (!Number.isNaN(gid)) {
            list = list.filter((j) => j.groupId === gid);
          }
        }
        const decorated = list.map((job) => {
          const latestTask = state.tasks.find((t) => t.jobId === job.id) || null;
          return {
            ...job,
            remark: localizeText(job.remark, lang),
            groupName: job.groupId != null ? groupMap.get(job.groupId) || null : null,
            lastTask: summarizeLastTask(latestTask, lang),
          };
        });
        return ok({ ...paginate(decorated, mergedParams.pageNum, mergedParams.pageSize), schedulerTimezone: state.schedulerTimezone });
      }

      if (verb === "put") {
        // Retry failed files in task history / detail
        if (body.action === "retryFile") {
          const res = startRetrySimulation(body.taskId, body.itemId);
          return ok(res, getDemoText("retrySubmitted", lang));
        }
        if (body.action === "retryAll") {
          const res = startRetrySimulation(body.taskId, null);
          return ok(res, getDemoText("retrySubmitted", lang));
        }
        // Manual execute single job or batch execute
        if (body.pause === null) {
          if (body.id != null) {
            const job = state.jobs.find((j) => j.id === Number(body.id));
            if (!job) return fail(500, getDemoText("notFound", lang));
            if (job.enable !== 1) return fail(500, getDemoText("disabledRun", lang));
            const res = startJobSimulation(job);
            return ok(
              { taskId: res.taskId ?? null },
              getDemoText(res.alreadyRunning ? "alreadyRunning" : "runStarted", lang),
            );
          }
          // Run all (or group)
          let targets = state.jobs.filter((j) => j.enable === 1);
          if (body.groupId === "ungrouped") {
            targets = targets.filter((j) => j.groupId == null);
          } else if (body.groupId != null && body.groupId !== "" && body.groupId !== "all") {
            targets = targets.filter((j) => j.groupId === Number(body.groupId));
          }
          for (const job of targets) {
            startJobSimulation(job);
          }
          return ok({ count: targets.length }, getDemoText("runAllStarted", lang));
        }
        // Abort currently running simulated job
        if (body.pause === true && body.abort === true && body.id != null) {
          const aborted = abortJobSimulation(Number(body.id));
          if (!aborted) return fail(500, getDemoText("noRunningTask", lang));
          return ok(null, getDemoText("abortSent", lang));
        }
        // Enable / disable jobs is blocked in demo mode
        return readonly(lang);
      }

      // POST (add/edit job) and DELETE (delete job / task) are blocked
      return readonly(lang);
    }

    // 8. Notifications (including channel tests) are read-only in the demo.
    if (path === "/notify") {
      if (verb === "get") {
        return ok(
          state.notifications.map((n) => {
            const item = { ...n, remark: localizeText(n.remark, lang) };
            if (n.method === 9) {
              const { spt, notSendNull } = JSON.parse(n.params);
              item.params = JSON.stringify({ spt: "", sptConfigured: Boolean(spt), notSendNull });
            }
            return item;
          }),
        );
      }
      return readonly(lang);
    }

    // 9. Settings & Program update
    if (path === "/settings") {
      if (verb === "get") return ok(clone(state.settings));
      return readonly(lang);
    }

    if (path === "/settings/api-key") {
      if (verb === "get") {
        const scope = mergedParams.scope === "execute" ? "execute" : "general";
        return ok({ enabled: Boolean(state.apiKeys[scope]?.enabled) });
      }
      return readonly(lang);
    }

    if (path === "/settings/https") {
      if (verb === "get") return ok(clone(state.httpsStatus));
      return readonly(lang);
    }

    if (path === "/settings/update") {
      if (verb === "get") return ok(clone(state.updateInfo));
      return readonly(lang);
    }

    if (path === "/settings/update/online") {
      if (verb === "get") {
        return ok({
          id: null,
          phase: "idle",
          mode: null,
          requestedVersion: null,
          version: null,
          channel: null,
          requestedSource: null,
          source: null,
          latencyMs: null,
          downloadedBytes: 0,
          totalBytes: null,
          installStatus: null,
          installDetail: null,
          packageReady: false,
          packageFilename: null,
          digest: null,
          errorKey: null,
          errorDetails: null,
        });
      }
      return readonly(lang);
    }

    if (path === "/settings/update/releases") {
      if (verb === "get") return ok(clone(state.updateReleases));
      return readonly(lang);
    }

    if (path === "/settings/update/check") {
      if (verb === "get") {
        return ok({
          currentVersion: state.updateInfo.version,
          latestVersion: state.updateReleases.latestVersion,
          hasUpdate: Boolean(state.updateReleases.hasUpdate),
          checked: true,
        });
      }
      return readonly(lang);
    }

    if (path.startsWith("/settings/update/")) {
      return readonly(lang);
    }

    // Default fallback: block unknown write requests, empty ok for unknown GET
    if (verb !== "get") {
      return readonly(lang);
    }
    return ok(null);
  }

  function reset() {
    stopHeartbeat();
    activeRuns.clear();
    activeRetries.clear();
    state = createInitialDemoState({ nowSec: Math.floor(now() / 1000), version, updateMode });
  }

  return {
    handleRequest,
    advanceAll,
    reset,
    stopHeartbeat,
    getActiveRunCount: () => activeRuns.size,
  };
}
