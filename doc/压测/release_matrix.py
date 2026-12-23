"""Layer 1 pre-release orthogonal matrix & fault-injection suite for TaoSync.

Covers all 5 modules defined in doc/压测/发布前超全量测试方案.md:
  - M1: Sync mode (0/1/2) x Source mode (0/1) semantics, filters, conflicts, guards
  - M2: Cache policy (useCacheS/T) x cacheDays (0/30) x alias invalidation x OpenList refresh
  - M3: Scan interval throttling (scanIntervalS/T) on built-in & OpenList engines
  - M4: Full cross-storage matrix across all 2 engines & all 8 built-in drivers
  - M5: 18 fault-injection, concurrency, recovery & safety guard scenarios (F01-F18)

Every case executes against a fresh isolated SQLite WAL database and temporary
directory, verifies byte-for-byte file integrity, and asserts zero leaked locks,
cookies, concurrency tokens, pooled SQLite connections, or Windows file handles.
"""

import argparse
import ctypes
import gc
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mock_backends import (  # noqa: E402
    LoopbackAliyunServer,
    LoopbackOpenListServer,
    LoopbackS3Server,
    LoopbackWebDavServer,
    TreeFtpPeer,
    TreeSftpPeer,
    TreeSmbClient,
    patch_protocol_peers,
)


def _enable_high_res_timer():
    if os.name == "nt":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass


def _make_standard_payloads(include_large=True):
    """Rich byte payload set testing 0B, 1B, multi-chunk, unicode, special chars, nesting."""
    payloads = {
        "empty.bin": b"",
        "one.bin": b"X",
        "docs/readme.txt": b"TaoSync pre-release matrix payload\nline2\n",
        "sub/nested/deep/data.bin": (b"0123456789ABCDEF" * 4096) + b"tail",  # 64 KiB + 4B
        "中文 目录/空格 (特殊)[#%&].txt": "你好世界 — TaoSync 🚀".encode("utf-8"),
    }
    if include_large:
        # 1.25 MiB deterministic non-compressible-ish byte sequence
        block = hashlib.sha256(b"taosync-seed-block").digest()
        payloads["media/stream_1_25mb.bin"] = (block * (40 * 1024))[: 1280 * 1024 + 17]
    return payloads


def _write_local_tree(root_dir, files_dict):
    root = Path(root_dir)
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in files_dict.items():
        p = root / Path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def _read_local_tree(root_dir):
    root = Path(root_dir)
    out = {}
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


def _assert_tree_eq(actual, expected, label=""):
    prefix = f"[{label}] " if label else ""
    if set(actual.keys()) != set(expected.keys()):
        missing = sorted(set(expected.keys()) - set(actual.keys()))
        extra = sorted(set(actual.keys()) - set(expected.keys()))
        raise AssertionError(f"{prefix}key mismatch: missing={missing[:10]} extra={extra[:10]}")
    for k, exp in expected.items():
        got = actual[k]
        if got != exp:
            raise AssertionError(
                f"{prefix}content mismatch for {k!r}: expected {len(exp)}B "
                f"(sha256={hashlib.sha256(exp).hexdigest()[:12]}), "
                f"got {len(got)}B (sha256={hashlib.sha256(got).hexdigest()[:12]})"
            )


# ---------------------------------------------------------------------------
# Isolated TaoSync runtime environment (one fresh SQLite + tmpdir per case)
# ---------------------------------------------------------------------------

class ReleaseEnv:
    def __init__(self, *, timeout_hours=0, source_full_scan_days=15):
        self.timeout_hours = timeout_hours
        self.source_full_scan_days = source_full_scan_days
        self.orig_cwd = os.getcwd()
        self.tmpdir = None
        self.db_path = None
        self.cfg = None
        self.taosync_id = None
        self._orig_cfg_getter = None
        self._orig_sql_getter = None
        self._orig_init_getter = None
        self._orig_report = None
        self._servers = []

    def __enter__(self):
        os.environ["NO_PROXY"] = "127.0.0.1,localhost"
        os.environ["no_proxy"] = "127.0.0.1,localhost"
        self.tmpdir = tempfile.mkdtemp(prefix="taosync_rel_")
        os.chdir(self.tmpdir)
        os.makedirs(os.path.join(self.tmpdir, "data"), exist_ok=True)
        self.db_path = os.path.join(self.tmpdir, "data", "taoSync.db")

        from common import config as app_config, directoryCache, locales, sqlBase, sqlInit
        from mapper import alistMapper
        from service.engine import engineService
        from service.storage.drivers import aliyun
        from service.syncJob import jobClient, jobLinks, jobService, taskService

        self._orig_cfg_getter = app_config.getConfig
        self._orig_sql_getter = sqlBase.getConfig
        self._orig_init_getter = getattr(sqlInit, "getConfig", None)

        self.cfg = {
            "db": {"dbname": self.db_path},
            "server": {
                "passwdStr": "release-gate-secret-key",
                "password": "admin",
                "port": 18023,
                "expires": 2,
                "log_level": 4,
                "console_level": 4,
                "log_save": 7,
                "task_save": 0,
                "timeout": self.timeout_hours,
                "anonymous_stats": False,
                "source_full_scan_days": self.source_full_scan_days,
                "aliyun_auth_server": "https://taoapi.dr34m.cn",
            },
        }
        app_config.sysConfig = self.cfg
        app_config.getConfig = lambda: self.cfg
        sqlBase.getConfig = lambda: self.cfg
        if hasattr(sqlInit, "getConfig"):
            sqlInit.getConfig = lambda: self.cfg

        if hasattr(taskService, "syncStats") and hasattr(taskService.syncStats, "report"):
            self._orig_report = taskService.syncStats.report
            taskService.syncStats.report = lambda *a, **kw: None

        # Clear any leftover global state before initializing fresh DB
        jobLinks.cancelSchedule()
        for jid, jc in list(jobService.jobClientList.items()):
            try:
                jc.stopJob(remove=True)
            except Exception:
                pass
        jobService.jobClientList.clear()
        for eid in list(engineService.clientList.keys()):
            engineService.invalidateClient(eid)
        engineService.clientList.clear()
        with engineService.clientLock:
            engineService.copyLimiters.clear()
        with aliyun._GLOBAL_RATE_LOCK:
            aliyun._GLOBAL_RATE_STATES.clear()
        with directoryCache.storedListings.lock:
            directoryCache.storedListings._index_db = None
            directoryCache.storedListings._cached_paths.clear()
            directoryCache.storedListings._ancestor_counts.clear()
            directoryCache.storedListings._known_dirs.clear()
            directoryCache.storedListings._known_dir_count.clear()
            directoryCache.storedListings._mount_epoch.clear()

        locales.initLang()
        sqlInit.init_sql()
        engines = alistMapper.getAlistList()
        self.taosync_id = next(e["id"] for e in engines if e.get("engineType") == "taosync")
        return self

    def track_server(self, srv):
        self._servers.append(srv)
        return srv

    def path(self, *parts):
        return os.path.join(self.tmpdir, *parts)

    def add_local_mount(self, name, rel_or_abs_dir=None, *, concurrency=5, cache_days=30):
        from service.storage import storageService

        root = rel_or_abs_dir if rel_or_abs_dir and os.path.isabs(rel_or_abs_dir) else self.path(rel_or_abs_dir or f"fs_{name}")
        os.makedirs(root, exist_ok=True)
        mid = storageService.addMount({
            "engineId": self.taosync_id,
            "name": name,
            "driverType": "local",
            "config": {"root_path": root},
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })
        return mid, root

    def add_webdav_mount(
        self,
        name,
        url,
        *,
        username="alice",
        password="secret-password",
        root_path="/",
        verify_tls=True,
        concurrency=5,
        cache_days=30,
    ):
        from service.storage import storageService

        return storageService.addMount({
            "engineId": self.taosync_id,
            "name": name,
            "driverType": "webdav",
            "config": {
                "provider": "other",
                "url": url,
                "username": username,
                "password": password,
                "root_path": root_path,
                "verify_tls": verify_tls,
            },
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })

    def add_s3_mount(self, name, endpoint, bucket="test-bucket", *, root_path="/", concurrency=5, cache_days=30):
        from service.storage import storageService

        return storageService.addMount({
            "engineId": self.taosync_id,
            "name": name,
            "driverType": "s3",
            "config": {
                "provider": "other",
                "endpoint": endpoint,
                "region": "us-east-1",
                "bucket": bucket,
                "access_key_id": "AKIA_TEST",
                "secret_access_key": "SECRET_TEST",
                "root_path": root_path,
                "force_path_style": True,
            },
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })

    def add_aliyun_mount(
        self,
        name,
        api_url,
        drive_id,
        *,
        root_folder_id="root",
        rapid_upload=True,
        concurrency=5,
        cache_days=30,
    ):
        from service.storage import storageService

        return storageService.addMount({
            "engineId": self.taosync_id,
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
                "root_folder_id": root_folder_id,
                "api_url": api_url,
                "rapid_upload": rapid_upload,
                "remove_way": "delete",
            },
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })

    def add_ftp_mount(self, name, host="ftp.test", port=21, *, root_path="/", concurrency=5, cache_days=30):
        from service.storage import storageService

        return storageService.addMount({
            "engineId": self.taosync_id,
            "name": name,
            "driverType": "ftp",
            "config": {
                "host": host,
                "port": port,
                "username": "u",
                "password": "p",
                "root_path": root_path,
                "passive": True,
                "tls": False,
            },
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })

    def add_sftp_mount(self, name, host="sftp.test", port=22, *, root_path="/", concurrency=5, cache_days=30):
        from service.storage import storageService

        return storageService.addMount({
            "engineId": self.taosync_id,
            "name": name,
            "driverType": "sftp",
            "config": {
                "host": host,
                "port": port,
                "auth_type": "password",
                "username": "u",
                "password": "p",
                "root_path": root_path,
            },
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })

    def add_smb_mount(self, name, host="smb.test", share="share", *, root_path="", concurrency=5, cache_days=30):
        from service.storage import storageService

        return storageService.addMount({
            "engineId": self.taosync_id,
            "name": name,
            "driverType": "smb",
            "config": {
                "host": host,
                "port": 445,
                "share": share,
                "username": "u",
                "password": "p",
                "root_path": root_path,
            },
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })

    def add_crypt_mount(
        self,
        name,
        target_mount_id,
        *,
        target_path="/",
        passphrase="StrongReleasePassphrase!2026",
        encrypt_dir_names=True,
        concurrency=5,
        cache_days=30,
    ):
        from service.storage import storageService

        return storageService.addMount({
            "engineId": self.taosync_id,
            "name": name,
            "driverType": "crypt",
            "config": {
                "target_mount_id": int(target_mount_id),
                "target_path": target_path,
                "encryption_key": passphrase,
                "encrypt_dir_names": bool(encrypt_dir_names),
            },
            "copyConcurrency": concurrency,
            "cacheDays": cache_days,
        })

    def add_openlist_engine(self, url, *, name="openlist-mock", token="test-token"):
        from mapper import alistMapper

        return alistMapper.addAlist({
            "remark": name,
            "url": url,
            "userName": "admin",
            "token": token,
        })

    def create_job(
        self,
        src_path,
        dst_path,
        *,
        engine_id=None,
        method=0,
        source_mode=0,
        use_cache_s=0,
        use_cache_t=0,
        scan_interval_s=0,
        scan_interval_t=0,
        exclude=None,
        min_file_size=None,
        max_file_size=None,
        remark="rel-job",
        enable=1,
    ):
        from mapper import jobMapper
        from service.syncJob import jobService

        payload = {
            "enable": enable,
            "remark": remark,
            "srcPath": src_path,
            "dstPath": dst_path,
            "alistId": self.taosync_id if engine_id is None else engine_id,
            "useCacheT": use_cache_t,
            "scanIntervalT": scan_interval_t,
            "useCacheS": use_cache_s,
            "scanIntervalS": scan_interval_s,
            "method": method,
            "sourceMode": source_mode,
            "interval": 99999,
            "isCron": 2,  # manual-only so scheduler never fires unexpectedly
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
            "exclude": exclude,
            "minFileSize": min_file_size,
            "maxFileSize": max_file_size,
        }
        jobService.addJobClient(payload)
        rows = jobMapper.getJobList()
        return max(r["id"] for r in rows)

    def run_job(self, job_id, *, timeout=60.0):
        from service.syncJob import jobService

        client = jobService.getJobClientById(job_id)
        t0 = time.perf_counter()
        client.doJob()
        deadline = time.monotonic() + timeout
        while client.jobDoing or client.currentJobTask is not None:
            if time.monotonic() > deadline:
                client.abortJob()
                raise TimeoutError(f"job {job_id} did not finish within {timeout}s")
            time.sleep(0.005)
        elapsed = time.perf_counter() - t0
        return self.latest_task(job_id), elapsed

    def latest_task(self, job_id):
        from mapper import jobMapper

        tasks = jobMapper.getJobTaskList({"id": job_id})
        if not tasks:
            return None
        t = dict(tasks[0])
        if t.get("taskNum"):
            try:
                t["parsedTaskNum"] = json.loads(t["taskNum"])
            except Exception:
                t["parsedTaskNum"] = {}
        else:
            t["parsedTaskNum"] = {}
        return t

    def assert_clean_resources(self):
        from common import sqlBase
        from service.engine import engineService

        leaked_locks = 0
        leaked_cookies = 0
        for client in list(engineService.clientList.values()):
            dlocks = getattr(client, "_destinationLocks", None)
            if isinstance(dlocks, dict):
                leaked_locks += len(dlocks)
            sess = getattr(client, "session", None)
            if sess is not None and getattr(sess, "cookies", None) is not None:
                leaked_cookies += len(sess.cookies)
            for drv in list(getattr(client, "drivers", {}).values()):
                for attr in ("session", "_http_session"):
                    s = getattr(drv, attr, None)
                    if s is not None and getattr(s, "cookies", None) is not None:
                        leaked_cookies += len(s.cookies)
        active_limiters = 0
        with engineService.clientLock:
            for lim in engineService.copyLimiters.values():
                active_limiters += getattr(lim, "active", 0)
        assert leaked_locks == 0, f"leaked destination locks: {leaked_locks}"
        assert leaked_cookies == 0, f"leaked HTTP cookies: {leaked_cookies}"
        assert active_limiters == 0, f"leaked copyLimiter tokens: {active_limiters}"
        pool_depth = getattr(sqlBase, "_POOL_DEPTH", 0)
        pooled_conn = getattr(sqlBase, "_POOLED_CONN", None)
        assert pool_depth == 0, f"leaked sqlBase._POOL_DEPTH: {pool_depth}"
        assert pooled_conn is None, f"leaked sqlBase._POOLED_CONN: {pooled_conn}"

    def __exit__(self, exc_type, exc, tb):
        from common import config as app_config, directoryCache, sqlBase, sqlInit
        from service.engine import engineService
        from service.syncJob import jobLinks, jobService, taskService

        cleanup_err = None
        try:
            jobLinks.cancelSchedule()
            for jid, jc in list(jobService.jobClientList.items()):
                try:
                    jc.stopJob(remove=True)
                except Exception:
                    pass
            jobService.jobClientList.clear()
            if exc_type is None:
                self.assert_clean_resources()
            for eid in list(engineService.clientList.keys()):
                engineService.invalidateClient(eid)
            engineService.clientList.clear()
            with engineService.clientLock:
                engineService.copyLimiters.clear()
            with directoryCache.storedListings.lock:
                directoryCache.storedListings._index_db = None
                directoryCache.storedListings._cached_paths.clear()
                directoryCache.storedListings._ancestor_counts.clear()
                directoryCache.storedListings._known_dirs.clear()
                directoryCache.storedListings._known_dir_count.clear()
                directoryCache.storedListings._mount_epoch.clear()
        except Exception as e:
            cleanup_err = e
        finally:
            for srv in reversed(self._servers):
                try:
                    srv.close()
                except Exception:
                    pass
            self._servers.clear()
            if self._orig_cfg_getter is not None:
                app_config.getConfig = self._orig_cfg_getter
            if self._orig_sql_getter is not None:
                sqlBase.getConfig = self._orig_sql_getter
            if self._orig_init_getter is not None and hasattr(sqlInit, "getConfig"):
                sqlInit.getConfig = self._orig_init_getter
            if self._orig_report is not None and hasattr(taskService, "syncStats"):
                taskService.syncStats.report = self._orig_report
            os.chdir(self.orig_cwd)
            gc.collect()
            if self.tmpdir and os.path.exists(self.tmpdir):
                try:
                    shutil.rmtree(self.tmpdir, ignore_errors=False)
                except Exception as rm_err:
                    if exc_type is None and cleanup_err is None:
                        cleanup_err = AssertionError(f"leaked file handle prevented temp dir cleanup: {rm_err}")
                    else:
                        shutil.rmtree(self.tmpdir, ignore_errors=True)
        if exc_type is None and cleanup_err is not None:
            raise cleanup_err


