"""TaoSync OpenList & Aliyun Drive (QoS) stress benchmark runner.

Each (target, scenario) runs in an isolated child Python process against an
isolated mock HTTP/1.1 server process (sim_server.py) and an empty temporary
working directory so measurements never pollute the repository or leak state
between runs.

Examples:
    # Run all 6 full stress scenarios on the current workspace
    python doc/压测/run_stress_test.py

    # Run a fast lightweight CLI profile (~20s)
    python doc/压测/run_stress_test.py --quick

    # Run specific scenario(s)
    python doc/压测/run_stress_test.py --scenario aliyun_multidir --scenario aliyun_multitarget

    # Compare current working tree against previous git commits
    python doc/压测/run_stress_test.py --scenario aliyun_multidir --target . --target HEAD --target f98b648a

    # Measure pure wall-clock throughput without tracemalloc overhead
    python doc/压测/run_stress_test.py --scenario aliyun_soak --no-tracemalloc
"""

import argparse
import ctypes
import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.request import Request, urlopen


REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_SCRIPT = Path(__file__).resolve().parent / "sim_server.py"

SCENARIO_NAMES = (
    "openlist_large",
    "openlist_soak",
    "aliyun_multidir",
    "aliyun_flat_thrash",
    "aliyun_multitarget",
    "aliyun_soak",
)


# ---------------------------------------------------------------------------
# Cross-platform helpers
# ---------------------------------------------------------------------------

def enable_high_res_timer():
    if os.name == "nt":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass


if os.name == "nt":
    class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.windll.kernel32
    _kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    _psapi = ctypes.windll.psapi
    _psapi.GetProcessMemoryInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_PROCESS_MEMORY_COUNTERS_EX),
        ctypes.c_ulong,
    ]
    _psapi.GetProcessMemoryInfo.restype = ctypes.c_int


