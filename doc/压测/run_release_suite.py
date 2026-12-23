"""TaoSync pre-release ultra-comprehensive verification & stress gate.

Runs the 4-layer release gate defined in doc/压测/发布前超全量测试方案.md:
  - Layer 0: Isolated CI backend & optional frontend unit tests
  - Layer 1: 48-case orthogonal matrix (M1-M5) across all 2 engines & 8 drivers
  - Layer 2: 9 isolated-process stress & soak scenarios (+ pure wall-clock pass)
  - Layer 3: Automated hard redline evaluation + concise Markdown & JSON report

Intended to run before every official release (~15-20 minutes in full mode).

Examples:
    # Full pre-release gate (Layer 0 + Layer 1 + Layer 2 full + redlines)
    python doc/压测/run_release_suite.py --report-md release-gate-report.md

    # Layer 1 orthogonal matrix only (~2 min)
    python doc/压测/run_release_suite.py --mode matrix

    # Layer 2 stress & soak only (~10-15 min)
    python doc/压测/run_release_suite.py --mode stress

    # Fast smoke run of the entire pipeline (~2 min)
    python doc/压测/run_release_suite.py --quick --skip-ci
"""

import argparse
import ctypes
import datetime
import gc
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
STRESS_SCRIPT = HERE / "run_stress_test.py"
MATRIX_SCRIPT = HERE / "release_matrix.py"
CI_SCRIPT = REPO_ROOT / "scripts" / "run-backend-tests.py"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

# Ordered carefully to keep OpenList runs separated by Aliyun runs (Windows TIME_WAIT hygiene)
BASE_STRESS_ORDER = (
    "openlist_large",
    "aliyun_multidir",
    "aliyun_flat_thrash",
    "aliyun_multitarget",
    "aliyun_soak",
    "openlist_soak",
)
PURE_TIME_SCENARIOS = (
    "openlist_large",
    "aliyun_multidir",
    "aliyun_flat_thrash",
    "aliyun_soak",
    "openlist_soak",
)
NEW_STRESS_SCENARIOS = (
    "webdav_large_soak",
    "local_and_retry_stress",
    "mixed_multistorage_soak",
)
ALL_STRESS_SCENARIOS = BASE_STRESS_ORDER + NEW_STRESS_SCENARIOS


def _enable_high_res_timer():
    if os.name == "nt":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass


def _process_rss_mb():
    from run_stress_test import process_rss_mb
    return process_rss_mb()


def _inspect_resources():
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
    return {
        "destination_locks_leaked": leaked_locks,
        "cookies_leaked": leaked_cookies,
        "active_limiters": active_limiters,
        "pool_depth": getattr(sqlBase, "_POOL_DEPTH", 0),
        "pooled_conn_open": getattr(sqlBase, "_POOLED_CONN", None) is not None,
    }


# ---------------------------------------------------------------------------
# Layer 2 New Isolated-Process Stress Workers
# ---------------------------------------------------------------------------