# ===========================================================================
# MODULE M1: Sync Mode (0/1/2) x Source Mode (0/1) Orthogonal Semantics
# ===========================================================================

def case_M1_01_addonly_normal():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        files = _make_standard_payloads(include_large=False)
        _write_local_tree(src, files)
        os.makedirs(os.path.join(src, "empty_dir"), exist_ok=True)
        jid = env.create_job("/src", "/dst", method=0, source_mode=0)
        t1, _ = env.run_job(jid)
        assert t1["status"] == 2
        _assert_tree_eq(_read_local_tree(dst), files, "M1_01 R1")
        assert os.path.isdir(os.path.join(dst, "empty_dir"))

        # Modify (size change) + delete on source + pre-existing extra on target
        Path(src, "docs/readme.txt").write_bytes(b"updated longer readme content!!!")
        Path(src, "one.bin").unlink()
        Path(dst, "target_extra.txt").write_bytes(b"keep-me")
        t2, _ = env.run_job(jid)
        assert t2["status"] == 2
        expected = dict(files)
        expected["docs/readme.txt"] = b"updated longer readme content!!!"
        expected["target_extra.txt"] = b"keep-me"
        _assert_tree_eq(_read_local_tree(dst), expected, "M1_01 R2 add-only keeps target files")


def case_M1_02_addonly_source_mode():
    from common import sqlBase

    with ReleaseEnv(source_full_scan_days=15) as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        files = {"a.txt": b"alpha", "sub/b.txt": b"bravo"}
        _write_local_tree(src, files)
        jid = env.create_job("/src", "/dst", method=0, source_mode=1)

        # R1 initial full compare
        t1, _ = env.run_job(jid)
        assert t1["status"] == 2
        _assert_tree_eq(_read_local_tree(dst), files, "M1_02 R1")

        # R2 unchanged -> 0 copies
        t2, _ = env.run_job(jid)
        assert t2["status"] == 2
        assert t2["parsedTaskNum"].get("successNum", 0) == 0

        # R3 add c.txt, delete a.txt on source, manually delete sub/b.txt on target
        Path(src, "c.txt").write_bytes(b"charlie")
        Path(src, "a.txt").unlink()
        Path(dst, "sub/b.txt").unlink()
        t3, _ = env.run_job(jid)
        assert t3["status"] == 2
        # Incremental mode: c.txt copied, a.txt NOT deleted on dst, sub/b.txt NOT re-copied yet
        _assert_tree_eq(_read_local_tree(dst), {"a.txt": b"alpha", "c.txt": b"charlie"}, "M1_02 R3 incremental")

        # R4 expire fullScanTime -> triggers periodic full compare -> restores sub/b.txt!
        sqlBase.execute_update(
            "update job_source_snapshot_meta set fullScanTime=? where jobId=?",
            (int(time.time()) - 20 * 86400, jid),
        )
        t4, _ = env.run_job(jid)
        assert t4["status"] == 2
        _assert_tree_eq(
            _read_local_tree(dst),
            {"a.txt": b"alpha", "sub/b.txt": b"bravo", "c.txt": b"charlie"},
            "M1_02 R4 periodic full scan restores missing target file",
        )


def case_M1_03_mirror_normal():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        _write_local_tree(src, {"keep.txt": b"k1", "f_to_d": b"was-file", "d_to_f/inner.txt": b"was-dir"})
        _write_local_tree(dst, {"rogue.txt": b"del", "rogue_dir/x.txt": b"del"})
        jid = env.create_job("/src", "/dst", method=1, source_mode=0)
        t1, _ = env.run_job(jid)
        assert t1["status"] == 2
        _assert_tree_eq(
            _read_local_tree(dst),
            {"keep.txt": b"k1", "f_to_d": b"was-file", "d_to_f/inner.txt": b"was-dir"},
            "M1_03 R1",
        )

        # Swap file <-> directory name conflict on source
        Path(src, "f_to_d").unlink()
        os.makedirs(os.path.join(src, "f_to_d"), exist_ok=True)
        Path(src, "f_to_d/now_inside.txt").write_bytes(b"now-dir")
        shutil.rmtree(os.path.join(src, "d_to_f"))
        Path(src, "d_to_f").write_bytes(b"now-file")

        t2, _ = env.run_job(jid)
        assert t2["status"] == 2
        _assert_tree_eq(
            _read_local_tree(dst),
            {"keep.txt": b"k1", "f_to_d/now_inside.txt": b"now-dir", "d_to_f": b"now-file"},
            "M1_03 R2 file<->dir conflict swap",
        )


def case_M1_04_mirror_source_mode():
    from common import sqlBase

    with ReleaseEnv(source_full_scan_days=15) as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        _write_local_tree(src, {"a.txt": b"1", "folder/b.txt": b"2"})
        jid = env.create_job("/src", "/dst", method=1, source_mode=1)
        assert env.run_job(jid)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(dst), {"a.txt": b"1", "folder/b.txt": b"2"}, "M1_04 R1")

        # R2 unchanged -> 0 ops
        t2, _ = env.run_job(jid)
        assert t2["status"] == 2 and t2["parsedTaskNum"].get("successNum", 0) == 0

        # R3 delete folder on source -> deleted on target; externally add rogue on target
        shutil.rmtree(os.path.join(src, "folder"))
        Path(dst, "rogue.txt").write_bytes(b"external-junk")
        assert env.run_job(jid)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(dst), {"a.txt": b"1", "rogue.txt": b"external-junk"}, "M1_04 R3 incremental")

        # R4 periodic full scan cleans rogue target file
        sqlBase.execute_update(
            "update job_source_snapshot_meta set fullScanTime=? where jobId=?",
            (int(time.time()) - 20 * 86400, jid),
        )
        assert env.run_job(jid)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(dst), {"a.txt": b"1"}, "M1_04 R4 periodic full scan")


def case_M1_05_move_normal_multitarget():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst_a = env.add_local_mount("dst_a")
        _, dst_b = env.add_local_mount("dst_b")
        files = {"root.txt": b"root-val", "dir1/sub/deep.bin": b"deep-bytes"}
        _write_local_tree(src, files)
        os.makedirs(os.path.join(src, "pre_empty"), exist_ok=True)
        jid = env.create_job("/src", "/dst_a:/dst_b", method=2, source_mode=0)
        t1, _ = env.run_job(jid)
        assert t1["status"] == 2
        _assert_tree_eq(_read_local_tree(dst_a), files, "M1_05 dst_a")
        _assert_tree_eq(_read_local_tree(dst_b), files, "M1_05 dst_b")
        _assert_tree_eq(_read_local_tree(src), {}, "M1_05 src emptied")
        assert os.path.isdir(src), "source root must remain"
        assert not os.path.exists(os.path.join(src, "dir1")), "emptied moved subdir should be removed"
        assert os.path.isdir(os.path.join(src, "pre_empty")), "pre-existing empty dir without moved files kept"


def case_M1_06_move_source_mode():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        _write_local_tree(src, {"batch1/a.txt": b"one"})
        jid = env.create_job("/src", "/dst", method=2, source_mode=1)
        assert env.run_job(jid)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(dst), {"batch1/a.txt": b"one"}, "M1_06 R1 dst")
        _assert_tree_eq(_read_local_tree(src), {}, "M1_06 R1 src")

        # Round 2 adds another file (even same path!) and moves cleanly
        _write_local_tree(src, {"batch1/a.txt": b"one-v2", "batch2/b.txt": b"two"})
        assert env.run_job(jid)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(dst), {"batch1/a.txt": b"one-v2", "batch2/b.txt": b"two"}, "M1_06 R2 dst")
        _assert_tree_eq(_read_local_tree(src), {}, "M1_06 R2 src")


def case_M1_07_filters_exclude_and_size():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        _write_local_tree(src, {
            "tiny.bin": b"123",              # 3B < min(10)
            "ok.bin": b"0123456789ABCDEF",   # 16B in [10, 100]
            "huge.bin": b"H" * 200,          # 200B > max(100)
            "skip.tmp": b"0123456789ABCDEF",
            "secret/key.txt": b"0123456789ABCDEF",
        })
        # Pre-existing target files that match exclude or fall outside size range MUST survive mirror!
        _write_local_tree(dst, {
            "keep.tmp": b"excluded-target-must-survive",
            "tiny_target.bin": b"12",
            "huge_target.bin": b"Z" * 250,
            "in_range_rogue.bin": b"should-be-deleted-1234",
        })
        jid = env.create_job(
            "/src", "/dst",
            method=1, source_mode=0,
            exclude="*.tmp:secret/**",
            min_file_size=10,
            max_file_size=100,
        )
        t1, _ = env.run_job(jid)
        assert t1["status"] == 2
        _assert_tree_eq(
            _read_local_tree(dst),
            {
                "ok.bin": b"0123456789ABCDEF",
                "keep.tmp": b"excluded-target-must-survive",
                "tiny_target.bin": b"12",
                "huge_target.bin": b"Z" * 250,
            },
            "M1_07 mirror respects exclude & size range on target",
        )