def process_rss_mb():
    """Return (current_rss_mb, peak_rss_mb) for the current Python process."""
    if os.name == "nt":
        pmc = _PROCESS_MEMORY_COUNTERS_EX()
        pmc.cb = ctypes.sizeof(pmc)
        handle = _kernel32.GetCurrentProcess()
        if _psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            return pmc.WorkingSetSize / (1024 * 1024), pmc.PeakWorkingSetSize / (1024 * 1024)
        return 0.0, 0.0
    if sys.platform.startswith("linux"):
        rss = peak = 0.0
        try:
            with open("/proc/self/status", "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        rss = int(line.split()[1]) / 1024.0
                    elif line.startswith("VmHWM:"):
                        peak = int(line.split()[1]) / 1024.0
            return rss, peak or rss
        except OSError:
            pass
    try:
        import resource
        raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        mb = raw / (1024 * 1024) if sys.platform == "darwin" else raw / 1024.0
        return mb, mb
    except Exception:
        return 0.0, 0.0


@contextmanager
def isolated_workdir():
    """Create a temporary directory and always restore cwd before cleanup (Windows-safe)."""
    orig = os.getcwd()
    tmpdir = tempfile.mkdtemp(prefix="taosync_stress_")
    try:
        yield tmpdir
    finally:
        os.chdir(orig)
        shutil.rmtree(tmpdir, ignore_errors=True)


class ServerProcess:
    def __init__(self, mode, config):
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(SERVER_SCRIPT), mode, json.dumps(config)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read()
            raise RuntimeError(f"mock server failed to start: {err}")
        self.port = json.loads(line)["port"]
        self.url = f"http://127.0.0.1:{self.port}"

    def stats(self):
        with urlopen(self.url + "/__stats__", timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def bump(self, run_idx):
        req = Request(
            self.url + "/__bump__",
            data=json.dumps({"run_idx": run_idx}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def close(self):
        try:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# TaoSync bootstrap helpers (executed inside isolated child worker process)
# ---------------------------------------------------------------------------

def bootstrap_taosync(repo_root, tmpdir):
    # Prevent Windows registry proxy lookups on loopback requests
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"
    sys.path.insert(0, str(repo_root))
    os.chdir(tmpdir)
    os.makedirs(os.path.join(tmpdir, "data"), exist_ok=True)
    db_path = os.path.join(tmpdir, "data", "taoSync.db")

    from common import config as app_config, locales, sqlBase, sqlInit
    cfg = {
        "db": {"dbname": db_path},
        "server": {
            "passwdStr": "stress-secret-key",
            "password": "admin",
            "port": 18023,
            "expires": 2,
            "log_level": 4,
            "console_level": 4,
            "log_save": 7,
            "task_save": 0,
            "timeout": 0,
            "anonymous_stats": False,
            "source_full_scan_days": 15,
            "aliyun_auth_server": "https://taoapi.dr34m.cn",
        },
    }
    app_config.sysConfig = cfg
    app_config.getConfig = lambda: cfg
    sqlBase.getConfig = lambda: cfg
    if hasattr(sqlInit, "getConfig"):
        sqlInit.getConfig = lambda: cfg
    locales.initLang()
    sqlInit.init_sql()

    # Disable outbound anonymous telemetry reporting if present
    try:
        from service.syncJob import taskService
        if hasattr(taskService, "syncStats") and hasattr(taskService.syncStats, "report"):
            taskService.syncStats.report = lambda *args, **kwargs: None
    except Exception:
        pass
    return cfg, db_path


def run_job_sync(job_id, *, poll_ui=True, poll_interval=0.05, poll_status=7):
    from service.syncJob import jobService, taskService
    client = jobService.getJobClientById(job_id)

    status_latencies = []
    cu_latencies = []
    current_calls = 0
    stop_poll = threading.Event()

    def ui_poller():
        nonlocal current_calls
        i = 0
        while not stop_poll.is_set():
            task = client.currentJobTask
            if task is not None:
                try:
                    jobService.getJobCurrent(job_id)
                    current_calls += 1

                    t1 = time.perf_counter()
                    try:
                        jobService.getJobCurrent(job_id, poll_status, pageNum=1, pageSize=20)
                    except TypeError:
                        jobService.getJobCurrent(job_id, poll_status)
                    status_latencies.append((time.perf_counter() - t1) * 1000.0)

                    if i % 5 == 0 and getattr(task, "taskId", None):
                        t2 = time.perf_counter()
                        taskService.getCuTaskNum(task.taskId)
                        cu_latencies.append((time.perf_counter() - t2) * 1000.0)
                    i += 1
                except Exception:
                    pass
            stop_poll.wait(poll_interval)

    poller = None
    if poll_ui:
        poller = threading.Thread(target=ui_poller, daemon=True)
        poller.start()

    t_start = time.perf_counter()
    client.doJob()
    while client.jobDoing or client.currentJobTask is not None:
        time.sleep(0.005)
    elapsed = time.perf_counter() - t_start

    stop_poll.set()
    if poller is not None:
        poller.join(2)
    return elapsed, {
        "current_calls": current_calls,
        "avg_status_ms": round(sum(status_latencies) / len(status_latencies), 2) if status_latencies else 0.0,
        "max_status_ms": round(max(status_latencies), 2) if status_latencies else 0.0,
        "max_cu_num_ms": round(max(cu_latencies), 2) if cu_latencies else 0.0,
    }


def _patch_aliyun_client_qos(qos_scale):
    from service.storage.drivers import aliyun
    orig = aliyun.AliyunDriveDriver._wait_rate

    def scaled_wait_rate(self, kind):
        interval = {
            "list": 1.0 / (3.9 * qos_scale),
            "link": 1.0 / (0.9 * qos_scale),
            "other": 1.0 / (14.9 * qos_scale),
        }[kind]
        with aliyun._GLOBAL_RATE_LOCK:
            state = aliyun._GLOBAL_RATE_STATES.setdefault(
                self.rate_key + ":" + kind, {"last": 0.0, "lock": threading.Lock()}
            )
        with state["lock"]:
            delay = interval - (time.monotonic() - state["last"])
            if delay > 0:
                time.sleep(delay)
            state["last"] = time.monotonic()

    aliyun.AliyunDriveDriver._wait_rate = scaled_wait_rate
    return orig


def _setup_builtin_aliyun_mounts(server_url, drive_specs, local_mounts, *, rapid_upload=False, cache_days=0):
    from mapper import alistMapper, storageMapper
    from service.engine import engineService

    engines = alistMapper.getAlistList()
    taosync_id = next(e["id"] for e in engines if e.get("engineType") == "taosync")
    for name, root_path, concurrency in local_mounts:
        os.makedirs(root_path, exist_ok=True)
        storageMapper.addMount({
            "engineId": taosync_id,
            "name": name,
            "driverType": "local",
            "config": {"root_path": root_path},
            "enabled": 1,
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })
    for name, drive_id, concurrency in drive_specs:
        storageMapper.addMount({
            "engineId": taosync_id,
            "name": name,
            "driverType": "aliyun",
            "config": {
                "auth_mode": "direct",
                "client_id": f"cid-{drive_id}",
                "client_secret": "csec",
                "refresh_token": f"rt-{drive_id}",
                "access_token": "tok-valid",
                "expires_at": time.time() + 7200,
                "drive_type": "resource",
                "drive_id": drive_id,
                "root_folder_id": "root",
                "api_url": server_url,
                "rapid_upload": rapid_upload,
                "remove_way": "delete",
            },
            "enabled": 1,
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })
    engineService.invalidateClient(taosync_id)
    return taosync_id


def _add_job(jobMapper, engine_id, remark, src, dst, *, source_mode=0, method=0):
    return jobMapper.addJob({
        "enable": 1,
        "remark": remark,
        "srcPath": src,
        "dstPath": dst,
        "alistId": engine_id,
        "useCacheT": 0,
        "scanIntervalT": 0,
        "useCacheS": 0,
        "scanIntervalS": 0,
        "method": method,
        "sourceMode": source_mode,
        "interval": 60,
        "isCron": 2,
        "year": None,
        "month": None,
        "day": None,
        "week": None,
        "day_of_week": None,
        "hour": None,
        "minute": None,
        "second": None,
        "start_date": None,
        "end_date": None,
        "exclude": None,
        "minFileSize": None,
        "maxFileSize": None,
        "groupId": None,
    })


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

def scenario_openlist_large(repo_root, *, quick=False, use_tracemalloc=True):
    num_dirs = 8 if quick else 50
    files_per_dir = 30 if quick else 120
    fail_every = 100 if quick else 2000
    total_files = num_dirs * files_per_dir

    with isolated_workdir() as tmpdir:
        bootstrap_taosync(repo_root, tmpdir)
        from mapper import alistMapper, jobMapper
        from service.engine import engineService
        from service.syncJob import jobService

        srv = ServerProcess("openlist", {
            "num_dirs": num_dirs,
            "files_per_dir": files_per_dir,
            "list_delay": 0.0005 if quick else 0.001,
            "copy_delay": 0.001 if quick else 0.002,
            "fail_every": fail_every,
            "async_copy": False,
        })
        try:
            engine_id = alistMapper.addAlist({
                "remark": "mock-ol", "url": srv.url, "userName": "admin", "token": "tok",
            })
            engineService.updateCopyConcurrency(engine_id, 25)
            job_id = _add_job(jobMapper, engine_id, "ol-large", "/src/", "/dst-a/")
            jobService.initJob()

            gc.collect()
            if use_tracemalloc:
                tracemalloc.start()
            rss0, _ = process_rss_mb()

            elapsed, poll_stats = run_job_sync(job_id, poll_ui=True, poll_interval=0.05, poll_status=7)

            peak_mem = after_gc = None
            if use_tracemalloc:
                _, peak_mem = tracemalloc.get_traced_memory()
            rss1, peak_rss = process_rss_mb()
            gc.collect()
            if use_tracemalloc:
                after_gc, _ = tracemalloc.get_traced_memory()
                tracemalloc.stop()

            ol_client = engineService.getClientById(engine_id)
            sess = getattr(ol_client, "session", None)
            cookies = len(sess.cookies) if sess is not None else 0
            engineService.invalidateClient(engine_id)
            st = srv.stats()

            return {
                "scenario": f"openlist_large ({total_files} files + fail-tab UI poll)",
                "elapsed_s": round(elapsed, 2),
                "peak_tracemalloc_mb": round(peak_mem / 1024 / 1024, 2) if peak_mem is not None else None,
                "retained_after_gc_mb": round(after_gc / 1024 / 1024, 2) if after_gc is not None else None,
                "rss_delta_mb": round(rss1 - rss0, 2),
                "peak_rss_mb": round(peak_rss, 2),
                "tcp_connections": st["tcp_connections"],
                "cookies_leaked": cookies,
                "poll_stats": poll_stats,
            }
        finally:
            srv.close()


def scenario_openlist_soak(repo_root, *, quick=False, use_tracemalloc=True):
    num_dirs = 4 if quick else 15
    files_per_dir = 20 if quick else 70
    num_runs = 2 if quick else 4
    total_per_run = num_dirs * files_per_dir

    with isolated_workdir() as tmpdir:
        bootstrap_taosync(repo_root, tmpdir)
        from mapper import alistMapper, jobMapper
        from service.engine import engineService
        from service.syncJob import jobClient, jobService

        srv = ServerProcess("openlist", {
            "num_dirs": num_dirs,
            "files_per_dir": files_per_dir,
            "list_delay": 0.0005,
            "copy_delay": 0.001,
            "fail_every": 0,
            "async_copy": True,
        })
        orig_wait = jobClient.CopyItem.waitForChange
        jobClient.CopyItem.waitForChange = lambda self, interval: time.sleep(0.001)
        try:
            engine_id = alistMapper.addAlist({
                "remark": "mock-ol-soak", "url": srv.url, "userName": "admin", "token": "tok",
            })
            engineService.updateCopyConcurrency(engine_id, 25)
            job_id = _add_job(jobMapper, engine_id, "ol-soak", "/src/", "/dst-a/", source_mode=1)
            jobService.initJob()

            gc.collect()
            if use_tracemalloc:
                tracemalloc.start()
            runs = []
            for run_idx in range(1, num_runs + 1):
                srv.bump(run_idx)
                if run_idx == max(2, num_runs - 1):
                    engineService.invalidateClient(engine_id)
                if use_tracemalloc:
                    tracemalloc.reset_peak()
                elapsed, _ = run_job_sync(job_id, poll_ui=True, poll_interval=0.05, poll_status=2)
                peak = cur = None
                if use_tracemalloc:
                    _, peak = tracemalloc.get_traced_memory()
                gc.collect()
                if use_tracemalloc:
                    cur, _ = tracemalloc.get_traced_memory()
                rss, _ = process_rss_mb()
                runs.append({
                    "run": run_idx,
                    "elapsed_s": round(elapsed, 2),
                    "peak_mb": round(peak / 1024 / 1024, 2) if peak is not None else None,
                    "after_gc_mb": round(cur / 1024 / 1024, 2) if cur is not None else None,
                    "rss_mb": round(rss, 2),
                })
            if use_tracemalloc:
                tracemalloc.stop()
            engineService.invalidateClient(engine_id)
            st = srv.stats()
            growth = (
                round(runs[-1]["after_gc_mb"] - runs[0]["after_gc_mb"], 2)
                if use_tracemalloc and runs[0]["after_gc_mb"] is not None
                else None
            )
            return {
                "scenario": f"openlist_soak ({num_runs} runs x {total_per_run} files, sourceMode=1)",
                "elapsed_s": round(sum(r["elapsed_s"] for r in runs), 2),
                "avg_run_s": round(sum(r["elapsed_s"] for r in runs) / len(runs), 2),
                "peak_tracemalloc_mb": max(r["peak_mb"] for r in runs) if use_tracemalloc else None,
                "growth_run1_to_last_mb": growth,
                "tcp_connections": st["tcp_connections"],
                "remaining_tasks": st.get("remaining_tasks", 0),
                "uncancelled_orphans": st.get("uncancelled_orphans", 0),
                "runs": runs,
            }
        finally:
            jobClient.CopyItem.waitForChange = orig_wait
            srv.close()


def scenario_aliyun_multidir(repo_root, *, quick=False, use_tracemalloc=True):
    num_dirs = 40 if quick else 1250
    qos_scale = 80.0 if quick else 60.0

    with isolated_workdir() as tmpdir:
        bootstrap_taosync(repo_root, tmpdir)
        from mapper import jobMapper
        from service.engine import engineService
        from service.storage.drivers import aliyun
        from service.syncJob import jobService

        srv = ServerProcess("aliyun", {
            "drive_ids": ["drv-1"],
            "qos_scale": qos_scale,
            "bulky_json": True,
            "preset": "multidir",
            "num_dirs": num_dirs,
        })
        src_root = os.path.join(tmpdir, "local_src")
        for d in range(num_dirs):
            ldir = os.path.join(src_root, f"d_{d:04d}")
            os.makedirs(ldir, exist_ok=True)
            with open(os.path.join(ldir, "keep.txt"), "wb") as fh:
                fh.write(b"hello")
            with open(os.path.join(ldir, "new.txt"), "wb") as fh:
                fh.write(b"world12345")

        orig_wait = _patch_aliyun_client_qos(qos_scale)
        try:
            engine_id = _setup_builtin_aliyun_mounts(
                srv.url,
                drive_specs=[("ali", "drv-1", 12)],
                local_mounts=[("src", src_root, 12)],
                rapid_upload=False,
                cache_days=0,
            )
            job_id = _add_job(jobMapper, engine_id, "ali-multidir", "/src/", "/ali/")
            jobService.initJob()

            gc.collect()
            if use_tracemalloc:
                tracemalloc.start()
            rss0, _ = process_rss_mb()

            elapsed, poll_stats = run_job_sync(job_id, poll_ui=True, poll_interval=0.05, poll_status=7)

            peak_mem = after_gc = None
            if use_tracemalloc:
                _, peak_mem = tracemalloc.get_traced_memory()
            rss1, peak_rss = process_rss_mb()
            gc.collect()
            if use_tracemalloc:
                after_gc, _ = tracemalloc.get_traced_memory()
                tracemalloc.stop()

            ts_client = engineService.getClientById(engine_id)
            ali_driver = ts_client.mounts["ali"]["driver"]
            leaked_locks = len(ali_driver.destination_locks)
            leaked_cookies = len(ali_driver.session.cookies)
            engineService.invalidateClient(engine_id)
            st = srv.stats()

            return {
                "scenario": f"aliyun_multidir ({num_dirs} dirs, QoS {int(qos_scale)}x, bulky JSON)",
                "elapsed_s": round(elapsed, 2),
                "peak_tracemalloc_mb": round(peak_mem / 1024 / 1024, 2) if peak_mem is not None else None,
                "retained_after_gc_mb": round(after_gc / 1024 / 1024, 2) if after_gc is not None else None,
                "rss_delta_mb": round(rss1 - rss0, 2),
                "peak_rss_mb": round(peak_rss, 2),
                "destination_locks_leaked": leaked_locks,
                "cookies_leaked": leaked_cookies,
                "tcp_connections": st["tcp_connections"],
                "api_counts": st["api_counts"],
                "poll_stats": poll_stats,
            }
        finally:
            aliyun.AliyunDriveDriver._wait_rate = orig_wait
            srv.close()


def scenario_aliyun_flat_thrash(repo_root, *, quick=False, use_tracemalloc=True):
    items_per_dir = 400 if quick else 9000
    new_files = 10 if quick else 60
    qos_scale = 80.0 if quick else 35.0

    with isolated_workdir() as tmpdir:
        bootstrap_taosync(repo_root, tmpdir)
        from mapper import jobMapper
        from service.engine import engineService
        from service.storage.drivers import aliyun
        from service.syncJob import jobService

        srv = ServerProcess("aliyun", {
            "drive_ids": ["drv-flat"],
            "qos_scale": qos_scale,
            "bulky_json": True,
            "preset": "flat_thrash",
            "items_per_dir": items_per_dir,
        })
        src_root = os.path.join(tmpdir, "local_src")
        dir_a = os.path.join(src_root, "a_dir")
        dir_b = os.path.join(src_root, "b_dir")
        os.makedirs(dir_a, exist_ok=True)
        os.makedirs(dir_b, exist_ok=True)
        for i in range(items_per_dir):
            with open(os.path.join(dir_a, f"old_{i:05d}.dat"), "wb") as fh:
                fh.write(b"1234")
            with open(os.path.join(dir_b, f"b_{i:05d}.dat"), "wb") as fh:
                fh.write(b"1234")
        for i in range(new_files):
            with open(os.path.join(dir_a, f"new_{i:03d}.dat"), "wb") as fh:
                fh.write(b"new-payload")

        orig_wait = _patch_aliyun_client_qos(qos_scale)
        try:
            engine_id = _setup_builtin_aliyun_mounts(
                srv.url,
                drive_specs=[("ali", "drv-flat", 6)],
                local_mounts=[("src", src_root, 6)],
                rapid_upload=False,
                cache_days=0,
            )
            job_id = _add_job(jobMapper, engine_id, "ali-flat", "/src/", "/ali/")
            jobService.initJob()

            gc.collect()
            if use_tracemalloc:
                tracemalloc.start()
            rss0, _ = process_rss_mb()

            elapsed, _ = run_job_sync(job_id, poll_ui=True, poll_interval=0.05, poll_status=7)

            peak_mem = after_gc = None
            if use_tracemalloc:
                _, peak_mem = tracemalloc.get_traced_memory()
            rss1, peak_rss = process_rss_mb()
            gc.collect()
            if use_tracemalloc:
                after_gc, _ = tracemalloc.get_traced_memory()
                tracemalloc.stop()

            engineService.invalidateClient(engine_id)
            st = srv.stats()
            return {
                "scenario": f"aliyun_flat_thrash (2x{items_per_dir}={items_per_dir * 2} items, QoS {int(qos_scale)}x)",
                "elapsed_s": round(elapsed, 2),
                "peak_tracemalloc_mb": round(peak_mem / 1024 / 1024, 2) if peak_mem is not None else None,
                "retained_after_gc_mb": round(after_gc / 1024 / 1024, 2) if after_gc is not None else None,
                "rss_delta_mb": round(rss1 - rss0, 2),
                "peak_rss_mb": round(peak_rss, 2),
                "api_counts": st["api_counts"],
            }
        finally:
            aliyun.AliyunDriveDriver._wait_rate = orig_wait
            srv.close()


def scenario_aliyun_multitarget(repo_root, *, quick=False, use_tracemalloc=False):
    """Aliyun source -> Dual independent Aliyun Drives (default cacheDays=30).

    Note: Full profile uses 4,500 files x 2 drives = 9,000 rapid uploads to
    exercise real production MAX_WAITING_COPY=4096 backpressure without
    tracemalloc distorting high-concurrency QoS timing.
    """
    num_dirs = 6 if quick else 45
    files_per_dir = 20 if quick else 100
    qos_scale = 120.0 if quick else 80.0
    total_files = num_dirs * files_per_dir

    with isolated_workdir() as tmpdir:
        bootstrap_taosync(repo_root, tmpdir)
        from mapper import jobMapper
        from service.engine import engineService
        from service.storage.drivers import aliyun
        from service.syncJob import jobService

        srv = ServerProcess("aliyun", {
            "drive_ids": ["drv-src", "drv-a", "drv-b"],
            "qos_scale": qos_scale,
            "bulky_json": True,
            "preset": "multitarget_cloud",
            "num_dirs": num_dirs,
            "files_per_dir": files_per_dir,
        })

        orig_wait = _patch_aliyun_client_qos(qos_scale)
        try:
            engine_id = _setup_builtin_aliyun_mounts(
                srv.url,
                drive_specs=[("ali_src", "drv-src", 12), ("ali_a", "drv-a", 12), ("ali_b", "drv-b", 12)],
                local_mounts=[],
                rapid_upload=True,
                cache_days=30,
            )
            job_id = _add_job(jobMapper, engine_id, "ali-multi", "/ali_src/", "/ali_a/:/ali_b/")
            jobService.initJob()

            gc.collect()
            if use_tracemalloc:
                tracemalloc.start()
            rss0, _ = process_rss_mb()

            elapsed, poll_stats = run_job_sync(job_id, poll_ui=True, poll_interval=0.05, poll_status=7)

            peak_mem = after_gc = None
            if use_tracemalloc:
                _, peak_mem = tracemalloc.get_traced_memory()
            rss1, peak_rss = process_rss_mb()
            gc.collect()
            if use_tracemalloc:
                after_gc, _ = tracemalloc.get_traced_memory()
                tracemalloc.stop()
            rss_after_gc, _ = process_rss_mb()

            ts_client = engineService.getClientById(engine_id)
            locks_total = (
                len(ts_client.mounts["ali_a"]["driver"].destination_locks)
                + len(ts_client.mounts["ali_b"]["driver"].destination_locks)
            )
            cookies_total = (
                len(ts_client.mounts["ali_src"]["driver"].session.cookies)
                + len(ts_client.mounts["ali_a"]["driver"].session.cookies)
                + len(ts_client.mounts["ali_b"]["driver"].session.cookies)
            )
            engineService.invalidateClient(engine_id)
            st = srv.stats()
            return {
                "scenario": f"aliyun_multitarget ({total_files} files x 2 Aliyun drives, cacheDays=30, QoS {int(qos_scale)}x)",
                "elapsed_s": round(elapsed, 2),
                "peak_tracemalloc_mb": round(peak_mem / 1024 / 1024, 2) if peak_mem is not None else None,
                "retained_after_gc_mb": round(after_gc / 1024 / 1024, 2) if after_gc is not None else None,
                "rss_delta_mb": round(rss1 - rss0, 2),
                "peak_rss_mb": round(peak_rss, 2),
                "rss_after_gc_mb": round(rss_after_gc, 2),
                "destination_locks_leaked": locks_total,
                "cookies_leaked": cookies_total,
                "api_counts": st["api_counts"],
                "poll_stats": poll_stats,
            }
        finally:
            aliyun.AliyunDriveDriver._wait_rate = orig_wait
            srv.close()


def scenario_aliyun_soak(repo_root, *, quick=False, use_tracemalloc=True):
    num_dirs = 5 if quick else 20
    files_per_dir_per_run = 8 if quick else 30
    num_runs = 2 if quick else 4
    qos_scale = 80.0
    per_run = num_dirs * files_per_dir_per_run

    with isolated_workdir() as tmpdir:
        bootstrap_taosync(repo_root, tmpdir)
        from mapper import jobMapper
        from service.engine import engineService
        from service.storage.drivers import aliyun
        from service.syncJob import jobService

        srv = ServerProcess("aliyun", {
            "drive_ids": ["drv-soak"],
            "qos_scale": qos_scale,
            "bulky_json": True,
        })
        src_root = os.path.join(tmpdir, "local_src")
        for d in range(num_dirs):
            os.makedirs(os.path.join(src_root, f"d_{d:02d}"), exist_ok=True)

        orig_wait = _patch_aliyun_client_qos(qos_scale)
        try:
            engine_id = _setup_builtin_aliyun_mounts(
                srv.url,
                drive_specs=[("ali", "drv-soak", 10)],
                local_mounts=[("src", src_root, 10)],
                rapid_upload=False,
                cache_days=30,
            )
            job_id = _add_job(jobMapper, engine_id, "ali-soak", "/src/", "/ali/", source_mode=1)
            jobService.initJob()

            gc.collect()
            if use_tracemalloc:
                tracemalloc.start()
            runs = []
            for run_idx in range(1, num_runs + 1):
                for d in range(num_dirs):
                    for f in range(files_per_dir_per_run):
                        p = os.path.join(src_root, f"d_{d:02d}", f"r{run_idx}_f{f:03d}.bin")
                        with open(p, "wb") as fh:
                            fh.write(b"data" * (run_idx + 1))
                if run_idx == max(2, num_runs - 1):
                    engineService.invalidateClient(engine_id)
                if use_tracemalloc:
                    tracemalloc.reset_peak()
                elapsed, poll_stats = run_job_sync(job_id, poll_ui=True, poll_interval=0.05, poll_status=7)
                peak = cur = None
                if use_tracemalloc:
                    _, peak = tracemalloc.get_traced_memory()
                gc.collect()
                if use_tracemalloc:
                    cur, _ = tracemalloc.get_traced_memory()
                rss, _ = process_rss_mb()
                ts_client = engineService.getClientById(engine_id)
                ali_driver = ts_client.mounts["ali"]["driver"]
                runs.append({
                    "run": run_idx,
                    "elapsed_s": round(elapsed, 2),
                    "peak_mb": round(peak / 1024 / 1024, 2) if peak is not None else None,
                    "after_gc_mb": round(cur / 1024 / 1024, 2) if cur is not None else None,
                    "rss_mb": round(rss, 2),
                    "dest_locks": len(ali_driver.destination_locks),
                    "cookies": len(ali_driver.session.cookies),
                    "max_status_ms": poll_stats["max_status_ms"],
                })
            if use_tracemalloc:
                tracemalloc.stop()
            engineService.invalidateClient(engine_id)
            st = srv.stats()
            growth = (
                round(runs[-1]["after_gc_mb"] - runs[0]["after_gc_mb"], 2)
                if use_tracemalloc and runs[0]["after_gc_mb"] is not None
                else None
            )
            return {
                "scenario": f"aliyun_soak ({num_runs} runs x {per_run} files, sourceMode=1, cacheDays=30, QoS {int(qos_scale)}x)",
                "elapsed_s": round(sum(r["elapsed_s"] for r in runs), 2),
                "peak_tracemalloc_mb": max(r["peak_mb"] for r in runs) if use_tracemalloc else None,
                "growth_run1_to_last_mb": growth,
                "destination_locks_leaked": max(r["dest_locks"] for r in runs),
                "cookies_leaked": max(r["cookies"] for r in runs),
                "api_counts": st["api_counts"],
                "runs": runs,
            }
        finally:
            aliyun.AliyunDriveDriver._wait_rate = orig_wait
            srv.close()


SCENARIOS = {
    "openlist_large": scenario_openlist_large,
    "openlist_soak": scenario_openlist_soak,
    "aliyun_multidir": scenario_aliyun_multidir,
    "aliyun_flat_thrash": scenario_aliyun_flat_thrash,
    "aliyun_multitarget": scenario_aliyun_multitarget,
    "aliyun_soak": scenario_aliyun_soak,
}


# ---------------------------------------------------------------------------
# Orchestrator (multi-target & git-ref support)
# ---------------------------------------------------------------------------

def _export_git_ref(ref, parent_dir):
    zip_path = Path(parent_dir) / f"{ref.replace('/', '_')}.zip"
    extract_dir = Path(parent_dir) / f"ref_{ref.replace('/', '_')}"
    subprocess.run(
        ["git", "-C", str(REPO_ROOT), "archive", "--format=zip", "-o", str(zip_path), ref],
        check=True,
        capture_output=True,
        text=True,
    )
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)
    zip_path.unlink(missing_ok=True)
    return extract_dir


def _resolve_targets(raw_targets, temp_root):
    resolved = []
    for raw in raw_targets:
        if raw in (".", "working-tree", "worktree"):
            resolved.append(("worktree", REPO_ROOT))
            continue
        candidate = Path(raw)
        if candidate.is_dir():
            resolved.append((candidate.name, candidate.resolve()))
            continue
        exported = _export_git_ref(raw, temp_root)
        resolved.append((raw, exported))
    return resolved


def _print_summary_table(results):
    print("\n=== Stress Benchmark Summary ===")
    print("| Target | Scenario | Elapsed (s) | Peak TM (MB) | RSS Delta / Peak (MB) | Locks | Cookies | Key APIs |")
    print("|---|---|---:|---:|---:|---:|---:|---|")
    for row in results:
        data = row["result"]
        if "error" in data:
            print(f"| {row['target']} | {row['scenario']} | ERROR | - | - | - | - | {data['error']} |")
            continue
        elapsed = data.get("elapsed_s", "-")
        peak_tm = data.get("peak_tracemalloc_mb")
        peak_tm_str = f"{peak_tm:.2f}" if isinstance(peak_tm, (int, float)) else "-"
        rss_delta = data.get("rss_delta_mb")
        peak_rss = data.get("peak_rss_mb")
        if isinstance(rss_delta, (int, float)) and isinstance(peak_rss, (int, float)):
            rss_str = f"+{rss_delta:.2f} / {peak_rss:.2f}"
        elif "runs" in data and data["runs"]:
            rss_str = f"end {data['runs'][-1]['rss_mb']:.2f}"
        else:
            rss_str = "-"
        locks = data.get("destination_locks_leaked", "-")
        cookies = data.get("cookies_leaked", "-")
        api = data.get("api_counts")
        if isinstance(api, dict):
            key_api = ", ".join(f"{k}={v}" for k, v in api.items() if k in ("list", "search", "getDownloadUrl", "rapid_upload"))
            if not key_api:
                key_api = ", ".join(f"{k}={v}" for k, v in list(api.items())[:4])
        elif "tcp_connections" in data:
            key_api = f"tcp={data['tcp_connections']}"
        else:
            key_api = "-"
        print(f"| {row['target']} | {row['scenario']} | {elapsed} | {peak_tm_str} | {rss_str} | {locks} | {cookies} | {key_api} |")


def _run_worker(repo_root, scenario_name, *, quick, no_tracemalloc):
    enable_high_res_timer()
    fn = SCENARIOS[scenario_name]
    use_tm = False if no_tracemalloc else (scenario_name != "aliyun_multitarget")
    result = fn(repo_root, quick=quick, use_tracemalloc=use_tm)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


def main():
    parser = argparse.ArgumentParser(description="Run TaoSync OpenList & Aliyun Drive (QoS) stress benchmarks.")
    parser.add_argument(
        "--scenario",
        action="append",
        choices=("all",) + SCENARIO_NAMES,
        help="Scenario(s) to execute (repeatable; default: all).",
    )
    parser.add_argument(
        "--target",
        action="append",
        help="Target path or Git ref to benchmark (repeatable; default: current working tree '.').",
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="Run scaled-down lightweight profile (~15-25s for all scenarios) instead of full stress load.",
    )
    parser.add_argument(
        "--no-tracemalloc",
        action="store_true",
        help="Disable tracemalloc in all scenarios to measure pure wall-clock throughput.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=360,
        help="Per-scenario timeout in seconds (default: 360).",
    )
    parser.add_argument(
        "--json-out",
        help="Optional path to save full structured JSON results.",
    )
    parser.add_argument("--_worker-run", nargs=2, metavar=("REPO_ROOT", "SCENARIO"), help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args._worker_run:
        _run_worker(args._worker_run[0], args._worker_run[1], quick=args.quick, no_tracemalloc=args.no_tracemalloc)
        return

    requested = args.scenario or ["all"]
    scenarios = list(SCENARIO_NAMES) if "all" in requested else list(dict.fromkeys(requested))
    raw_targets = args.target or ["."]

    all_results = []
    with tempfile.TemporaryDirectory(prefix="taosync_stress_refs_") as temp_refs:
        targets = _resolve_targets(raw_targets, temp_refs)
        for scenario in scenarios:
            for label, target_path in targets:
                print(f"=== [{label}] {scenario} {'(quick)' if args.quick else '(full)'} ===", flush=True)
                cmd = [
                    sys.executable, "-u", str(Path(__file__).resolve()),
                    "--_worker-run", str(target_path), scenario,
                ]
                if args.quick:
                    cmd.append("--quick")
                if args.no_tracemalloc:
                    cmd.append("--no-tracemalloc")
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout)
                except subprocess.TimeoutExpired:
                    print(f"TIMEOUT after {args.timeout}s", flush=True)
                    all_results.append({"target": label, "scenario": scenario, "result": {"error": f"timeout>{args.timeout}s"}})
                    continue
                if proc.returncode != 0:
                    err_tail = (proc.stderr or proc.stdout).strip().splitlines()[-8:]
                    msg = " | ".join(err_tail) or f"exit={proc.returncode}"
                    print(f"FAILED: {msg}", flush=True)
                    all_results.append({"target": label, "scenario": scenario, "result": {"error": msg}})
                    continue
                lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
                payload = json.loads(lines[-1])
                print(json.dumps(payload, ensure_ascii=False), flush=True)
                all_results.append({"target": label, "scenario": scenario, "result": payload})

    _print_summary_table(all_results)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(all_results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nSaved JSON report to: {args.json_out}")


if __name__ == "__main__":
    main()