def _worker_webdav_large_soak(quick=False):
    """2,000-file single-dir streaming PROPFIND + 3-round Digest incremental/409-delete soak."""
    from mock_backends import LoopbackWebDavServer
    from release_matrix import ReleaseEnv, _read_local_tree, _write_local_tree

    n_files = 300 if quick else 2000
    payload = b"W" * 512
    tracemalloc.start()
    t_total = time.perf_counter()

    rounds = []
    temp_cleanup_ok = False
    resources = {}
    tcp_conns = 0
    options_r1 = 0
    options_after_r3 = 0
    method_counts = {}

    env = ReleaseEnv()
    with env:
        _, src = env.add_local_mount("src", cache_days=30)
        dav_dir = env.path("dav_root")
        srv = env.track_server(
            LoopbackWebDavServer(
                dav_dir,
                auth_mode="digest",
                nonempty_delete_409=True,
                fast_etag=True,
                emit_cookies=True,
                record_requests=False,
            ).start()
        )
        # concurrency=4 tests multi-thread Digest nonce caching & Keep-Alive pool reuse
        env.add_webdav_mount("dav", srv.url, concurrency=4, cache_days=30)

        # Round 1: Flat single directory with n_files + nested subtree
        initial = {f"flat/f_{i:04d}.bin": payload for i in range(n_files)}
        for k in range(20):
            initial[f"tree/sub_{k:02d}/item.bin"] = payload
        _write_local_tree(src, initial)
        jid = env.create_job("/src", "/dav", method=1, source_mode=1, use_cache_s=0, use_cache_t=0)

        t1, e1 = env.run_job(jid, timeout=300.0)
        assert t1["status"] == 2, f"webdav R1 failed: status={t1['status']}"
        # Force a live PROPFIND listing of the huge flat directory to measure streaming XML peak
        from service.engine import engineService
        client = engineService.getClientById(env.taosync_id)
        entries = client.fileListDetailApi("/dav/flat/", useCache=0)
        assert len(entries) == n_files, f"expected {n_files} PROPFIND entries, got {len(entries)}"
        del entries
        gc.collect()
        cur1, peak1 = tracemalloc.get_traced_memory()
        rss1, peak_rss1 = _process_rss_mb()
        options_r1 = srv.method_counts["OPTIONS"]
        rounds.append({
            "round": 1,
            "elapsed_s": round(e1, 3),
            "status": t1["status"],
            "ops": t1["parsedTaskNum"].get("successNum", 0),
            "py_cur_mb": round(cur1 / (1024 * 1024), 2),
            "py_peak_mb": round(peak1 / (1024 * 1024), 2),
            "rss_mb": round(rss1, 1),
        })

        # Round 2: Modify 10%, delete 10%, add 10% in flat dir + delete entire nested subtree (409 fallback!)
        step = max(1, n_files // 10)
        for i in range(0, step):
            p = Path(src, f"flat/f_{i:04d}.bin")
            p.write_bytes(b"M" * 640)
        for i in range(step, 2 * step):
            Path(src, f"flat/f_{i:04d}.bin").unlink()
        for i in range(n_files, n_files + step):
            Path(src, f"flat/f_{i:04d}.bin").write_bytes(b"N" * 512)
        shutil.rmtree(os.path.join(src, "tree"))

        t2, e2 = env.run_job(jid, timeout=300.0)
        assert t2["status"] == 2, f"webdav R2 failed: status={t2['status']}"
        assert not Path(dav_dir, "tree").exists(), "WebDAV 409 recursive delete did not remove tree/"
        gc.collect()
        cur2, peak2 = tracemalloc.get_traced_memory()
        rss2, _ = _process_rss_mb()
        rounds.append({
            "round": 2,
            "elapsed_s": round(e2, 3),
            "status": t2["status"],
            "ops": t2["parsedTaskNum"].get("successNum", 0),
            "py_cur_mb": round(cur2 / (1024 * 1024), 2),
            "py_peak_mb": round(peak2 / (1024 * 1024), 2),
            "rss_mb": round(rss2, 1),
        })

        # Round 3: Recreate deleted subtree (verifies _known_dirs self-heal!) + modify another 5%
        for k in range(20):
            _write_local_tree(src, {f"tree/sub_{k:02d}/reborn.bin": b"R" * 512})
        for i in range(2 * step, 2 * step + max(1, step // 2)):
            Path(src, f"flat/f_{i:04d}.bin").write_bytes(b"Z" * 700)
        t3, e3 = env.run_job(jid, timeout=300.0)
        assert t3["status"] == 2, f"webdav R3 failed: status={t3['status']}"
        assert len(list(Path(dav_dir, "flat").iterdir())) == n_files
        assert Path(dav_dir, "tree/sub_00/reborn.bin").read_bytes() == b"R" * 512
        gc.collect()
        cur3, peak3 = tracemalloc.get_traced_memory()
        rss3, peak_rss3 = _process_rss_mb()
        options_after_r3 = srv.method_counts["OPTIONS"]
        tcp_conns = srv.tcp_connections
        method_counts = dict(srv.method_counts)
        resources = _inspect_resources()
        rounds.append({
            "round": 3,
            "elapsed_s": round(e3, 3),
            "status": t3["status"],
            "ops": t3["parsedTaskNum"].get("successNum", 0),
            "py_cur_mb": round(cur3 / (1024 * 1024), 2),
            "py_peak_mb": round(peak3 / (1024 * 1024), 2),
            "rss_mb": round(rss3, 1),
        })

    temp_cleanup_ok = True  # ReleaseEnv.__exit__ enforces shutil.rmtree(ignore_errors=False)
    tracemalloc.stop()
    steady_delta = round(rounds[-1]["py_cur_mb"] - rounds[1]["py_cur_mb"], 2)
    return {
        "scenario": "webdav_large_soak",
        "quick": quick,
        "files_per_flat_dir": n_files,
        "elapsed_s": round(time.perf_counter() - t_total, 2),
        "rounds": rounds,
        "py_peak_mb": max(r["py_peak_mb"] for r in rounds),
        "rss_peak_mb": round(peak_rss3, 1),
        "steady_py_delta_mb": steady_delta,
        "tcp_connections": tcp_conns,
        "options_r1": options_r1,
        "steady_extra_options": max(0, options_after_r3 - options_r1),
        "method_counts": method_counts,
        "temp_cleanup_ok": temp_cleanup_ok,
        **resources,
    }


def _worker_local_and_retry_stress(quick=False):
    """2,000-file Local sourceMode=1 sync + 1,500-item single-batch FileRetryTask stress."""
    from mock_backends import LoopbackOpenListServer
    from release_matrix import ReleaseEnv, _write_local_tree
    from service.syncJob import jobService

    n_local_dirs = 10 if quick else 20
    n_local_per_dir = 30 if quick else 100  # 300 quick / 2,000 full
    n_retry = 200 if quick else 1500
    tracemalloc.start()
    t_total = time.perf_counter()

    with ReleaseEnv() as env:
        # Phase A: Local -> Local sourceMode=1 (2,000 files)
        _, src = env.add_local_mount("src", concurrency=8, cache_days=30)
        _, dst = env.add_local_mount("dst", concurrency=8, cache_days=30)
        local_files = {
            f"d_{d:02d}/f_{f:03d}.bin": f"local-{d}-{f}".encode() + b"L" * 1024
            for d in range(n_local_dirs)
            for f in range(n_local_per_dir)
        }
        _write_local_tree(src, local_files)
        jid_loc = env.create_job("/src", "/dst", method=1, source_mode=1)
        t_loc1, e_loc1 = env.run_job(jid_loc, timeout=300.0)
        assert t_loc1["status"] == 2
        t_loc2, e_loc2 = env.run_job(jid_loc, timeout=120.0)
        assert t_loc2["status"] == 2 and t_loc2["parsedTaskNum"].get("successNum", 0) == 0

        # Phase B: 1,500-item single-batch FileRetryTask over loopback OpenList (sync copy, 0 delay)
        srv = env.track_server(LoopbackOpenListServer(async_copy=False, copy_delay=0.0, emit_cookies=True).start())
        for i in range(n_retry):
            fname = f"r_{i:04d}.bin"
            srv.put_file(f"/src/{fname}", b"retry-payload-123456")
            srv.fail_files[fname] = "fail"
        eid = env.add_openlist_engine(srv.url)
        jid_ol = env.create_job("/src", "/dst-a", engine_id=eid, method=0)
        t_fail, _ = env.run_job(jid_ol, timeout=300.0)
        assert t_fail["status"] == 3
        assert t_fail["parsedTaskNum"].get("failNum", 0) == n_retry

        # Clear fault and run single bulk FileRetryTask with concurrent UI polling!
        srv.fail_files.clear()
        stop_poll = threading.Event()
        poll_lat = []

        def poller():
            while not stop_poll.is_set():
                t0 = time.perf_counter()
                try:
                    jobService.getJobCurrent(jid_ol)
                    jobService.getJobCurrent(jid_ol, 2, pageNum=1, pageSize=20)
                except Exception:
                    pass
                poll_lat.append((time.perf_counter() - t0) * 1000.0)
                stop_poll.wait(0.05)

        pth = threading.Thread(target=poller, daemon=True)
        pth.start()
        t_r0 = time.perf_counter()
        claimed = jobService.retryFiles(t_fail["id"])
        assert claimed["count"] == n_retry
        client = jobService.getJobClientById(jid_ol)
        while client.jobDoing or client.currentJobTask is not None:
            time.sleep(0.005)
        e_retry = time.perf_counter() - t_r0
        stop_poll.set()
        pth.join(timeout=3)

        t_retry = env.latest_task(jid_ol)
        assert t_retry["status"] == 2, f"FileRetryTask failed: status={t_retry['status']}"
        assert len(srv.tree_snapshot("/dst-a")) == n_retry

        gc.collect()
        cur_mem, peak_mem = tracemalloc.get_traced_memory()
        rss_cur, rss_peak = _process_rss_mb()
        ol_tcp = srv.tcp_connections
        resources = _inspect_resources()

    tracemalloc.stop()
    total_local = n_local_dirs * n_local_per_dir
    return {
        "scenario": "local_and_retry_stress",
        "quick": quick,
        "local_files": total_local,
        "local_r1_s": round(e_loc1, 2),
        "local_r1_fps": round(total_local / max(e_loc1, 0.001), 1),
        "local_r2_noop_s": round(e_loc2, 3),
        "retry_items": n_retry,
        "retry_elapsed_s": round(e_retry, 2),
        "retry_ips": round(n_retry / max(e_retry, 0.001), 1),
        "max_ui_poll_ms": round(max(poll_lat), 2) if poll_lat else 0.0,
        "py_cur_mb": round(cur_mem / (1024 * 1024), 2),
        "py_peak_mb": round(peak_mem / (1024 * 1024), 2),
        "rss_peak_mb": round(rss_peak, 1),
        "openlist_tcp_connections": ol_tcp,
        "elapsed_s": round(time.perf_counter() - t_total, 2),
        "temp_cleanup_ok": True,
        **resources,
    }


def _worker_mixed_multistorage_soak(quick=False):
    """4-round heterogeneous fan-out soak: Local -> WebDAV(Digest) + S3 + Crypt(Local)."""
    from mock_backends import LoopbackS3Server, LoopbackWebDavServer
    from release_matrix import ReleaseEnv, _read_local_tree, _write_local_tree

    n_files = 60 if quick else 300
    n_rounds = 3 if quick else 4
    tracemalloc.start()
    t_total = time.perf_counter()

    rounds = []
    with ReleaseEnv() as env:
        _, src = env.add_local_mount("src", concurrency=6, cache_days=30)
        dav_dir = env.path("dav_soak")
        dav_srv = env.track_server(
            LoopbackWebDavServer(
                dav_dir, auth_mode="digest", fast_etag=True, emit_cookies=True, record_requests=False
            ).start()
        )
        s3_srv = env.track_server(LoopbackS3Server(buckets=("soak",), emit_cookies=True).start())
        env.add_webdav_mount("dav", dav_srv.url, concurrency=4, cache_days=30)
        env.add_s3_mount("s3", s3_srv.endpoint, bucket="soak", concurrency=4, cache_days=30)
        cb_id, _ = env.add_local_mount("c_backing", concurrency=6, cache_days=30)
        env.add_crypt_mount("crypt", cb_id, target_path="/", encrypt_dir_names=True, concurrency=4, cache_days=30)

        active_files = {
            f"g_{i % 10:02d}/item_{i:04d}.bin": hashlib.sha256(f"init-{i}".encode()).digest() * 16  # 512B
            for i in range(n_files)
        }
        _write_local_tree(src, active_files)
        jid = env.create_job("/src", "/dav:/s3:/crypt", method=1, source_mode=0, use_cache_s=0, use_cache_t=1)
        next_idx = n_files

        for r in range(1, n_rounds + 1):
            if r > 1:
                keys = sorted(active_files.keys())
                # Modify 20%, delete 10%, add 10%
                mod_n = max(1, len(keys) // 5)
                del_n = max(1, len(keys) // 10)
                for k in keys[:mod_n]:
                    new_data = hashlib.sha256(f"r{r}-{k}".encode()).digest() * (16 + r)
                    active_files[k] = new_data
                    Path(src, k).write_bytes(new_data)
                for k in keys[mod_n:mod_n + del_n]:
                    del active_files[k]
                    Path(src, k).unlink()
                for _ in range(del_n):
                    k = f"g_{next_idx % 10:02d}/item_{next_idx:04d}.bin"
                    next_idx += 1
                    new_data = hashlib.sha256(f"add-{r}-{k}".encode()).digest() * 16
                    active_files[k] = new_data
                    p = Path(src, k)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(new_data)

            task, elapsed = env.run_job(jid, timeout=300.0)
            assert task["status"] == 2, f"mixed soak R{r} failed: status={task['status']}"
            assert len(dav_srv.tree_snapshot()) == len(active_files), "WebDAV file count mismatch"
            assert len(s3_srv.tree_snapshot("soak")) == len(active_files), "S3 file count mismatch"
            gc.collect()
            cur_m, peak_m = tracemalloc.get_traced_memory()
            rss_m, peak_rss_m = _process_rss_mb()
            rounds.append({
                "round": r,
                "elapsed_s": round(elapsed, 2),
                "status": task["status"],
                "ops": task["parsedTaskNum"].get("successNum", 0),
                "py_cur_mb": round(cur_m / (1024 * 1024), 2),
                "py_peak_mb": round(peak_m / (1024 * 1024), 2),
                "rss_mb": round(rss_m, 1),
            })

        # Spot-check final Crypt decryption byte-for-byte against source!
        _, dec_out = env.add_local_mount("dec_out")
        t_dec, _ = env.run_job(env.create_job("/crypt", "/dec_out", method=1), timeout=300.0)
        assert t_dec["status"] == 2
        dec_tree = _read_local_tree(dec_out)
        assert dec_tree == active_files, "Crypt target diverged after 4-round mixed soak!"
        assert dav_srv.tree_snapshot() == active_files, "WebDAV target diverged!"
        assert s3_srv.tree_snapshot("soak") == active_files, "S3 target diverged!"

        dav_tcp = dav_srv.tcp_connections
        s3_tcp = s3_srv.tcp_connections
        resources = _inspect_resources()

    tracemalloc.stop()
    steady_delta = round(rounds[-1]["py_cur_mb"] - rounds[1]["py_cur_mb"], 2)
    return {
        "scenario": "mixed_multistorage_soak",
        "quick": quick,
        "rounds_count": n_rounds,
        "files_per_target": n_files,
        "elapsed_s": round(time.perf_counter() - t_total, 2),
        "rounds": rounds,
        "py_peak_mb": max(r["py_peak_mb"] for r in rounds),
        "rss_peak_mb": round(peak_rss_m, 1),
        "steady_py_delta_mb": steady_delta,
        "webdav_tcp_connections": dav_tcp,
        "s3_tcp_connections": s3_tcp,
        "temp_cleanup_ok": True,
        **resources,
    }


def _dispatch_worker_stress(name, quick):
    _enable_high_res_timer()
    if name == "webdav_large_soak":
        res = _worker_webdav_large_soak(quick=quick)
    elif name == "local_and_retry_stress":
        res = _worker_local_and_retry_stress(quick=quick)
    elif name == "mixed_multistorage_soak":
        res = _worker_mixed_multistorage_soak(quick=quick)
    else:
        raise ValueError(f"unknown stress worker: {name}")
    print("__RESULT_JSON__" + json.dumps(res, ensure_ascii=False), flush=True)


# ---------------------------------------------------------------------------
# Layer 0: CI Isolated Unit Test Gate
# ---------------------------------------------------------------------------

def run_ci_gate(*, skip_frontend=False):
    print("\n================ LAYER 0: CI ISOLATED UNIT TESTS ================", flush=True)
    checks = [
        ("backend_test", [sys.executable, str(CI_SCRIPT), "test"]),
        ("backend_tests", [sys.executable, str(CI_SCRIPT), "tests"]),
        ("backend_shuffle_42", [sys.executable, str(CI_SCRIPT), "--shuffle-seed", "42"]),
    ]
    if not skip_frontend:
        npm_bin = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if npm_bin and (REPO_ROOT / "web" / "package.json").exists():
            checks.append(("frontend_web_test", [npm_bin, "--prefix", "web", "test"]))

    results = []
    for name, cmd in checks:
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True)
        elapsed = round(time.perf_counter() - t0, 2)
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        m = re.search(r"Ran\s+(\d+)\s+tests?", combined)
        test_count = int(m.group(1)) if m else None
        status = "PASS" if proc.returncode == 0 else "FAIL"
        print(f"  [{status}] {name:20s} rc={proc.returncode} tests={test_count} ({elapsed:.2f}s)", flush=True)
        if status == "FAIL":
            print(combined[-2000:], flush=True)
        results.append({
            "name": name,
            "status": status,
            "returncode": proc.returncode,
            "test_count": test_count,
            "elapsed_s": elapsed,
        })
    return {
        "passed": all(r["status"] == "PASS" for r in results),
        "checks": results,
    }


# ---------------------------------------------------------------------------
# Layer 1: Orthogonal Matrix Gate (isolated subprocess)
# ---------------------------------------------------------------------------

def run_matrix_gate():
    print("\n================ LAYER 1: ORTHOGONAL MATRIX (M1-M5) ================", flush=True)
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        out_path = tmp.name
    try:
        proc = subprocess.run(
            [sys.executable, "-u", str(MATRIX_SCRIPT), "--json-out", out_path],
            cwd=str(REPO_ROOT),
        )
        data = json.loads(Path(out_path).read_text(encoding="utf-8")) if os.path.exists(out_path) and os.path.getsize(out_path) > 0 else {
            "total": 0, "passed": 0, "failed": 1, "elapsed_s": 0.0, "cases": []
        }
        data["returncode"] = proc.returncode
        return data
    finally:
        try:
            os.unlink(out_path)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Layer 2: 9-Scenario Ultra-Comprehensive Stress & Soak Gate
# ---------------------------------------------------------------------------

def _run_base_stress_scenario(scenario, *, quick=False, no_tracemalloc=False):
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        out_path = tmp.name
    try:
        cmd = [
            sys.executable, "-u", str(STRESS_SCRIPT),
            "--scenario", scenario,
            "--target", ".",
            "--json-out", out_path,
        ]
        if quick:
            cmd.append("--quick")
        if no_tracemalloc:
            cmd.append("--no-tracemalloc")
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True)
        elapsed = round(time.perf_counter() - t0, 2)
        if proc.returncode != 0:
            raise RuntimeError(f"{scenario} failed (rc={proc.returncode}):\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}")
        raw = json.loads(Path(out_path).read_text(encoding="utf-8"))
        # run_stress_test.py writes a list: [{"target": ..., "scenario": ..., "result": {...}}]
        if isinstance(raw, list) and raw:
            payload = dict(raw[0].get("result") or {})
        elif isinstance(raw, dict):
            payload = dict(raw.get("result") or raw)
        else:
            payload = {"raw": raw}
        if "error" in payload:
            raise RuntimeError(f"{scenario} reported error: {payload['error']}")
        payload["wall_wrapper_s"] = elapsed
        return payload
    finally:
        try:
            os.unlink(out_path)
        except OSError:
            pass


def _run_new_stress_scenario(scenario, *, quick=False):
    cmd = [sys.executable, "-u", str(Path(__file__).resolve()), "--_worker-stress", scenario]
    if quick:
        cmd.append("--quick")
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True)
    elapsed = round(time.perf_counter() - t0, 2)
    if proc.returncode != 0:
        raise RuntimeError(f"{scenario} failed (rc={proc.returncode}):\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}")
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("__RESULT_JSON__"):
            payload = json.loads(line[len("__RESULT_JSON__"):])
            payload["wall_wrapper_s"] = elapsed
            return payload
    raise RuntimeError(f"{scenario} produced no result JSON:\n{proc.stdout[-1000:]}")


def run_stress_gate(*, quick=False, scenarios=None, run_pure_time=True):
    print("\n================ LAYER 2: ULTRA-COMPREHENSIVE STRESS & SOAK ================", flush=True)
    selected = [s for s in ALL_STRESS_SCENARIOS if not scenarios or s in scenarios]
    stress_results = {}
    pure_time_results = {}
    errors = []

    for idx, sc in enumerate(selected, 1):
        print(f"  [{idx}/{len(selected)}] Running {sc} ({'quick' if quick else 'full'}) ...", flush=True)
        try:
            if sc in BASE_STRESS_ORDER:
                res = _run_base_stress_scenario(sc, quick=quick, no_tracemalloc=False)
            else:
                res = _run_new_stress_scenario(sc, quick=quick)
            stress_results[sc] = res
            print(f"       -> DONE {sc} in {res.get('wall_wrapper_s', res.get('elapsed_s'))}s", flush=True)
        except Exception as exc:
            errors.append({"scenario": sc, "error": str(exc)})
            stress_results[sc] = {"error": str(exc)}
            print(f"       -> FAIL {sc}: {exc}", flush=True)

    if run_pure_time and not quick:
        pure_selected = [s for s in PURE_TIME_SCENARIOS if s in selected and "error" not in stress_results.get(s, {})]
        if pure_selected:
            print("\n  --- Layer 2b: Pure Wall-Clock Pass (--no-tracemalloc) ---", flush=True)
            for idx, sc in enumerate(pure_selected, 1):
                print(f"  [{idx}/{len(pure_selected)}] Pure-time {sc} ...", flush=True)
                try:
                    res = _run_base_stress_scenario(sc, quick=False, no_tracemalloc=True)
                    pure_time_results[sc] = res
                    print(f"       -> DONE {sc} pure-time in {res.get('wall_wrapper_s')}s", flush=True)
                except Exception as exc:
                    errors.append({"scenario": f"{sc}_pure_time", "error": str(exc)})
                    pure_time_results[sc] = {"error": str(exc)}
                    print(f"       -> FAIL {sc} pure-time: {exc}", flush=True)

    return {
        "quick": quick,
        "scenarios": stress_results,
        "pure_time": pure_time_results,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Layer 3: Automated Hard Redline Gate & Report Generation
# ---------------------------------------------------------------------------

def evaluate_redlines(ci_data, matrix_data, stress_data, *, quick=False):
    checks = []

    def add_check(code, desc, passed, detail):
        checks.append({"code": code, "desc": desc, "passed": bool(passed), "detail": detail})

    # R1: CI Gate
    if ci_data is not None:
        ci_ok = ci_data["passed"]
        detail = ", ".join(f"{c['name']}:rc={c['returncode']}" for c in ci_data["checks"])
        add_check("R1_CI", "Layer 0 CI 隔离单测全部通过", ci_ok, detail)

    # R2: Layer 1 Matrix
    if matrix_data is not None:
        m_ok = matrix_data["failed"] == 0 and matrix_data["total"] > 0
        add_check(
            "R2_MATRIX",
            "Layer 1 全维正交矩阵与故障注入 100% 通过",
            m_ok,
            f"{matrix_data['passed']}/{matrix_data['total']} passed ({matrix_data['elapsed_s']}s)",
        )

    # R3-R7: Stress & Soak Redlines
    if stress_data is not None:
        sc_map = stress_data["scenarios"]
        errs = stress_data["errors"]
        add_check("R3_STRESS_RUN", "Layer 2 全部压测与浸泡场景无异常完成", len(errs) == 0, f"{len(sc_map) - len(errs)}/{len(sc_map)} completed")

        # R4: Zero resource leaks across every executed scenario
        leak_issues = []
        for name, d in sc_map.items():
            if not isinstance(d, dict) or "error" in d:
                continue
            for key in ("destination_locks_leaked", "cookies_leaked", "active_limiters", "pool_depth", "remaining_tasks", "uncancelled_orphans"):
                val = d.get(key)
                if val is not None and val != 0:
                    leak_issues.append(f"{name}.{key}={val}")
            if d.get("pooled_conn_open") is True:
                leak_issues.append(f"{name}.pooled_conn_open=True")
            if d.get("temp_cleanup_ok") is False:
                leak_issues.append(f"{name}.temp_cleanup_ok=False")
        add_check("R4_ZERO_LEAKS", "锁 / Cookie / 并发令牌 / SQLite 连接池 / 文件句柄零泄漏", not leak_issues, "0 leaks" if not leak_issues else "; ".join(leak_issues))

        # R5: TCP Connection Reuse & WebDAV Digest OPTIONS reuse
        conn_issues = []
        for name in ("openlist_large", "openlist_soak", "webdav_large_soak"):
            d = sc_map.get(name)
            if isinstance(d, dict) and "tcp_connections" in d and d["tcp_connections"] > 64:
                conn_issues.append(f"{name}.tcp={d['tcp_connections']}>64")
        ms = sc_map.get("mixed_multistorage_soak")
        if isinstance(ms, dict):
            for key in ("webdav_tcp_connections", "s3_tcp_connections"):
                if key in ms and ms[key] > 64:
                    conn_issues.append(f"mixed.{key}={ms[key]}>64")
        wd = sc_map.get("webdav_large_soak")
        if isinstance(wd, dict) and "steady_extra_options" in wd and wd["steady_extra_options"] != 0:
            conn_issues.append(f"webdav.steady_extra_options={wd['steady_extra_options']}")
        add_check("R5_CONN_REUSE", "TCP 连接池复用 (<=64) 与 WebDAV Digest 零冗余 OPTIONS", not conn_issues, "all within redline" if not conn_issues else "; ".join(conn_issues))

        # R6: Steady-state soak memory growth <= 0.50 MB
        mem_issues = []
        for name in ("openlist_soak", "aliyun_soak", "webdav_large_soak", "mixed_multistorage_soak"):
            d = sc_map.get(name)
            if not isinstance(d, dict) or "error" in d:
                continue
            delta = d.get("steady_py_delta_mb")
            seq = d.get("rounds") or d.get("runs")
            if delta is None and isinstance(seq, list) and len(seq) >= 2:
                r_base = seq[1] if len(seq) >= 3 else seq[0]
                r_last = seq[-1]
                for k_mem in ("py_cur_mb", "after_gc_mb", "traced_cur_mb"):
                    if k_mem in r_last and k_mem in r_base and r_last[k_mem] is not None and r_base[k_mem] is not None:
                        delta = round(r_last[k_mem] - r_base[k_mem], 2)
                        break
            if delta is not None and delta > 0.50:
                mem_issues.append(f"{name}.steady_delta={delta:+.2f}MB>0.50MB")
        add_check("R6_SOAK_MEM", "全部多轮浸泡稳态 GC 内存增长 <= 0.50 MB", not mem_issues, "all <= 0.50 MB" if not mem_issues else "; ".join(mem_issues))

        # R7: Aliyun API precision redlines
        api_issues = []
        am = sc_map.get("aliyun_multidir")
        if isinstance(am, dict) and "api_counts" in am:
            list_cnt = am["api_counts"].get("list", 0)
            limit = 160 if quick else 1280
            if list_cnt > limit:
                api_issues.append(f"aliyun_multidir.list={list_cnt}>{limit}")
        amt = sc_map.get("aliyun_multitarget")
        if isinstance(amt, dict) and "api_counts" in amt:
            gdu = amt["api_counts"].get("getDownloadUrl", 0)
            m_files = re.search(r"\((\d+)\s+files", str(amt.get("scenario") or ""))
            expected_files = int(m_files.group(1)) if m_files else (50 if quick else 4500)
            if gdu != expected_files:
                api_issues.append(f"aliyun_multitarget.getDownloadUrl={gdu}!={expected_files}")
        aso = sc_map.get("aliyun_soak")
        if isinstance(aso, dict) and "api_counts" in aso:
            scnt = aso["api_counts"].get("search", 0)
            if scnt != 0:
                api_issues.append(f"aliyun_soak.search={scnt}!=0")
        add_check("R7_API_PRECISION", "阿里云 API 调用精确度红线 (list / getDownloadUrl / search)", not api_issues, "all exact" if not api_issues else "; ".join(api_issues))

    gate_pass = all(c["passed"] for c in checks)
    return {"gate_passed": gate_pass, "checks": checks}


def render_markdown_report(report):
    lines = []
    verdict = "PASS（允许发布）" if report["redlines"]["gate_passed"] else "FAIL（阻断发布）"
    lines.append("# TaoSync 正式版发布前超全量测试与压测报告")
    lines.append("")
    lines.append(f"- **执行时间**：{report['timestamp']}")
    lines.append(f"- **执行模式**：`{report['mode']}`（quick={report['quick']}）")
    lines.append(f"- **总耗时**：{report['total_elapsed_s']}s")
    lines.append(f"- **发布门禁结论**：**{verdict}**")
    lines.append("")

    lines.append("## 1. 发布门禁红线裁决")
    lines.append("")
    lines.append("| 红线编号 | 检查项 | 结果 | 详情 |")
    lines.append("|---|---|---|---|")
    for c in report["redlines"]["checks"]:
        badge = "PASS" if c["passed"] else "FAIL"
        lines.append(f"| `{c['code']}` | {c['desc']} | **{badge}** | {c['detail']} |")
    lines.append("")

    if report.get("ci") is not None:
        lines.append("## 2. Layer 0：CI 隔离单测门禁")
        lines.append("")
        lines.append("| 套件 | 结果 | 用例数 | 耗时 |")
        lines.append("|---|---|---:|---:|")
        for c in report["ci"]["checks"]:
            lines.append(f"| `{c['name']}` | {c['status']} | {c['test_count'] if c['test_count'] is not None else '-'} | {c['elapsed_s']}s |")
        lines.append("")

    if report.get("matrix") is not None:
        m = report["matrix"]
        lines.append(f"## 3. Layer 1：全维正交矩阵与故障注入（{m['passed']}/{m['total']} 通过，{m['elapsed_s']}s）")
        lines.append("")
        by_mod = {}
        for c in m["cases"]:
            st = by_mod.setdefault(c["module"], {"pass": 0, "fail": 0, "time": 0.0})
            st["pass" if c["status"] == "PASS" else "fail"] += 1
            st["time"] += c["elapsed_s"]
        lines.append("| 模块 | 通过 | 失败 | 耗时 |")
        lines.append("|---|---:|---:|---:|")
        for mod in ("M1", "M2", "M3", "M4", "M5"):
            if mod in by_mod:
                st = by_mod[mod]
                lines.append(f"| `{mod}` | {st['pass']} | {st['fail']} | {st['time']:.2f}s |")
        lines.append("")

    if report.get("stress") is not None:
        lines.append("## 4. Layer 2：超全量压力测试与耐久浸泡")
        lines.append("")
        lines.append("| 场景 | 耗时 (s) | 峰值 Python 内存 (MB) | 峰值 RSS (MB) | 关键指标 |")
        lines.append("|---|---:|---:|---:|---|")
        for name, d in report["stress"]["scenarios"].items():
            if not isinstance(d, dict) or "error" in d:
                lines.append(f"| `{name}` | - | - | - | FAIL: {d.get('error', '')[:80]} |")
                continue
            elapsed = d.get("elapsed_s", d.get("wall_s", d.get("wall_wrapper_s", "-")))
            py_pk = d.get("py_peak_mb")
            if py_pk is None:
                py_pk = d.get("peak_tracemalloc_mb", d.get("traced_peak_mb", "-"))
            if py_pk is None:
                py_pk = "-"
            rss_pk = d.get("rss_peak_mb", d.get("peak_rss_mb"))
            if rss_pk is None and isinstance(d.get("runs"), list) and d["runs"]:
                rss_pk = max(r.get("rss_mb", 0.0) for r in d["runs"])
            if rss_pk is None:
                rss_pk = "-"
            notes = []
            if "tcp_connections" in d:
                notes.append(f"tcp={d['tcp_connections']}")
            if "webdav_tcp_connections" in d:
                notes.append(f"dav_tcp={d['webdav_tcp_connections']}, s3_tcp={d.get('s3_tcp_connections')}")
            if "steady_extra_options" in d:
                notes.append(f"extra_OPTIONS={d['steady_extra_options']}")
            if "steady_py_delta_mb" in d:
                notes.append(f"soak_Δ={d['steady_py_delta_mb']:+.2f}MB")
            elif isinstance(d.get("runs"), list) and len(d["runs"]) >= 2:
                r_b = d["runs"][1] if len(d["runs"]) >= 3 else d["runs"][0]
                r_l = d["runs"][-1]
                if r_b.get("after_gc_mb") is not None and r_l.get("after_gc_mb") is not None:
                    notes.append(f"soak_Δ={r_l['after_gc_mb'] - r_b['after_gc_mb']:+.2f}MB")
            if "retry_ips" in d:
                notes.append(f"local={d['local_r1_fps']}f/s, retry={d['retry_ips']}i/s, poll_max={d['max_ui_poll_ms']}ms")
            if "api_counts" in d:
                ac = d["api_counts"]
                for k in ("list", "getDownloadUrl", "rapid_upload", "search"):
                    if k in ac:
                        notes.append(f"{k}={ac[k]}")
            lines.append(f"| `{name}` | {elapsed} | {py_pk} | {rss_pk} | {', '.join(notes) or 'OK'} |")
        lines.append("")

        pure = report["stress"].get("pure_time") or {}
        if pure:
            lines.append("### Layer 2b：无 `tracemalloc` 纯耗时吞吐复测")
            lines.append("")
            lines.append("| 场景 | 纯耗时 (s) | 峰值 RSS (MB) |")
            lines.append("|---|---:|---:|")
            for name, d in pure.items():
                if isinstance(d, dict) and "error" not in d:
                    el = d.get("elapsed_s", d.get("wall_s", d.get("wall_wrapper_s", "-")))
                    rss_pk = d.get("rss_peak_mb", d.get("peak_rss_mb", "-"))
                    lines.append(f"| `{name}` | {el} | {rss_pk} |")
            lines.append("")

    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description="TaoSync Pre-Release Ultra-Comprehensive Test & Stress Gate")
    parser.add_argument("--mode", choices=("full", "ci", "matrix", "stress"), default="full")
    parser.add_argument("--quick", action="store_true", help="Run lightweight quick profile for pipeline smoke test")
    parser.add_argument("--skip-ci", action="store_true")
    parser.add_argument("--skip-frontend", action="store_true")
    parser.add_argument("--skip-pure-time", action="store_true")
    parser.add_argument("--scenario", action="append", choices=ALL_STRESS_SCENARIOS)
    parser.add_argument("--report-md", help="Write concise Markdown release gate report")
    parser.add_argument("--json-out", help="Write machine-readable JSON report")
    parser.add_argument("--_worker-stress", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args._worker_stress:
        _dispatch_worker_stress(args._worker_stress, quick=args.quick)
        return

    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"
    _enable_high_res_timer()

    t_start = time.perf_counter()
    ci_data = None
    matrix_data = None
    stress_data = None

    if args.mode in ("full", "ci") and not args.skip_ci:
        ci_data = run_ci_gate(skip_frontend=args.skip_frontend)
    if args.mode in ("full", "matrix"):
        matrix_data = run_matrix_gate()
    if args.mode in ("full", "stress"):
        stress_data = run_stress_gate(
            quick=args.quick,
            scenarios=args.scenario,
            run_pure_time=not args.skip_pure_time,
        )

    redlines = evaluate_redlines(ci_data, matrix_data, stress_data, quick=args.quick)
    report = {
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": args.mode,
        "quick": args.quick,
        "total_elapsed_s": round(time.perf_counter() - t_start, 2),
        "ci": ci_data,
        "matrix": matrix_data,
        "stress": stress_data,
        "redlines": redlines,
    }

    md = render_markdown_report(report)
    if args.report_md:
        Path(args.report_md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report_md).write_text(md, encoding="utf-8")
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 72, flush=True)
    for c in redlines["checks"]:
        print(f"  [{'PASS' if c['passed'] else 'FAIL'}] {c['code']:18s} | {c['detail']}", flush=True)
    print("=" * 72, flush=True)
    print(
        f"RELEASE GATE: {'PASS' if redlines['gate_passed'] else 'FAIL'} "
        f"(total {report['total_elapsed_s']:.2f}s)",
        flush=True,
    )
    sys.exit(0 if redlines["gate_passed"] else 1)


if __name__ == "__main__":
    main()