def case_M1_08_mirror_empty_source_guard():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        _write_local_tree(src, {"important.txt": b"precious"})
        jid_norm = env.create_job("/src", "/dst", method=1, source_mode=0)
        assert env.run_job(jid_norm)[0]["status"] == 2

        # Source becomes completely empty -> mirror must refuse mass deletion!
        Path(src, "important.txt").unlink()
        t_guard, _ = env.run_job(jid_norm)
        assert t_guard["status"] in (3, 6), f"expected empty-source guard failure, got status={t_guard['status']}"
        _assert_tree_eq(_read_local_tree(dst), {"important.txt": b"precious"}, "M1_08 normal empty-source guard")

        # Same guard under sourceMode=1 (remove previous job on same pair first)
        from service.syncJob import jobService
        jobService.removeJobClient(jid_norm)
        _write_local_tree(src, {"important.txt": b"precious"})
        jid_sm = env.create_job("/src", "/dst", method=1, source_mode=1)
        assert env.run_job(jid_sm)[0]["status"] == 2
        Path(src, "important.txt").unlink()
        t_sm, _ = env.run_job(jid_sm)
        assert t_sm["status"] in (3, 6)
        _assert_tree_eq(_read_local_tree(dst), {"important.txt": b"precious"}, "M1_08 sourceMode empty-source guard")


def case_M1_09_same_size_fingerprint_change():
    with ReleaseEnv() as env:
        dav_dir = env.path("dav_root")
        srv = env.track_server(LoopbackWebDavServer(dav_dir, auth_mode="basic").start())
        _, loc = env.add_local_mount("loc")
        env.add_webdav_mount("dav", srv.url)
        _write_local_tree(loc, {"same.txt": b"AAAA1111"})
        jid = env.create_job("/loc", "/dav", method=0, source_mode=1)
        t1, _ = env.run_job(jid)
        assert t1["status"] == 2
        _assert_tree_eq(srv.tree_snapshot(), {"same.txt": b"AAAA1111"}, "M1_09 R1")

        # Overwrite with SAME size (8 bytes) and advance mtime to ensure fingerprint changes
        p = Path(loc, "same.txt")
        p.write_bytes(b"BBBB2222")
        st = p.stat()
        os.utime(p, (st.st_atime + 10, st.st_mtime + 10))

        t2, _ = env.run_job(jid)
        assert t2["status"] == 2
        assert t2["parsedTaskNum"].get("successNum", 0) == 1
        _assert_tree_eq(srv.tree_snapshot(), {"same.txt": b"BBBB2222"}, "M1_09 R2 same-size overwrite detected")


# ===========================================================================
# MODULE M2: Cache Policy x Cache Days x Cross-Mount Alias x OpenList Refresh
# ===========================================================================

def case_M2_01_cache_matrix_00_01_10_11():
    with ReleaseEnv() as env:
        src_dav_dir = env.path("src_dav")
        dst_dav_dir = env.path("dst_dav")
        src_srv = env.track_server(LoopbackWebDavServer(src_dav_dir, auth_mode="basic").start())
        dst_srv = env.track_server(LoopbackWebDavServer(dst_dav_dir, auth_mode="basic").start())
        env.add_webdav_mount("src", src_srv.url, cache_days=30)
        env.add_webdav_mount("dst", dst_srv.url, cache_days=30)
        _write_local_tree(src_dav_dir, {"f1.txt": b"hello-cache"})

        from service.syncJob import jobService

        # Verify all 4 combinations work and target cache intentionally respects external target deletion
        jid = None
        for use_s, use_t in ((0, 0), (0, 1), (1, 0), (1, 1)):
            if jid is not None:
                jobService.removeJobClient(jid)
            jid = env.create_job("/src", "/dst", method=0, use_cache_s=use_s, use_cache_t=use_t, remark=f"c_{use_s}_{use_t}")
            t, _ = env.run_job(jid)
            assert t["status"] == 2
            _assert_tree_eq(dst_srv.tree_snapshot(), {"f1.txt": b"hello-cache"}, f"M2_01 ({use_s},{use_t})")

        # With useCacheT=1 and cacheDays=30: externally remove target file -> cache keeps record -> NOT re-synced
        Path(dst_dav_dir, "f1.txt").unlink()
        jobService.removeJobClient(jid)
        jid_ct = env.create_job("/src", "/dst", method=0, use_cache_s=0, use_cache_t=1, remark="respect-target-cache")
        t_cached, _ = env.run_job(jid_ct)
        assert t_cached["status"] == 2
        assert not Path(dst_dav_dir, "f1.txt").exists(), "useCacheT=1 should intentionally trust target directory cache"

        # Switching to useCacheT=0 does live scan and re-syncs the missing file!
        jobService.removeJobClient(jid_ct)
        jid_live = env.create_job("/src", "/dst", method=0, use_cache_s=0, use_cache_t=0, remark="live-resync")
        t_live, _ = env.run_job(jid_live)
        assert t_live["status"] == 2
        _assert_tree_eq(dst_srv.tree_snapshot(), {"f1.txt": b"hello-cache"}, "M2_01 live scan restores")


def case_M2_02_cache_days_zero():
    with ReleaseEnv() as env:
        src_dav_dir = env.path("src_dav")
        dst_dav_dir = env.path("dst_dav")
        src_srv = env.track_server(LoopbackWebDavServer(src_dav_dir, auth_mode="basic").start())
        dst_srv = env.track_server(LoopbackWebDavServer(dst_dav_dir, auth_mode="basic").start())
        env.add_webdav_mount("src", src_srv.url, cache_days=0)
        env.add_webdav_mount("dst", dst_srv.url, cache_days=0)
        _write_local_tree(src_dav_dir, {"zero.txt": b"nocache"})
        jid = env.create_job("/src", "/dst", method=0, use_cache_s=1, use_cache_t=1)
        assert env.run_job(jid)[0]["status"] == 2
        Path(dst_dav_dir, "zero.txt").unlink()
        # Even with useCacheT=1, cacheDays=0 disables persistent caching so live scan sees deletion!
        assert env.run_job(jid)[0]["status"] == 2
        _assert_tree_eq(dst_srv.tree_snapshot(), {"zero.txt": b"nocache"}, "M2_02 cacheDays=0 live scan")


def case_M2_03_mirror_fresh_recheck():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src", cache_days=30)
        _, dst = env.add_local_mount("dst", cache_days=30)
        _write_local_tree(src, {"a.txt": b"a", "b.txt": b"b"})
        jid = env.create_job("/src", "/dst", method=1, use_cache_s=0, use_cache_t=1)
        assert env.run_job(jid)[0]["status"] == 2

        # Delete b.txt from source AND externally delete b.txt from target (so cached target still thinks b.txt exists)
        Path(src, "b.txt").unlink()
        Path(dst, "b.txt").unlink()
        # Mirror mode should do fresh=True target re-check and succeed cleanly without failing on already-gone b.txt
        t2, _ = env.run_job(jid)
        assert t2["status"] == 2
        _assert_tree_eq(_read_local_tree(dst), {"a.txt": b"a"}, "M2_03 mirror fresh recheck")


def case_M2_04_cross_mount_alias_invalidation():
    with ReleaseEnv() as env:
        shared_dav = env.path("shared_dav")
        os.makedirs(os.path.join(shared_dav, "sub"), exist_ok=True)
        srv = env.track_server(LoopbackWebDavServer(shared_dav, auth_mode="basic").start())
        _, src = env.add_local_mount("src", cache_days=30)
        env.add_webdav_mount("dav_full", srv.url, root_path="/", cache_days=30)
        env.add_webdav_mount("dav_sub", srv.url, root_path="/sub", cache_days=30)
        _write_local_tree(src, {"first.txt": b"1"})

        # Warm cache on dav_sub via a read-only sync out
        _, sink = env.add_local_mount("sink", cache_days=30)
        jid_read = env.create_job("/dav_sub", "/sink", method=0, use_cache_s=1, use_cache_t=0)
        assert env.run_job(jid_read)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(sink), {}, "M2_04 initially empty")

        # Write via dav_full/sub -> must invalidate dav_sub cache!
        jid_write = env.create_job("/src", "/dav_full/sub", method=0, use_cache_s=0, use_cache_t=1)
        assert env.run_job(jid_write)[0]["status"] == 2

        # Now reading dav_sub WITH useCacheS=1 MUST see first.txt because alias invalidated it!
        assert env.run_job(jid_read)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(sink), {"first.txt": b"1"}, "M2_04 cross-mount alias invalidated")


def case_M2_05_crypt_backing_alias_invalidation():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src", cache_days=30)
        backing_id, _ = env.add_local_mount("backing", cache_days=30)
        env.add_crypt_mount("vault", backing_id, target_path="/", encrypt_dir_names=True, cache_days=30)
        _, sink_raw = env.add_local_mount("sink_raw", cache_days=30)
        _write_local_tree(src, {"secret.txt": b"classified"})

        # Warm cache on backing
        jid_raw = env.create_job("/backing", "/sink_raw", method=0, use_cache_s=1, use_cache_t=0)
        assert env.run_job(jid_raw)[0]["status"] == 2
        assert _read_local_tree(sink_raw) == {}

        # Write through Crypt mount -> must invalidate backing mount cache!
        jid_enc = env.create_job("/src", "/vault", method=0, use_cache_s=0, use_cache_t=1)
        assert env.run_job(jid_enc)[0]["status"] == 2

        # Now backing with useCacheS=1 sees the newly written encrypted file
        assert env.run_job(jid_raw)[0]["status"] == 2
        raw_files = _read_local_tree(sink_raw)
        assert len(raw_files) == 1, f"expected 1 encrypted file via invalidated backing cache, got {list(raw_files)}"
        assert b"classified" not in next(iter(raw_files.values())), "backing file must be encrypted ciphertext"


def case_M2_06_openlist_refresh_policy():
    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackOpenListServer(async_copy=True).start())
        srv.put_file("/src/a.txt", b"hello")
        srv.put_file("/local-src/b.txt", b"local-no-refresh")
        eid = env.add_openlist_engine(srv.url)

        # (useCacheS=0, useCacheT=1) on webdav mounts -> /src refresh=True, /dst-a refresh=False
        srv.list_calls.clear()
        jid1 = env.create_job("/src", "/dst-a", engine_id=eid, use_cache_s=0, use_cache_t=1)
        assert env.run_job(jid1)[0]["status"] == 2
        src_flags = [ref for p, ref, *_ in srv.list_calls if p == "/src"]
        dst_flags = [ref for p, ref, *_ in srv.list_calls if p == "/dst-a"]
        assert src_flags and all(src_flags), f"expected /src refresh=True, got {src_flags}"
        assert dst_flags and not any(dst_flags), f"expected /dst-a refresh=False, got {dst_flags}"

        # (useCacheS=0) on OpenList local storage -> MUST skip refresh (#218)
        srv.list_calls.clear()
        jid2 = env.create_job("/local-src", "/dst-b", engine_id=eid, use_cache_s=0, use_cache_t=0)
        assert env.run_job(jid2)[0]["status"] == 2
        loc_flags = [ref for p, ref, *_ in srv.list_calls if p == "/local-src"]
        dstb_flags = [ref for p, ref, *_ in srv.list_calls if p == "/dst-b"]
        assert loc_flags and not any(loc_flags), f"expected /local-src refresh=False (#218), got {loc_flags}"
        assert dstb_flags and all(dstb_flags), f"expected /dst-b refresh=True, got {dstb_flags}"


def case_M2_07_move_and_sourcemode_with_cache():
    """Verify move mode and sourceMode=1 remain cache-coherent when useCacheS=1, useCacheT=1, cacheDays=30."""
    with ReleaseEnv() as env:
        src_dav = env.path("dav_s")
        dst_dav = env.path("dav_d")
        s_srv = env.track_server(LoopbackWebDavServer(src_dav, auth_mode="basic").start())
        d_srv = env.track_server(LoopbackWebDavServer(dst_dav, auth_mode="basic").start())
        env.add_webdav_mount("src", s_srv.url, cache_days=30)
        env.add_webdav_mount("dst", d_srv.url, cache_days=30)
        _write_local_tree(src_dav, {"sub/m1.txt": b"move-one", "sub/m2.txt": b"move-two"})

        # Move mode with BOTH source & target caches enabled (useCacheS=1, useCacheT=1, cacheDays=30)
        jid_mv = env.create_job("/src", "/dst", method=2, source_mode=0, use_cache_s=1, use_cache_t=1)
        assert env.run_job(jid_mv)[0]["status"] == 2
        _assert_tree_eq(d_srv.tree_snapshot(), {"sub/m1.txt": b"move-one", "sub/m2.txt": b"move-two"}, "M2_07 move R1 dst")
        _assert_tree_eq(s_srv.tree_snapshot(), {}, "M2_07 move R1 src emptied")

        # Second run with cached source MUST see source is already empty (patched by move delete), 0 errors!
        t2, _ = env.run_job(jid_mv)
        assert t2["status"] == 2 and t2["parsedTaskNum"].get("successNum", 0) == 0

        # Source-mode + cache (useCacheS=1, useCacheT=1, cacheDays=30) on a separate pair
        _, s2 = env.add_local_mount("s2", cache_days=30)
        _, d2 = env.add_local_mount("d2", cache_days=30)
        _write_local_tree(s2, {"k.txt": b"v1"})
        jid_sm = env.create_job("/s2", "/d2", method=1, source_mode=1, use_cache_s=1, use_cache_t=1)
        assert env.run_job(jid_sm)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(d2), {"k.txt": b"v1"}, "M2_07 sourceMode+cache R1")
        # Run 2 with cache enabled -> 0 ops, still clean
        t_sm2, _ = env.run_job(jid_sm)
        assert t_sm2["status"] == 2 and t_sm2["parsedTaskNum"].get("successNum", 0) == 0


# ===========================================================================
# MODULE M3: Scan Interval Throttling Matrix
# ===========================================================================

def case_M3_01_builtin_scan_intervals():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src", cache_days=0)
        _, dst = env.add_local_mount("dst", cache_days=0)
        # 5 subdirectories => 6 list calls per side
        _write_local_tree(src, {f"d{i}/f.txt": f"v{i}".encode() for i in range(5)})
        _write_local_tree(dst, {f"d{i}/f.txt": f"v{i}".encode() for i in range(5)})

        from service.syncJob import jobService

        jid = env.create_job("/src", "/dst", scan_interval_s=0, scan_interval_t=0, remark="i00")
        t_zero_task, elapsed_00 = env.run_job(jid)
        assert t_zero_task["status"] == 2

        jobService.removeJobClient(jid)
        jid = env.create_job("/src", "/dst", scan_interval_s=0.06, scan_interval_t=0, remark="is0")
        t_s_task, elapsed_s0 = env.run_job(jid)
        assert t_s_task["status"] == 2
        # 6 source dir scans with 0.06s interval => >= 5 * 0.06 = 0.30s
        assert elapsed_s0 >= 0.25, f"scanIntervalS=0.06 did not throttle: {elapsed_s0:.3f}s"

        jobService.removeJobClient(jid)
        jid = env.create_job("/src", "/dst", scan_interval_s=0, scan_interval_t=0.06, remark="i0t")
        t_t_task, elapsed_0t = env.run_job(jid)
        assert t_t_task["status"] == 2
        assert elapsed_0t >= 0.25, f"scanIntervalT=0.06 did not throttle: {elapsed_0t:.3f}s"

        jobService.removeJobClient(jid)
        jid = env.create_job("/src", "/dst", scan_interval_s=0.05, scan_interval_t=0.05, remark="ist")
        t_st_task, elapsed_st = env.run_job(jid)
        assert t_st_task["status"] == 2
        assert elapsed_st >= 0.22, f"scanIntervalS/T=0.05 did not throttle: {elapsed_st:.3f}s"


def case_M3_02_builtin_mount_independent_gates():
    with ReleaseEnv() as env:
        _, src_a = env.add_local_mount("src_a", cache_days=0)
        _, dst_a = env.add_local_mount("dst_a", cache_days=0)
        _, src_b = env.add_local_mount("src_b", cache_days=0)
        _, dst_b = env.add_local_mount("dst_b", cache_days=0)
        _write_local_tree(src_a, {f"d{i}/a.txt": b"a" for i in range(6)})
        _write_local_tree(src_b, {f"d{i}/b.txt": b"b" for i in range(3)})

        jid_a = env.create_job("/src_a", "/dst_a", scan_interval_s=0.12, remark="slow-a")
        jid_b = env.create_job("/src_b", "/dst_b", scan_interval_s=0, remark="fast-b")

        res_a = {}
        res_b = {}
        ta = threading.Thread(target=lambda: res_a.update(zip(("task", "elapsed"), env.run_job(jid_a))))
        tb = threading.Thread(target=lambda: res_b.update(zip(("task", "elapsed"), env.run_job(jid_b))))
        ta.start()
        time.sleep(0.05)
        tb.start()
        tb.join(timeout=30)
        ta.join(timeout=30)
        assert res_a["task"]["status"] == 2 and res_b["task"]["status"] == 2
        assert res_a["elapsed"] >= 0.55, f"slow mount A unexpectedly fast: {res_a['elapsed']:.3f}s"
        assert res_b["elapsed"] < res_a["elapsed"] * 0.7, (
            f"mount B ({res_b['elapsed']:.3f}s) was blocked by mount A ({res_a['elapsed']:.3f}s)"
        )


def case_M3_03_openlist_scan_intervals():
    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackOpenListServer(async_copy=True, copy_delay=0.001).start())
        for i in range(4):
            srv.put_file(f"/src/d{i}/f.txt", b"data")
            srv.put_file(f"/dst-a/d{i}/f.txt", b"data")
        eid = env.add_openlist_engine(srv.url)
        jid = env.create_job("/src", "/dst-a", engine_id=eid, scan_interval_s=0.07, scan_interval_t=0.07)
        t, elapsed = env.run_job(jid)
        assert t["status"] == 2
        assert elapsed >= 0.24, f"OpenList scanInterval did not throttle: {elapsed:.3f}s"


# ===========================================================================
# MODULE M4: Full Cross-Storage Matrix (2 Engines x 8 Built-in Drivers)
# ===========================================================================

def case_M4_01_local_to_local():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        files = _make_standard_payloads(include_large=True)
        _write_local_tree(src, files)
        jid = env.create_job("/src", "/dst", method=1)
        assert env.run_job(jid)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(dst), files, "M4_01 local->local")


def case_M4_02_local_webdav_auth_and_tls():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        files = _make_standard_payloads(include_large=True)
        _write_local_tree(src, files)

        # 1) Digest auth (verify zero extra OPTIONS after warm-up on single worker!)
        digest_dir = env.path("dav_digest")
        srv_digest = env.track_server(LoopbackWebDavServer(digest_dir, auth_mode="digest").start())
        env.add_webdav_mount("dav_digest", srv_digest.url, concurrency=1)
        jid_d = env.create_job("/src", "/dav_digest", method=1)
        assert env.run_job(jid_d)[0]["status"] == 2
        _assert_tree_eq(srv_digest.tree_snapshot(), files, "M4_02 Digest")
        # 6 files uploaded sequentially on 1 worker => OPTIONS should stay tiny (<= 4), NOT 3*6=18!
        assert srv_digest.method_counts["OPTIONS"] <= 4, (
            f"Digest OPTIONS not reused: {srv_digest.method_counts['OPTIONS']}"
        )

        # 2) Anonymous auth + reverse sync WebDAV -> Local
        anon_dir = env.path("dav_anon")
        srv_anon = env.track_server(LoopbackWebDavServer(anon_dir, auth_mode="none").start())
        env.add_webdav_mount("dav_anon", srv_anon.url, username="", password="")
        assert env.run_job(env.create_job("/src", "/dav_anon", method=0))[0]["status"] == 2
        _assert_tree_eq(srv_anon.tree_snapshot(), files, "M4_02 Anonymous upload")
        _, back = env.add_local_mount("back")
        assert env.run_job(env.create_job("/dav_anon", "/back", method=0))[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(back), files, "M4_02 WebDAV->Local download")

        # 3) Self-signed HTTPS (verify_tls=False)
        tls_dir = env.path("dav_tls")
        srv_tls = env.track_server(LoopbackWebDavServer(tls_dir, auth_mode="basic", use_tls=True).start())
        env.add_webdav_mount("dav_tls", srv_tls.url, verify_tls=False)
        assert env.run_job(env.create_job("/src", "/dav_tls", method=0))[0]["status"] == 2
        _assert_tree_eq(srv_tls.tree_snapshot(), files, "M4_02 Self-signed HTTPS")

        # 4) 302 cross-origin redirect strips Authorization header!
        cdn_dir = env.path("dav_cdn")
        _write_local_tree(cdn_dir, {"red.bin": b"redirected-payload-12345"})
        srv_cdn = env.track_server(LoopbackWebDavServer(cdn_dir, base_path="/cdn", auth_mode="none").start())
        front_dir = env.path("dav_front")
        _write_local_tree(front_dir, {"red.bin": b"redirected-payload-12345"})
        srv_front = env.track_server(
            LoopbackWebDavServer(front_dir, auth_mode="basic", redirect_get_base=srv_cdn.url).start()
        )
        env.add_webdav_mount("dav_front", srv_front.url)
        _, red_dst = env.add_local_mount("red_dst")
        assert env.run_job(env.create_job("/dav_front", "/red_dst", method=0))[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(red_dst), {"red.bin": b"redirected-payload-12345"}, "M4_02 302 download")
        cdn_gets = [hdrs for m, _, hdrs in srv_cdn.requests_log if m == "GET"]
        assert cdn_gets, "redirect target never received GET"
        for hdrs in cdn_gets:
            assert not any(k.lower() == "authorization" for k in hdrs), "Authorization leaked on cross-origin 302!"


def case_M4_03_webdav_to_webdav_copy_and_fallback():
    with ReleaseEnv() as env:
        # 1) Server-side COPY on same mount
        dav_dir = env.path("dav_copy")
        os.makedirs(os.path.join(dav_dir, "src"), exist_ok=True)
        os.makedirs(os.path.join(dav_dir, "dst"), exist_ok=True)
        files = _make_standard_payloads(include_large=False)
        _write_local_tree(os.path.join(dav_dir, "src"), files)
        srv = env.track_server(LoopbackWebDavServer(dav_dir, auth_mode="basic").start())
        env.add_webdav_mount("dav", srv.url)
        assert env.run_job(env.create_job("/dav/src", "/dav/dst", method=1))[0]["status"] == 2
        _assert_tree_eq(srv.tree_snapshot("dst"), files, "M4_03 server-side COPY")
        assert srv.method_counts["COPY"] == len(files), f"expected {len(files)} COPY calls, got {srv.method_counts['COPY']}"
        assert srv.method_counts["GET"] == 0, f"server-side COPY should not GET: {srv.method_counts['GET']}"

        # 2) Reverse-proxy COPY error fallback (400 / 403 / 502)
        for status_code in (400, 403, 502):
            fb_dir = env.path(f"dav_fb_{status_code}")
            os.makedirs(os.path.join(fb_dir, "s"), exist_ok=True)
            os.makedirs(os.path.join(fb_dir, "d"), exist_ok=True)
            _write_local_tree(os.path.join(fb_dir, "s"), {"x.bin": b"proxy-fallback-bytes"})
            srv_fb = env.track_server(
                LoopbackWebDavServer(fb_dir, auth_mode="basic", copy_error_status=status_code).start()
            )
            env.add_webdav_mount(f"dav_fb_{status_code}", srv_fb.url)
            assert env.run_job(env.create_job(f"/dav_fb_{status_code}/s", f"/dav_fb_{status_code}/d"))[0]["status"] == 2
            _assert_tree_eq(srv_fb.tree_snapshot("d"), {"x.bin": b"proxy-fallback-bytes"}, f"M4_03 fallback {status_code}")


def case_M4_04_local_s3_and_s3_copy():
    from service.storage.drivers import s3 as s3_mod

    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackS3Server(buckets=("bkt",)).start())
        _, loc = env.add_local_mount("loc")
        env.add_s3_mount("s3a", srv.endpoint, bucket="bkt", root_path="/src")
        env.add_s3_mount("s3b", srv.endpoint, bucket="bkt", root_path="/dst")
        env.add_s3_mount("s3all", srv.endpoint, bucket="bkt", root_path="/")
        files = _make_standard_payloads(include_large=True)
        _write_local_tree(loc, files)

        # Lower S3 MIN_PART_SIZE temporarily to exercise real multipart upload on the 1.25 MiB file!
        with patch.object(s3_mod, "MIN_PART_SIZE", 512 * 1024):
            assert env.run_job(env.create_job("/loc", "/s3a", method=1))[0]["status"] == 2
        _assert_tree_eq(srv.tree_snapshot("bkt", "src"), files, "M4_04 Local->S3 (incl multipart)")
        assert srv.api_counts["create_multipart"] >= 1, "expected multipart upload to trigger"

        # Same-mount S3 -> S3 server-side CopyObject
        srv.put_object("bkt", "dst/", b"")
        assert env.run_job(env.create_job("/s3all/src", "/s3all/dst", method=1))[0]["status"] == 2
        _assert_tree_eq(srv.tree_snapshot("bkt", "dst"), files, "M4_04 S3->S3 CopyObject")
        assert srv.api_counts["copy_object"] >= len(files)

        # S3 -> Local download
        _, back = env.add_local_mount("back")
        assert env.run_job(env.create_job("/s3b", "/back", method=0))[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(back), files, "M4_04 S3->Local")

        # S3 CopyObject 501 NotImplemented fallback
        srv_fb = env.track_server(LoopbackS3Server(buckets=("fb",), copy_not_implemented=True).start())
        srv_fb.put_object("fb", "a/hi.bin", b"fallback-s3")
        srv_fb.put_object("fb", "b/", b"")
        env.add_s3_mount("s3fb", srv_fb.endpoint, bucket="fb", root_path="/")
        assert env.run_job(env.create_job("/s3fb/a", "/s3fb/b", method=0))[0]["status"] == 2
        _assert_tree_eq(srv_fb.tree_snapshot("fb", "b"), {"hi.bin": b"fallback-s3"}, "M4_04 S3 CopyObject 501 fallback")


def case_M4_05_local_aliyun_and_rapid_multitarget():
    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackAliyunServer(drive_ids=("drv-src", "drv-dst1", "drv-dst2")).start())
        _, loc = env.add_local_mount("loc")
        env.add_aliyun_mount("ali_src", srv.url, "drv-src", rapid_upload=True)
        env.add_aliyun_mount("ali_d1", srv.url, "drv-dst1", rapid_upload=True)
        env.add_aliyun_mount("ali_d2", srv.url, "drv-dst2", rapid_upload=True)
        files = _make_standard_payloads(include_large=False)
        _write_local_tree(loc, files)

        # Local -> Aliyun (full upload)
        assert env.run_job(env.create_job("/loc", "/ali_src", method=1))[0]["status"] == 2
        _assert_tree_eq(srv.tree_snapshot("drv-src"), files, "M4_05 Local->Aliyun")

        # Aliyun -> 2x Aliyun multi-target rapid upload
        assert env.run_job(env.create_job("/ali_src", "/ali_d1:/ali_d2", method=1))[0]["status"] == 2
        _assert_tree_eq(srv.tree_snapshot("drv-dst1"), files, "M4_05 Aliyun->dst1")
        _assert_tree_eq(srv.tree_snapshot("drv-dst2"), files, "M4_05 Aliyun->dst2")
        assert srv.api_counts["rapid_upload"] >= 2, f"expected rapid_upload > 0, got {srv.api_counts['rapid_upload']}"

        # Aliyun -> Local download
        _, back = env.add_local_mount("back")
        assert env.run_job(env.create_job("/ali_d1", "/back", method=0))[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(back), files, "M4_05 Aliyun->Local")


def case_M4_06_ftp_sftp_smb_roundtrip():
    with ReleaseEnv() as env:
        ftp_peer = TreeFtpPeer(initial_dirs=("/", "/ftproot"))
        sftp_peer = TreeSftpPeer(initial_dirs=("/", "/sftproot"))
        smb_client = TreeSmbClient("smb.test", "share", initial_subdirs=("smbroot",))
        files = _make_standard_payloads(include_large=False)

        with patch_protocol_peers(
            ftp_peers={("ftp.test", 21): ftp_peer},
            sftp_peers={("sftp.test", 22): sftp_peer},
            smb_clients={("smb.test", "share"): smb_client},
        ):
            _, loc = env.add_local_mount("loc")
            _write_local_tree(loc, files)
            env.add_ftp_mount("ftp", host="ftp.test", port=21, root_path="/ftproot")
            env.add_sftp_mount("sftp", host="sftp.test", port=22, root_path="/sftproot")
            env.add_smb_mount("smb", host="smb.test", share="share", root_path="smbroot")

            # Fan out Local -> FTP + SFTP + SMB in a single job
            jid_fan = env.create_job("/loc", "/ftp:/sftp:/smb", method=1)
            assert env.run_job(jid_fan)[0]["status"] == 2
            _assert_tree_eq(ftp_peer.tree_snapshot("/ftproot"), files, "M4_06 Local->FTP")
            _assert_tree_eq(sftp_peer.tree_snapshot("/sftproot"), files, "M4_06 Local->SFTP")
            _assert_tree_eq(smb_client.tree_snapshot("smbroot"), files, "M4_06 Local->SMB")

            # Round-trip back from each to Local + verify mirror deletion
            for mname in ("ftp", "sftp", "smb"):
                _, out_dir = env.add_local_mount(f"back_{mname}")
                assert env.run_job(env.create_job(f"/{mname}", f"/back_{mname}", method=0))[0]["status"] == 2
                _assert_tree_eq(_read_local_tree(out_dir), files, f"M4_06 {mname}->Local")

            # Overwrite + delete in mirror mode on all 3 protocol peers
            Path(loc, "docs/readme.txt").write_bytes(b"v2-changed-content")
            Path(loc, "one.bin").unlink()
            assert env.run_job(jid_fan)[0]["status"] == 2
            exp2 = dict(files)
            exp2["docs/readme.txt"] = b"v2-changed-content"
            del exp2["one.bin"]
            _assert_tree_eq(ftp_peer.tree_snapshot("/ftproot"), exp2, "M4_06 FTP mirror R2")
            _assert_tree_eq(sftp_peer.tree_snapshot("/sftproot"), exp2, "M4_06 SFTP mirror R2")
            _assert_tree_eq(smb_client.tree_snapshot("smbroot"), exp2, "M4_06 SMB mirror R2")


def case_M4_07_cross_cloud_matrix():
    with ReleaseEnv() as env:
        dav_dir = env.path("dav_xc")
        dav_srv = env.track_server(LoopbackWebDavServer(dav_dir, auth_mode="basic").start())
        s3_srv = env.track_server(LoopbackS3Server(buckets=("xc",)).start())
        ali_srv = env.track_server(LoopbackAliyunServer(drive_ids=("drv-xc",)).start())
        ftp_peer = TreeFtpPeer(initial_dirs=("/", "/f"))
        sftp_peer = TreeSftpPeer(initial_dirs=("/", "/sf"))
        smb_client = TreeSmbClient("smb.xc", "share", initial_subdirs=("sm",))

        files = _make_standard_payloads(include_large=False)
        _write_local_tree(dav_dir, files)
        for rel, data in files.items():
            ftp_peer.put_file("/f/" + rel, data)
            sftp_peer.put_file("/sf/" + rel, data)
            smb_client.put_file("sm/" + rel, data)

        with patch_protocol_peers(
            ftp_peers={("ftp.xc", 21): ftp_peer},
            sftp_peers={("sftp.xc", 22): sftp_peer},
            smb_clients={("smb.xc", "share"): smb_client},
        ):
            env.add_webdav_mount("dav", dav_srv.url)
            env.add_s3_mount("s3", s3_srv.endpoint, bucket="xc", root_path="/from_dav")
            env.add_s3_mount("s3_sftp", s3_srv.endpoint, bucket="xc", root_path="/from_sftp")
            env.add_aliyun_mount("ali", ali_srv.url, "drv-xc")
            env.add_ftp_mount("ftp", host="ftp.xc", root_path="/f")
            env.add_sftp_mount("sftp", host="sftp.xc", root_path="/sf")
            env.add_smb_mount("smb", host="smb.xc", share="share", root_path="sm")
            dav2_dir = env.path("dav_xc2")
            dav2_srv = env.track_server(LoopbackWebDavServer(dav2_dir, auth_mode="digest").start())
            env.add_webdav_mount("dav2", dav2_srv.url)

            # Chain 1: WebDAV -> S3 -> Aliyun -> WebDAV2
            assert env.run_job(env.create_job("/dav", "/s3", method=1))[0]["status"] == 2
            _assert_tree_eq(s3_srv.tree_snapshot("xc", "from_dav"), files, "M4_07 WebDAV->S3")
            assert env.run_job(env.create_job("/s3", "/ali", method=1))[0]["status"] == 2
            _assert_tree_eq(ali_srv.tree_snapshot("drv-xc"), files, "M4_07 S3->Aliyun")
            assert env.run_job(env.create_job("/ali", "/dav2", method=1))[0]["status"] == 2
            _assert_tree_eq(dav2_srv.tree_snapshot(), files, "M4_07 Aliyun->WebDAV")

            # Chain 2: FTP -> WebDAV, SFTP -> S3, SMB -> Local
            dav3_dir = env.path("dav_xc3")
            dav3_srv = env.track_server(LoopbackWebDavServer(dav3_dir, auth_mode="basic").start())
            env.add_webdav_mount("dav3", dav3_srv.url)
            _, loc_out = env.add_local_mount("loc_out")
            assert env.run_job(env.create_job("/ftp", "/dav3", method=0))[0]["status"] == 2
            _assert_tree_eq(dav3_srv.tree_snapshot(), files, "M4_07 FTP->WebDAV")
            assert env.run_job(env.create_job("/sftp", "/s3_sftp", method=0))[0]["status"] == 2
            _assert_tree_eq(s3_srv.tree_snapshot("xc", "from_sftp"), files, "M4_07 SFTP->S3")
            assert env.run_job(env.create_job("/smb", "/loc_out", method=0))[0]["status"] == 2
            _assert_tree_eq(_read_local_tree(loc_out), files, "M4_07 SMB->Local")


def case_M4_08_crypt_over_all_backings():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        # Include 0B, 1B, 1MiB, 2.5MiB (multi-block chunked AEAD), unicode, and >139B long filename!
        long_name = "超长文件名_" + ("abcdefghij" * 16) + ".bin"
        assert len(long_name.encode("utf-8")) > 160
        block = hashlib.sha256(b"crypt-seed").digest()
        files = {
            "empty.bin": b"",
            "one.bin": b"\x7f",
            "chunk_1mb.bin": block * (32 * 1024),            # 1 MiB
            "chunk_2_5mb.bin": block * (80 * 1024) + b"end", # 2.5 MiB + 3B
            f"子目录/{long_name}": b"long-filename-sidecar-payload",
        }
        _write_local_tree(src, files)

        # 4 backing stores: Local, WebDAV, S3, Aliyun
        loc_b_id, loc_b_dir = env.add_local_mount("b_local")
        dav_dir = env.path("b_dav")
        dav_srv = env.track_server(LoopbackWebDavServer(dav_dir, auth_mode="basic").start())
        dav_b_id = env.add_webdav_mount("b_dav", dav_srv.url)
        s3_srv = env.track_server(LoopbackS3Server(buckets=("cbkt",)).start())
        s3_b_id = env.add_s3_mount("b_s3", s3_srv.endpoint, bucket="cbkt")
        ali_srv = env.track_server(LoopbackAliyunServer(drive_ids=("drv-crypt",), allow_rapid=False).start())
        ali_b_id = env.add_aliyun_mount("b_ali", ali_srv.url, "drv-crypt", rapid_upload=False)

        specs = [
            ("c_local_enc", loc_b_id, True, lambda: _read_local_tree(loc_b_dir)),
            ("c_dav_plain", dav_b_id, False, lambda: dav_srv.tree_snapshot()),
            ("c_s3_enc", s3_b_id, True, lambda: s3_srv.tree_snapshot("cbkt")),
            ("c_ali_plain", ali_b_id, False, lambda: ali_srv.tree_snapshot("drv-crypt")),
        ]
        for cname, bid, enc_dirs, raw_snap_fn in specs:
            env.add_crypt_mount(cname, bid, target_path="/", encrypt_dir_names=enc_dirs)
            # Encrypt upload
            assert env.run_job(env.create_job("/src", f"/{cname}", method=1))[0]["status"] == 2
            raw_snap = raw_snap_fn()
            # Must contain ciphertext + sidecar record (tsb-n-) for >139B filename, never plaintext
            assert any("tsb-n-" in k.lower() for k in raw_snap), f"{cname}: expected tsb-n- long-name record"
            assert all(b"long-filename-sidecar-payload" not in v for v in raw_snap.values()), (
                f"{cname}: plaintext leaked into backing storage!"
            )
            # Decrypt download round-trip
            _, out_dir = env.add_local_mount(f"dec_{cname}")
            assert env.run_job(env.create_job(f"/{cname}", f"/dec_{cname}", method=0))[0]["status"] == 2
            _assert_tree_eq(_read_local_tree(out_dir), files, f"M4_08 decrypt {cname}")


def case_M4_09_heterogeneous_4target_fanout():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst_loc = env.add_local_mount("dst_loc")
        dav_dir = env.path("dst_dav")
        dav_srv = env.track_server(LoopbackWebDavServer(dav_dir, auth_mode="digest").start())
        env.add_webdav_mount("dst_dav", dav_srv.url)
        s3_srv = env.track_server(LoopbackS3Server(buckets=("fanout",)).start())
        env.add_s3_mount("dst_s3", s3_srv.endpoint, bucket="fanout")
        cb_id, _ = env.add_local_mount("dst_crypt_backing")
        env.add_crypt_mount("dst_crypt", cb_id, target_path="/", encrypt_dir_names=True)

        files = _make_standard_payloads(include_large=False)
        _write_local_tree(src, files)
        jid = env.create_job("/src", "/dst_loc:/dst_dav:/dst_s3:/dst_crypt", method=1, source_mode=0)
        assert env.run_job(jid)[0]["status"] == 2

        _, dec_check = env.add_local_mount("dec_check")
        jid_dec = env.create_job("/dst_crypt", "/dec_check", method=1)
        assert env.run_job(jid_dec)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(dst_loc), files, "M4_09 R1 local")
        _assert_tree_eq(dav_srv.tree_snapshot(), files, "M4_09 R1 webdav")
        _assert_tree_eq(s3_srv.tree_snapshot("fanout"), files, "M4_09 R1 s3")
        _assert_tree_eq(_read_local_tree(dec_check), files, "M4_09 R1 crypt")

        # Round 2: mutate + delete + add -> mirror across all 4 targets
        Path(src, "docs/readme.txt").write_bytes(b"fanout-round2-updated")
        Path(src, "one.bin").unlink()
        Path(src, "added_r2.bin").write_bytes(b"brand-new-r2")
        exp2 = dict(files)
        exp2["docs/readme.txt"] = b"fanout-round2-updated"
        del exp2["one.bin"]
        exp2["added_r2.bin"] = b"brand-new-r2"

        assert env.run_job(jid)[0]["status"] == 2
        assert env.run_job(jid_dec)[0]["status"] == 2
        _assert_tree_eq(_read_local_tree(dst_loc), exp2, "M4_09 R2 local")
        _assert_tree_eq(dav_srv.tree_snapshot(), exp2, "M4_09 R2 webdav")
        _assert_tree_eq(s3_srv.tree_snapshot("fanout"), exp2, "M4_09 R2 s3")
        _assert_tree_eq(_read_local_tree(dec_check), exp2, "M4_09 R2 crypt")


def case_M4_10_openlist_full_workflows():
    for async_mode in (True, False):
        with ReleaseEnv() as env:
            srv = env.track_server(LoopbackOpenListServer(async_copy=async_mode, copy_delay=0.002).start())
            files = {"a.txt": b"alpha", "sub/b.bin": b"bravo-data"}
            for rel, data in files.items():
                srv.put_file("/src/" + rel, data)
            eid = env.add_openlist_engine(srv.url)

            # Mirror + sourceMode=1 + multi-target
            jid = env.create_job("/src", "/dst-a:/dst-b", engine_id=eid, method=1, source_mode=1)
            assert env.run_job(jid)[0]["status"] == 2
            _assert_tree_eq(srv.tree_snapshot("/dst-a"), files, f"M4_10 async={async_mode} dst-a R1")
            _assert_tree_eq(srv.tree_snapshot("/dst-b"), files, f"M4_10 async={async_mode} dst-b R1")

            # Incremental delete + add
            srv.remove_path("/src/a.txt")
            srv.put_file("/src/c.txt", b"charlie")
            assert env.run_job(jid)[0]["status"] == 2
            exp2 = {"sub/b.bin": b"bravo-data", "c.txt": b"charlie"}
            _assert_tree_eq(srv.tree_snapshot("/dst-a"), exp2, f"M4_10 async={async_mode} dst-a R2")
            _assert_tree_eq(srv.tree_snapshot("/dst-b"), exp2, f"M4_10 async={async_mode} dst-b R2")

            # Move mode
            jid_mv = env.create_job("/src", "/dst-a", engine_id=eid, method=2, source_mode=0)
            assert env.run_job(jid_mv)[0]["status"] == 2
            _assert_tree_eq(srv.tree_snapshot("/src"), {}, f"M4_10 async={async_mode} move src empty")
            _assert_tree_eq(srv.tree_snapshot("/dst-a"), exp2, f"M4_10 async={async_mode} move dst-a")


# ===========================================================================
# MODULE M5: 18 Fault-Injection, Concurrency Recovery & Safety Guard Cases
# ===========================================================================

def case_M5_F01_missing_source_root():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        _write_local_tree(dst, {"existing.txt": b"safe"})
        jid = env.create_job("/src/does_not_exist", "/dst", method=1)
        t, _ = env.run_job(jid)
        assert t["status"] == 6, f"expected status=6 on missing source root, got {t['status']}"
        _assert_tree_eq(_read_local_tree(dst), {"existing.txt": b"safe"}, "M5_F01 target untouched")


def case_M5_F02_missing_target_root_auto_recover():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        _write_local_tree(src, {"a.txt": b"auto-recover"})
        jid = env.create_job("/src", "/dst/nested/not_yet_created", method=0)
        t, _ = env.run_job(jid)
        assert t["status"] == 2
        _assert_tree_eq(_read_local_tree(os.path.join(dst, "nested", "not_yet_created")), {"a.txt": b"auto-recover"}, "M5_F02")


def case_M5_F03_partial_and_all_target_root_unreachable():
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, good = env.add_local_mount("good")
        _write_local_tree(src, {"a.txt": b"delivered"})
        # 1 good target + 1 nonexistent mount target => partial failure (status=3), healthy target still succeeds!
        jid_part = env.create_job("/src", "/good:/ghost_mount", method=0)
        t_part, _ = env.run_job(jid_part)
        assert t_part["status"] == 3, f"expected partial failure status=3, got {t_part['status']}"
        _assert_tree_eq(_read_local_tree(good), {"a.txt": b"delivered"}, "M5_F03 healthy target succeeded")

        # All targets unreachable => fatal failure status=6
        jid_all = env.create_job("/src", "/ghost_mount_a:/ghost_mount_b", method=0)
        t_all, _ = env.run_job(jid_all)
        assert t_all["status"] == 6, f"expected all-target unreachable status=6, got {t_all['status']}"


def case_M5_F04_verify_delivered_rescue_and_reject():
    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackOpenListServer(async_copy=True, copy_delay=0.002).start())
        srv.put_file("/src/rescue.bin", b"exact-match-payload")
        srv.fail_files["rescue.bin"] = "fail_after_land"
        eid = env.add_openlist_engine(srv.url)
        jid = env.create_job("/src", "/dst-a", engine_id=eid, method=0)
        t1, _ = env.run_job(jid)
        assert t1["status"] == 2, f"verifyDelivered should rescue matching landed file, got status={t1['status']}"

        # Now pre-populate dst-b with DIFFERENT size and fail copy -> verifyDelivered MUST reject rescue!
        srv.fail_files.clear()
        srv.put_file("/src/bad.bin", b"1234567890")
        srv.put_file("/dst-b/bad.bin", b"123")
        srv.fail_files["bad.bin"] = "fail"
        jid2 = env.create_job("/src", "/dst-b", engine_id=eid, method=0)
        t2, _ = env.run_job(jid2)
        assert t2["status"] == 3, f"verifyDelivered must reject mismatched size, got status={t2['status']}"


def case_M5_F05_multitarget_partial_fail_guards():
    from mapper import jobMapper

    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackOpenListServer(async_copy=True, copy_delay=0.002).start())
        srv.put_file("/src/f1.txt", b"file-one")
        srv.put_file("/src/f2.txt", b"file-two")
        srv.fail_dirs.add("/dst-b")
        eid = env.add_openlist_engine(srv.url)

        # 1) Move mode with 1 of 2 targets failing => source MUST NOT be deleted!
        jid_mv = env.create_job("/src", "/dst-a:/dst-b", engine_id=eid, method=2, source_mode=0)
        t_mv, _ = env.run_job(jid_mv)
        assert t_mv["status"] == 3
        _assert_tree_eq(srv.tree_snapshot("/src"), {"f1.txt": b"file-one", "f2.txt": b"file-two"}, "M5_F05 move preserves src")

        # 2) sourceMode=1 with 1 of 2 targets failing => snapshot MUST NOT advance for incomplete files!
        from service.syncJob import jobService
        jobService.removeJobClient(jid_mv)
        jid_sm = env.create_job("/src", "/dst-a:/dst-b", engine_id=eid, method=0, source_mode=1)
        t_sm, _ = env.run_job(jid_sm)
        assert t_sm["status"] == 3
        snap = jobMapper.getSourceSnapshot(jid_sm)["entries"]
        assert not [e for e in snap if not e["isDir"]], f"incomplete multi-target file leaked into snapshot: {snap}"


def case_M5_F06_move_source_mutated_midflight():
    from service.storage.drivers.local import LocalDriver

    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        _write_local_tree(src, {"mut.txt": b"original-123456"})
        jid = env.create_job("/src", "/dst", method=2, source_mode=0)

        orig_upload = LocalDriver.upload
        mutated = {"done": False}

        def mutate_during_upload(self, path, source, size=None, progress=None, cancel=None):
            res = orig_upload(self, path, source, size=size, progress=progress, cancel=cancel)
            if not mutated["done"] and path.endswith("mut.txt"):
                mutated["done"] = True
                p = Path(src, "mut.txt")
                p.write_bytes(b"MUTATED-NEW-DATA-99999")
                st = p.stat()
                os.utime(p, (st.st_atime + 20, st.st_mtime + 20))
            return res

        with patch.object(LocalDriver, "upload", mutate_during_upload):
            t, _ = env.run_job(jid)
        assert t["status"] == 3, f"expected move failure when source changed midflight, got {t['status']}"
        assert Path(src, "mut.txt").read_bytes() == b"MUTATED-NEW-DATA-99999", "mutated source file was deleted!"


def case_M5_F07_midstream_drop_and_rate_limit_retry():
    with ReleaseEnv() as env:
        # 1) WebDAV mid-stream drop + 429/503 retries + 409 non-empty dir delete fallback
        dav_dir = env.path("dav_flt")
        srv_dav = env.track_server(
            LoopbackWebDavServer(dav_dir, auth_mode="basic", nonempty_delete_409=True).start()
        )
        big = hashlib.sha256(b"drop-resume").digest() * 4096  # 128 KiB
        _write_local_tree(dav_dir, {"big.bin": big, "old_dir/nested/a.txt": b"bye"})
        env.add_webdav_mount("dav", srv_dav.url)
        _, loc = env.add_local_mount("loc")

        srv_dav.drop_get_once_after = 16384
        srv_dav.fault_queue.extend([
            (429, {"Retry-After": "0"}),
            (503, {"Retry-After": "0"}),
        ])
        assert env.run_job(env.create_job("/dav", "/loc", method=0))[0]["status"] == 2
        assert Path(loc, "big.bin").read_bytes() == big, "WebDAV mid-stream Range resume corrupted bytes"

        # Now mirror-delete old_dir on WebDAV when server rejects non-empty dir DELETE with 409!
        shutil.rmtree(os.path.join(loc, "old_dir"))
        assert env.run_job(env.create_job("/loc", "/dav", method=1))[0]["status"] == 2
        assert not Path(dav_dir, "old_dir").exists(), "WebDAV 409 non-empty dir recursive delete failed"

        # 2) S3 mid-stream drop + 503 retry
        s3_srv = env.track_server(LoopbackS3Server(buckets=("flt",)).start())
        s3_srv.put_object("flt", "big.bin", big)
        env.add_s3_mount("s3", s3_srv.endpoint, bucket="flt")
        _, loc2 = env.add_local_mount("loc2")
        s3_srv.drop_get_once_after = 20000
        s3_srv.fault_queue.append((503, {}))
        assert env.run_job(env.create_job("/s3", "/loc2", method=0))[0]["status"] == 2
        assert Path(loc2, "big.bin").read_bytes() == big, "S3 mid-stream Range resume corrupted bytes"


def case_M5_F08_manual_abort():
    from service.syncJob import jobService

    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackOpenListServer(async_copy=True, copy_delay=0.15).start())
        for i in range(40):
            srv.put_file(f"/src/f_{i:02d}.bin", b"0123456789")
        eid = env.add_openlist_engine(srv.url)
        jid = env.create_job("/src", "/dst-a", engine_id=eid, method=0)
        client = jobService.getJobClientById(jid)

        done = threading.Event()
        def runner():
            client.doJob()
            while client.jobDoing or client.currentJobTask is not None:
                time.sleep(0.005)
            done.set()

        th = threading.Thread(target=runner)
        th.start()
        time.sleep(0.08)
        jobService.abortJob(jid)
        assert done.wait(timeout=15), "aborted job hung"
        t = env.latest_task(jid)
        assert t["status"] == 7, f"expected aborted status=7, got {t['status']}"


def case_M5_F09_task_timeout_abort():
    with ReleaseEnv(timeout_hours=0.00008) as env:  # ~0.29 seconds
        srv = env.track_server(LoopbackOpenListServer(async_copy=True, copy_delay=0.2).start())
        for i in range(30):
            srv.put_file(f"/src/f_{i:02d}.bin", b"payload")
        eid = env.add_openlist_engine(srv.url)
        jid = env.create_job("/src", "/dst-a", engine_id=eid, method=0)
        t, elapsed = env.run_job(jid, timeout=15.0)
        assert t["status"] == 5, f"expected timeout status=5, got {t['status']}"
        assert elapsed < 10.0, f"timeout abort took too long: {elapsed:.2f}s"


def case_M5_F10_delete_running_job():
    from mapper import jobMapper
    from service.syncJob import jobService

    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackOpenListServer(async_copy=True, copy_delay=0.12).start())
        for i in range(25):
            srv.put_file(f"/src/f_{i:02d}.bin", b"payload")
        eid = env.add_openlist_engine(srv.url)
        jid = env.create_job("/src", "/dst-a", engine_id=eid, method=0)
        client = jobService.getJobClientById(jid)

        th = threading.Thread(target=client.doJob)
        th.start()
        time.sleep(0.06)
        jobService.removeJobClient(jid)
        th.join(timeout=15)
        while client.jobDoing or client.currentJobTask is not None:
            time.sleep(0.01)
        assert jobMapper.getJobTaskList({"id": jid}) == [], "deleted running job left orphan task rows"


def case_M5_F11_worker_submit_failure_and_race():
    from concurrent.futures import ThreadPoolExecutor

    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src")
        _, dst = env.add_local_mount("dst")
        _write_local_tree(src, {f"f{i}.txt": b"data" for i in range(6)})
        jid = env.create_job("/src", "/dst", method=0)

        with patch.object(ThreadPoolExecutor, "submit", side_effect=RuntimeError("simulated pool failure")):
            t, _ = env.run_job(jid)
        assert t["status"] == 6, f"expected internalAbort status=6 on submit failure, got {t['status']}"
        # ReleaseEnv.__exit__ will additionally verify active copyLimiter tokens == 0!


def case_M5_F12_live_copy_concurrency_scaling():
    from service.engine import engineService
    from service.storage import storageService
    from service.storage.drivers.local import LocalDriver

    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src", concurrency=1)
        dst_id, dst = env.add_local_mount("dst", concurrency=1)
        _write_local_tree(src, {f"f{i}.bin": b"0123456789" for i in range(12)})
        jid = env.create_job("/src", "/dst", method=0)

        orig_upload = LocalDriver.upload
        active = {"cur": 0, "peak": 0}
        lock = threading.Lock()
        first_entered = threading.Event()

        def tracked_upload(self, path, source, size=None, progress=None, cancel=None):
            with lock:
                active["cur"] += 1
                active["peak"] = max(active["peak"], active["cur"])
            first_entered.set()
            time.sleep(0.08)
            try:
                return orig_upload(self, path, source, size=size, progress=progress, cancel=cancel)
            finally:
                with lock:
                    active["cur"] -= 1

        with patch.object(LocalDriver, "upload", tracked_upload):
            result = {}
            th = threading.Thread(target=lambda: result.update(zip(("task", "elapsed"), env.run_job(jid))))
            th.start()
            assert first_entered.wait(timeout=5)
            # Dynamically scale copyConcurrency from 1 -> 4 while job is running!
            storageService.updateMount({"id": dst_id, "copyConcurrency": 4})
            th.join(timeout=20)
        assert result["task"]["status"] == 2
        assert active["peak"] >= 2, f"live concurrency scaling did not increase peak parallelism: peak={active['peak']}"
        assert engineService.getMountCopyLimiter(dst_id).limit == 4


def case_M5_F13_checkpoint_db_fail_isolation():
    from mapper import jobMapper

    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src", cache_days=30)
        _, dst = env.add_local_mount("dst", cache_days=30)
        _write_local_tree(src, {"a.txt": b"alpha", "b.txt": b"bravo"})
        jid = env.create_job("/src", "/dst", method=0, source_mode=1)

        with patch.object(jobMapper, "checkpointSourceFile", side_effect=sqlite3.OperationalError("disk full")):
            t, _ = env.run_job(jid)
        assert t["status"] == 3, f"checkpoint DB failure should yield status=3, got {t['status']}"
        from common import sqlBase
        rows = sqlBase.fetchall_to_table(
            "select initialized from job_source_snapshot_meta where jobId=?", (jid,)
        )
        assert not rows or rows[0]["initialized"] == 0, f"full snapshot committed despite checkpoint error: {rows}"


def case_M5_F14_sqlbase_tx_and_concurrent_wal():
    from common import sqlBase
    from service.syncJob import jobService

    with ReleaseEnv() as env:
        # 1) Early-return uncommitted transaction auto-rollback on pooled connection
        @sqlBase.connect_sql
        def uncommitted_insert(conn):
            conn.execute("insert into job_group (name) values (?)", ("should-rollback",))
            # Deliberately return without commit!

        with sqlBase.connection_scope():
            uncommitted_insert()
        rows = sqlBase.fetchall_to_table("select name from job_group where name=?", ("should-rollback",))
        assert rows == [], f"uncommitted connection_scope transaction leaked: {rows}"

        # 2) Nested connect_sql isolation: inner failure must NOT rollback outer committed work
        @sqlBase.connect_sql
        def nested_outer(conn):
            conn.execute("insert into job_group (name) values (?)", ("outer-row",))
            conn.commit()
            try:
                inner_fail()
            except RuntimeError:
                pass

        @sqlBase.connect_sql
        def inner_fail(conn):
            conn.execute("insert into job_group (name) values (?)", ("inner-fail",))
            raise RuntimeError("boom")

        with sqlBase.connection_scope():
            nested_outer()
        rows_outer = sqlBase.fetchall_to_table("select name from job_group where name=?", ("outer-row",))
        rows_inner = sqlBase.fetchall_to_table("select name from job_group where name=?", ("inner-fail",))
        assert len(rows_outer) == 1, f"outer committed row lost: {rows_outer}"
        assert rows_inner == [], f"inner failed row leaked: {rows_inner}"

        # 3) Broken pooled connection auto-recovery
        @sqlBase.connect_sql
        def break_pooled(conn):
            conn.close()
            conn.execute("select 1")

        with sqlBase.connection_scope():
            try:
                break_pooled()
            except sqlite3.ProgrammingError:
                pass
            # Subsequent query in the same scope must seamlessly open a fresh connection!
            ok_rows = sqlBase.fetchall_to_table("select name from job_group where name=?", ("outer-row",))
            assert len(ok_rows) == 1, "pooled connection failed to recover after sqlite3 error"

        # 3) Concurrent dual-job execution + aggressive UI polling under SQLite WAL
        _, s1 = env.add_local_mount("s1")
        _, d1 = env.add_local_mount("d1")
        _, s2 = env.add_local_mount("s2")
        _, d2 = env.add_local_mount("d2")
        _write_local_tree(s1, {f"a_{i}.txt": b"aaa" for i in range(40)})
        _write_local_tree(s2, {f"b_{i}.txt": b"bbb" for i in range(40)})
        j1 = env.create_job("/s1", "/d1", method=1)
        j2 = env.create_job("/s2", "/d2", method=1)

        stop_poll = threading.Event()
        poll_errors = []

        def poller():
            while not stop_poll.is_set():
                for jid in (j1, j2):
                    try:
                        jobService.getJobCurrent(jid)
                        jobService.getJobCurrent(jid, 2, pageNum=1, pageSize=10)
                    except Exception as exc:
                        poll_errors.append(exc)
                time.sleep(0.01)

        pth = threading.Thread(target=poller, daemon=True)
        pth.start()
        out1, out2 = {}, {}
        t1 = threading.Thread(target=lambda: out1.update(zip(("t", "e"), env.run_job(j1))))
        t2 = threading.Thread(target=lambda: out2.update(zip(("t", "e"), env.run_job(j2))))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        stop_poll.set()
        pth.join(timeout=3)
        assert not poll_errors, f"UI polling hit DB errors: {poll_errors}"
        assert out1["t"]["status"] == 2 and out2["t"]["status"] == 2


def case_M5_F15_local_safety_and_hardlinks():
    from service.storage import localAccess, storageService
    from service.storage.drivers.local import LocalDriver

    with ReleaseEnv() as env:
        # 1) Protected path (app repo root & data dir) MUST be rejected as local mount
        for bad_path in (str(REPO_ROOT), os.path.join(env.tmpdir, "data")):
            raised = False
            try:
                storageService.addMount({
                    "engineId": env.taosync_id,
                    "name": "bad_mount",
                    "driverType": "local",
                    "config": {"root_path": bad_path},
                })
            except Exception as exc:
                raised = isinstance(exc, (localAccess.LocalPathError, ValueError))
            assert raised, f"protected path was not rejected: {bad_path}"

        # 2) Path traversal escaping root MUST be rejected
        _, loc = env.add_local_mount("loc")
        drv = LocalDriver({"root_path": loc})
        escaped = False
        try:
            drv.list("/../../etc")
        except Exception:
            escaped = True
        assert escaped, "LocalDriver allowed path traversal"

        # 3) Symlink inside local mount (when OS allows creating symlinks) is excluded/rejected
        outside = Path(env.tmpdir, "outside_secret.txt")
        outside.write_bytes(b"top-secret")
        link_path = Path(loc, "evil_link.txt")
        try:
            os.symlink(str(outside), str(link_path))
        except OSError:
            pass  # Unprivileged Windows may disallow symlink creation; skip symlink-only subcheck
        else:
            entries = drv.list("/")
            assert all(e["name"] != "evil_link.txt" for e in entries), "LocalDriver listed symlink!"


def case_M5_F16_path_overlap_and_crypt_migration_guard():
    from service.storage import storageService

    with ReleaseEnv() as env:
        _, loc = env.add_local_mount("loc")
        b_id, b_dir = env.add_local_mount("backing")
        env.add_crypt_mount("vault", b_id, target_path="/", encrypt_dir_names=True)

        # 1) Direct overlap & parent-child overlap rejected
        for s, d in (("/loc", "/loc"), ("/loc", "/loc/sub"), ("/loc/sub", "/loc"), ("/backing", "/vault")):
            rejected = False
            try:
                env.create_job(s, d)
            except Exception:
                rejected = True
            assert rejected, f"overlapping job paths were NOT rejected: {s} -> {d}"

        # 2) Moving backing mount root while active Crypt mount depends on it MUST be blocked!
        other_dir = env.path("other_backing_dir")
        os.makedirs(other_dir, exist_ok=True)
        blocked = False
        try:
            storageService.updateMount({
                "id": b_id,
                "name": "backing",
                "driverType": "local",
                "config": {"root_path": other_dir},
            })
        except Exception:
            blocked = True
        assert blocked, "updateMount allowed moving backing mount referenced by active Crypt mount!"


def case_M5_F17_file_retry_task_full_lifecycle():
    from service.syncJob import jobService

    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackOpenListServer(async_copy=True, copy_delay=0.02).start())
        srv.put_file("/src/ok.txt", b"ok")
        srv.put_file("/src/r1.txt", b"retry-1")
        srv.put_file("/src/r2.txt", b"retry-2")
        srv.fail_files["r1.txt"] = "fail"
        srv.fail_files["r2.txt"] = "fail"
        eid = env.add_openlist_engine(srv.url)
        jid = env.create_job("/src", "/dst-a", engine_id=eid, method=2)

        t1, _ = env.run_job(jid)
        assert t1["status"] == 3
        assert srv.tree_snapshot("/src") == {"r1.txt": b"retry-1", "r2.txt": b"retry-2"}

        # Fix failure & retry ONLY r1 first, then append r2 into the live FileRetryTask!
        srv.fail_files.clear()
        details = jobService.getTaskDetails({"taskId": t1["id"], "status": 7, "pageNum": 1, "pageSize": 20})
        rows = details["dataList"] if isinstance(details, dict) else details
        by_name = {r["fileName"]: r["id"] for r in rows}
        assert set(by_name.keys()) == {"r1.txt", "r2.txt"}

        srv.copy_delay = 0.08
        r_first = jobService.retryFile(t1["id"], by_name["r1.txt"])
        assert r_first["count"] == 1
        # Append r2 into running FileRetryTask (or start second if first already done)
        r_second = jobService.retryFile(t1["id"], by_name["r2.txt"])
        assert r_second["count"] == 1

        client = jobService.getJobClientById(jid)
        deadline = time.monotonic() + 15
        while client.jobDoing or client.currentJobTask is not None:
            assert time.monotonic() < deadline, "FileRetryTask hung"
            time.sleep(0.01)

        # Verify both retried move items landed AND source emptied!
        _assert_tree_eq(srv.tree_snapshot("/dst-a"), {"ok.txt": b"ok", "r1.txt": b"retry-1", "r2.txt": b"retry-2"}, "M5_F17 retry dst")
        _assert_tree_eq(srv.tree_snapshot("/src"), {}, "M5_F17 retry move cleaned src")

        # Verify retry metadata attached to original task details
        details_after = jobService.getTaskDetails({"taskId": t1["id"], "status": 7, "pageNum": 1, "pageSize": 20})
        rows_after = details_after["dataList"] if isinstance(details_after, dict) else details_after
        assert all(r.get("retry", {}).get("status") == 2 for r in rows_after), f"expected retry status=2: {rows_after}"

        # Also test aborting a running bulk FileRetryTask!
        for i in range(10):
            srv.put_file(f"/src/ab_{i}.txt", b"abort-retry")
            srv.fail_files[f"ab_{i}.txt"] = "fail"
        srv.copy_delay = 0.01
        t_fail, _ = env.run_job(jid)
        assert t_fail["status"] == 3
        srv.fail_files.clear()
        srv.copy_delay = 0.15
        bulk = jobService.retryFiles(t_fail["id"])
        assert bulk["count"] == 10
        time.sleep(0.05)
        jobService.abortJob(jid)
        deadline = time.monotonic() + 15
        while client.jobDoing or client.currentJobTask is not None:
            assert time.monotonic() < deadline, "aborted FileRetryTask hung"
            time.sleep(0.01)
        t_ab = env.latest_task(jid)
        assert t_ab["status"] == 7, f"expected aborted retry task status=7, got {t_ab['status']}"


def case_M5_F18_job_link_cascade():
    from service.syncJob import jobLinks, jobService

    with ReleaseEnv() as env:
        _, a = env.add_local_mount("a")
        _, b = env.add_local_mount("b")
        _, c = env.add_local_mount("c")
        _write_local_tree(a, {"chain.txt": b"A->B->C"})
        j1 = env.create_job("/a", "/b", method=1, remark="link-1")
        j2 = env.create_job("/b", "/c", method=1, remark="link-2")

        # condition='success', delay=0 minutes -> completing j1 schedules & runs j2!
        jobLinks.create({"source": j1, "targets": [j2], "condition": "success", "minutes": 0})
        assert env.run_job(j1)[0]["status"] == 2
        # Trigger due linked jobs synchronously (or let background scheduler finish) and wait for j2 to complete
        jobLinks.dispatchDue()
        c2 = jobService.getJobClientById(j2)
        deadline = time.monotonic() + 15.0
        while True:
            t2 = env.latest_task(j2)
            if t2 is not None and t2["status"] == 2 and not c2.jobDoing and c2.currentJobTask is None:
                break
            assert time.monotonic() < deadline, f"linked job j2 did not finish: task={t2}"
            time.sleep(0.01)
        _assert_tree_eq(_read_local_tree(c), {"chain.txt": b"A->B->C"}, "M5_F18 jobLink A->B->C")

        # Verify cycle detection rejects j2 -> j1
        cycle_rejected = False
        try:
            jobLinks.create({"source": j2, "targets": [j1], "condition": "success", "minutes": 0})
        except ValueError:
            cycle_rejected = True
        assert cycle_rejected, "jobLinks failed to reject circular dependency"

        # Verify partial failure (status=3): 'success' skips, 'finished' triggers; fatal (status=6) skips both!
        _, d_skip = env.add_local_mount("d_skip")
        _, e_fin = env.add_local_mount("e_fin")
        _, f_fatal = env.add_local_mount("f_fatal")
        j_partial = env.create_job("/a", "/b:/ghost_missing", method=0, remark="link-partial")
        j_skip = env.create_job("/b", "/d_skip", method=0, remark="link-skip")
        j_fin = env.create_job("/b", "/e_fin", method=0, remark="link-finished")
        jobLinks.create({"source": j_partial, "targets": [j_skip], "condition": "success", "minutes": 0})
        jobLinks.create({"source": j_partial, "targets": [j_fin], "condition": "finished", "minutes": 0})
        assert env.run_job(j_partial)[0]["status"] == 3
        jobLinks.dispatchDue()
        cf = jobService.getJobClientById(j_fin)
        deadline = time.monotonic() + 15.0
        while True:
            tf = env.latest_task(j_fin)
            if tf is not None and tf["status"] == 2 and not cf.jobDoing and cf.currentJobTask is None:
                break
            assert time.monotonic() < deadline, f"linked job j_fin did not finish on status=3: task={tf}"
            time.sleep(0.01)
        _assert_tree_eq(_read_local_tree(e_fin), {"chain.txt": b"A->B->C"}, "M5_F18 condition='finished' fires on status=3")
        assert _read_local_tree(d_skip) == {}, "condition='success' must NOT trigger on status=3"

        j_fatal = env.create_job("/a/missing_sub", "/b", method=0, remark="link-fatal")
        j_fatal_dst = env.create_job("/b", "/f_fatal", method=0, remark="link-fatal-dst")
        jobLinks.create({"source": j_fatal, "targets": [j_fatal_dst], "condition": "finished", "minutes": 0})
        assert env.run_job(j_fatal)[0]["status"] == 6
        jobLinks.dispatchDue()
        time.sleep(0.15)
        assert _read_local_tree(f_fatal) == {}, "condition='finished' must NOT trigger on fatal status=6"


def case_M5_F19_openlist_taskinfo_abandon_cancel_and_delete_retry():
    from collections import defaultdict
    from service.syncJob import jobClient

    with ReleaseEnv() as env:
        srv = env.track_server(LoopbackOpenListServer(async_copy=True, copy_delay=0.005, emit_cookies=True).start())
        srv.put_file("/src/ok_normal.bin", b"normal-payload")
        srv.put_file("/src/ok_del_retry.bin", b"retry-del-payload")
        srv.put_file("/src/stuck_500.bin", b"stuck-500-payload")
        srv.put_file("/src/stuck_cancel_500.bin", b"stuck-cancel-500-payload")
        srv.put_file("/src/stuck_cancel_404.bin", b"stuck-cancel-404-payload")
        srv.put_file("/src/gone_404.bin", b"gone-404-payload")

        srv.fail_info_files.update({
            "stuck_500.bin": "500",
            "stuck_cancel_500.bin": "500",
            "stuck_cancel_404.bin": "500",
            "gone_404.bin": "404",
        })
        srv.fail_cancel_files.update({
            "stuck_cancel_500.bin": "500",
            "stuck_cancel_404.bin": "404",
        })
        srv.fail_delete_once_files.update({
            "ok_del_retry.bin",
            "stuck_cancel_500.bin",
        })

        eid = env.add_openlist_engine(srv.url)
        jid = env.create_job("/src", "/dst-a", engine_id=eid, method=0)

        with patch.object(jobClient.CopyItem, "waitForChange", lambda self, interval: time.sleep(0.001)):
            t, _ = env.run_job(jid, timeout=30.0)

        assert t["status"] == 3, f"expected partial failure status=3, got {t['status']}"
        assert t["parsedTaskNum"].get("failNum") == 4, f"expected 4 failed files, got {t['parsedTaskNum']}"
        assert srv.tree_snapshot("/dst-a") == {
            "ok_normal.bin": b"normal-payload",
            "ok_del_retry.bin": b"retry-del-payload",
        }

        events = defaultdict(list)
        for action, _tid, name in srv.task_events:
            events[name].append(action)

        max_fail = jobClient.MAX_TASK_INFO_FAILURES
        assert len(events["ok_normal.bin"]) >= 2 and events["ok_normal.bin"][-1] == "delete" and set(events["ok_normal.bin"][:-1]) == {"info"}, (
            f"unexpected ok_normal events: {events['ok_normal.bin']}"
        )
        assert len(events["ok_del_retry.bin"]) >= 3 and events["ok_del_retry.bin"][-2:] == ["delete", "delete"] and set(events["ok_del_retry.bin"][:-2]) == {"info"}, (
            f"unexpected ok_del_retry events: {events['ok_del_retry.bin']}"
        )
        assert events["stuck_500.bin"] == ["info"] * max_fail + ["cancel", "delete"], f"unexpected stuck_500 events: {events['stuck_500.bin']}"
        assert events["stuck_cancel_500.bin"] == ["info"] * max_fail + ["cancel", "delete"], (
            f"cancel failure must do only 1 best-effort delete, got: {events['stuck_cancel_500.bin']}"
        )
        assert events["stuck_cancel_404.bin"] == ["info"] * max_fail + ["cancel"], (
            f"cancel 404 must skip delete, got: {events['stuck_cancel_404.bin']}"
        )
        assert events["gone_404.bin"] == ["info"], f"taskInfo 404 must skip cancel/delete, got: {events['gone_404.bin']}"

        assert srv.uncancelled_orphans == 0, f"detected uncancelled orphan deletes: {srv.uncancelled_orphans}"
        remaining_names = {task["name"] for task in srv.tasks.values()}
        assert remaining_names == {"stuck_cancel_500.bin"}, (
            f"only stuck_cancel_500.bin (1st delete rejected without retry) may remain, got {remaining_names}"
        )


# ---------------------------------------------------------------------------
# Case registry & runner
# ---------------------------------------------------------------------------

ALL_CASES = [
    # M1
    ("M1", "M1_01_addonly_normal", case_M1_01_addonly_normal),
    ("M1", "M1_02_addonly_source_mode", case_M1_02_addonly_source_mode),
    ("M1", "M1_03_mirror_normal", case_M1_03_mirror_normal),
    ("M1", "M1_04_mirror_source_mode", case_M1_04_mirror_source_mode),
    ("M1", "M1_05_move_normal_multitarget", case_M1_05_move_normal_multitarget),
    ("M1", "M1_06_move_source_mode", case_M1_06_move_source_mode),
    ("M1", "M1_07_filters_exclude_and_size", case_M1_07_filters_exclude_and_size),
    ("M1", "M1_08_mirror_empty_source_guard", case_M1_08_mirror_empty_source_guard),
    ("M1", "M1_09_same_size_fingerprint_change", case_M1_09_same_size_fingerprint_change),
    # M2
    ("M2", "M2_01_cache_matrix_00_01_10_11", case_M2_01_cache_matrix_00_01_10_11),
    ("M2", "M2_02_cache_days_zero", case_M2_02_cache_days_zero),
    ("M2", "M2_03_mirror_fresh_recheck", case_M2_03_mirror_fresh_recheck),
    ("M2", "M2_04_cross_mount_alias_invalidation", case_M2_04_cross_mount_alias_invalidation),
    ("M2", "M2_05_crypt_backing_alias_invalidation", case_M2_05_crypt_backing_alias_invalidation),
    ("M2", "M2_06_openlist_refresh_policy", case_M2_06_openlist_refresh_policy),
    ("M2", "M2_07_move_and_sourcemode_with_cache", case_M2_07_move_and_sourcemode_with_cache),
    # M3
    ("M3", "M3_01_builtin_scan_intervals", case_M3_01_builtin_scan_intervals),
    ("M3", "M3_02_builtin_mount_independent_gates", case_M3_02_builtin_mount_independent_gates),
    ("M3", "M3_03_openlist_scan_intervals", case_M3_03_openlist_scan_intervals),
    # M4
    ("M4", "M4_01_local_to_local", case_M4_01_local_to_local),
    ("M4", "M4_02_local_webdav_auth_and_tls", case_M4_02_local_webdav_auth_and_tls),
    ("M4", "M4_03_webdav_to_webdav_copy_and_fallback", case_M4_03_webdav_to_webdav_copy_and_fallback),
    ("M4", "M4_04_local_s3_and_s3_copy", case_M4_04_local_s3_and_s3_copy),
    ("M4", "M4_05_local_aliyun_and_rapid_multitarget", case_M4_05_local_aliyun_and_rapid_multitarget),
    ("M4", "M4_06_ftp_sftp_smb_roundtrip", case_M4_06_ftp_sftp_smb_roundtrip),
    ("M4", "M4_07_cross_cloud_matrix", case_M4_07_cross_cloud_matrix),
    ("M4", "M4_08_crypt_over_all_backings", case_M4_08_crypt_over_all_backings),
    ("M4", "M4_09_heterogeneous_4target_fanout", case_M4_09_heterogeneous_4target_fanout),
    ("M4", "M4_10_openlist_full_workflows", case_M4_10_openlist_full_workflows),
    # M5
    ("M5", "M5_F01_missing_source_root", case_M5_F01_missing_source_root),
    ("M5", "M5_F02_missing_target_root_auto_recover", case_M5_F02_missing_target_root_auto_recover),
    ("M5", "M5_F03_partial_and_all_target_root_unreachable", case_M5_F03_partial_and_all_target_root_unreachable),
    ("M5", "M5_F04_verify_delivered_rescue_and_reject", case_M5_F04_verify_delivered_rescue_and_reject),
    ("M5", "M5_F05_multitarget_partial_fail_guards", case_M5_F05_multitarget_partial_fail_guards),
    ("M5", "M5_F06_move_source_mutated_midflight", case_M5_F06_move_source_mutated_midflight),
    ("M5", "M5_F07_midstream_drop_and_rate_limit_retry", case_M5_F07_midstream_drop_and_rate_limit_retry),
    ("M5", "M5_F08_manual_abort", case_M5_F08_manual_abort),
    ("M5", "M5_F09_task_timeout_abort", case_M5_F09_task_timeout_abort),
    ("M5", "M5_F10_delete_running_job", case_M5_F10_delete_running_job),
    ("M5", "M5_F11_worker_submit_failure_and_race", case_M5_F11_worker_submit_failure_and_race),
    ("M5", "M5_F12_live_copy_concurrency_scaling", case_M5_F12_live_copy_concurrency_scaling),
    ("M5", "M5_F13_checkpoint_db_fail_isolation", case_M5_F13_checkpoint_db_fail_isolation),
    ("M5", "M5_F14_sqlbase_tx_and_concurrent_wal", case_M5_F14_sqlbase_tx_and_concurrent_wal),
    ("M5", "M5_F15_local_safety_and_hardlinks", case_M5_F15_local_safety_and_hardlinks),
    ("M5", "M5_F16_path_overlap_and_crypt_migration_guard", case_M5_F16_path_overlap_and_crypt_migration_guard),
    ("M5", "M5_F17_file_retry_task_full_lifecycle", case_M5_F17_file_retry_task_full_lifecycle),
    ("M5", "M5_F18_job_link_cascade", case_M5_F18_job_link_cascade),
    ("M5", "M5_F19_openlist_taskinfo_abandon_cancel_and_delete_retry", case_M5_F19_openlist_taskinfo_abandon_cancel_and_delete_retry),
]


def run_matrix(*, modules=None, case_filter=None, verbose=True):
    _enable_high_res_timer()
    selected = []
    for mod, name, fn in ALL_CASES:
        if modules and mod not in modules:
            continue
        if case_filter and not any(f.lower() in name.lower() for f in case_filter):
            continue
        selected.append((mod, name, fn))

    results = []
    t_all = time.perf_counter()
    for idx, (mod, name, fn) in enumerate(selected, 1):
        t0 = time.perf_counter()
        status = "PASS"
        error = ""
        try:
            fn()
        except BaseException as exc:
            status = "FAIL"
            error = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        elapsed = round(time.perf_counter() - t0, 3)
        results.append({"module": mod, "name": name, "status": status, "elapsed_s": elapsed, "error": error})
        if verbose:
            mark = "OK  " if status == "PASS" else "FAIL"
            print(f"[{idx:02d}/{len(selected):02d}] {mark} {name} ({elapsed:.2f}s)", flush=True)
            if status == "FAIL":
                print(error, flush=True)

    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = sum(1 for r in results if r["status"] == "FAIL")
    return {
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "elapsed_s": round(time.perf_counter() - t_all, 2),
        "cases": results,
    }


def main():
    parser = argparse.ArgumentParser(description="TaoSync Layer 1 Orthogonal Matrix & Fault-Injection Suite")
    parser.add_argument("--module", action="append", choices=("M1", "M2", "M3", "M4", "M5"))
    parser.add_argument("--case", action="append", help="Substring filter for case names")
    parser.add_argument("--json-out", help="Optional path to write JSON results")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    summary = run_matrix(modules=args.module, case_filter=args.case, verbose=not args.quiet)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.quiet:
        print(
            f"\nLayer 1 Matrix Summary: {summary['passed']}/{summary['total']} passed, "
            f"{summary['failed']} failed in {summary['elapsed_s']:.2f}s",
            flush=True,
        )
    sys.exit(0 if summary["failed"] == 0 else 1)


if __name__ == "__main__":
    main()
