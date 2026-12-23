"""Fast end-to-end HTTP/SQLite simulation smoke tests for OpenList and Aliyun Drive.

Runs lightweight, deterministic loopback simulations (~1-2s total) during regular
backend test runs to verify sync correctness, connection reuse, lock/cookie
cleanup, ScanState cache retention, single-flight download URL deduplication,
and source-mode incremental persistence without requiring the full stress suite
in doc/压测/.
"""

import hashlib
import http.server
import json
import os
import posixpath
import socketserver
import sqlite3
import tempfile
import threading
import time
import unittest
from collections import defaultdict
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from common import LNG, config as app_config, locales, sqlBase, sqlInit
from mapper import alistMapper, storageMapper, userMapper
from service.engine import engineService
from service.storage.drivers import aliyun
from service.syncJob import jobClient, jobLinks, jobService, taskService


class _SmokeHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, handler_cls, state):
        self.state = state
        self.tcp_connections = 0
        self._conn_lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), handler_cls)

    def get_request(self):
        sock, addr = super().get_request()
        with self._conn_lock:
            self.tcp_connections += 1
        return sock, addr


# ---------------------------------------------------------------------------
# Lightweight in-process OpenList HTTP/1.1 mock
# ---------------------------------------------------------------------------

class _OpenListMockState:
    def __init__(
        self,
        num_dirs=2,
        files_per_dir=10,
        fail_every=15,
        *,
        fail_info_files=None,
        fail_delete_once_files=None,
    ):
        self.lock = threading.Lock()
        self.dirs = {"/src": [], "/dst": []}
        for d in range(num_dirs):
            dname = f"dir_{d:02d}"
            self.dirs["/src"].append({
                "name": dname, "is_dir": True, "size": 0,
                "modified": "2026-01-01T00:00:00Z", "hash_info": None,
            })
            self.dirs[f"/src/{dname}"] = [
                {
                    "name": f"f_{f:02d}.bin", "is_dir": False, "size": 100 + f,
                    "modified": "2026-01-01T00:00:00Z",
                    "hash_info": {"sha1": f"{d:04x}{f:036x}"},
                }
                for f in range(files_per_dir)
            ]
        self.fail_every = fail_every
        self.fail_info_files = dict(fail_info_files or {})
        self.fail_delete_once_files = set(fail_delete_once_files or ())
        self.copy_count = 0
        self.task_seq = 0
        self.tasks = {}
        self.task_events = []
        self.uncancelled_orphans = 0
        self.api_counts = defaultdict(int)

    @staticmethod
    def _norm(path):
        p = str(path or "/").replace("\\", "/")
        if not p.startswith("/"):
            p = "/" + p
        p = posixpath.normpath(p)
        return "/" if p in ("", ".") else p

    def list_dir(self, path, page, per_page):
        p = self._norm(path)
        with self.lock:
            self.api_counts["list"] += 1
            entries = self.dirs.get(p)
            if entries is None:
                return None
            start = (page - 1) * per_page
            return {"content": list(entries[start:start + per_page]), "total": len(entries)}

    def mkdir(self, path):
        p = self._norm(path)
        parent, name = posixpath.split(p)
        parent = parent or "/"
        with self.lock:
            self.api_counts["mkdir"] += 1
            self.dirs.setdefault(p, [])
            parent_entries = self.dirs.setdefault(parent, [])
            if not any(e["name"] == name for e in parent_entries):
                parent_entries.append({
                    "name": name, "is_dir": True, "size": 0,
                    "modified": "2026-01-01T00:00:00Z", "hash_info": None,
                })

    def remove(self, dir_path, names):
        p = self._norm(dir_path)
        with self.lock:
            self.api_counts["remove"] += 1
            if p in self.dirs:
                drop = set(names)
                self.dirs[p] = [e for e in self.dirs[p] if e["name"] not in drop]

    def start_copy(self, src_dir, dst_dir, names):
        src_p = self._norm(src_dir)
        dst_p = self._norm(dst_dir)
        tasks_out = []
        with self.lock:
            self.api_counts["copy"] += 1
            src_map = {e["name"]: e for e in self.dirs.get(src_p, [])}
            dst_list = self.dirs.setdefault(dst_p, [])
            dst_idx = {e["name"]: idx for idx, e in enumerate(dst_list)}
            for name in names:
                self.copy_count += 1
                info_fault = self.fail_info_files.get(name)
                failed = self.fail_every > 0 and (self.copy_count % self.fail_every == 0)
                if not failed and not info_fault:
                    item = dict(src_map.get(name, {"name": name, "is_dir": False, "size": 100}))
                    if name in dst_idx:
                        dst_list[dst_idx[name]] = item
                    else:
                        dst_idx[name] = len(dst_list)
                        dst_list.append(item)
                self.task_seq += 1
                tid = f"t-{self.task_seq}"
                self.tasks[tid] = {
                    "id": tid,
                    "name": name,
                    "failed": failed,
                    "info_fault": info_fault,
                    "cancelled": False,
                    "delete_fail_once": name in self.fail_delete_once_files,
                }
                tasks_out.append({"id": tid})
        return {"tasks": tasks_out}

    def task_info(self, tid):
        with self.lock:
            self.api_counts["task_info"] += 1
            t = self.tasks.get(tid)
            if t is None:
                return "404", None
            self.task_events.append(("info", tid, t["name"]))
            info_fault = t.get("info_fault")
            if info_fault == "500":
                return "500", None
            if info_fault == "404":
                self.tasks.pop(tid, None)
                return "404", None
            if t.get("cancelled"):
                return "ok", {"id": tid, "state": 4, "progress": 0.0, "error": "cancelled"}
            failed = t["failed"]
        return "ok", {
            "id": tid,
            "state": 7 if failed else 2,
            "progress": 100.0,
            "error": "simulated error" if failed else "",
        }

    def task_cancel(self, tid):
        with self.lock:
            self.api_counts["task_cancel"] += 1
            t = self.tasks.get(tid)
            name = t["name"] if t is not None else ""
            self.task_events.append(("cancel", tid, name))
            if t is None:
                return False
            t["cancelled"] = True
            return True

    def task_delete(self, tid):
        with self.lock:
            self.api_counts["task_delete"] += 1
            t = self.tasks.get(tid)
            name = t["name"] if t is not None else ""
            self.task_events.append(("delete", tid, name))
            if t is not None and t.get("delete_fail_once"):
                t["delete_fail_once"] = False
                return "500"
            if t is not None and t.get("info_fault") == "500" and not t.get("cancelled"):
                self.uncancelled_orphans += 1
            self.tasks.pop(tid, None)
            return "ok"


class _OpenListMockHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def _send(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", f"ol_sid={time.monotonic_ns()}; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8")) if raw else {}

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/me":
            self._send({"code": 200, "message": "ok", "data": {"username": "admin"}})
        elif path == "/api/admin/storage/list":
            self._send({"code": 200, "message": "ok", "data": {"content": [
                {"mount_path": "/src", "driver": "webdav"},
                {"mount_path": "/dst", "driver": "webdav"},
            ]}})
        else:
            self._send({"code": 404, "message": "not found", "data": None})

    def do_POST(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        data = self._read()
        st = self.server.state
        if parsed.path == "/api/fs/list":
            res = st.list_dir(data.get("path", "/"), int(data.get("page", 1)), int(data.get("per_page", 200)))
            if res is None:
                self._send({"code": 500, "message": "object not found", "data": None})
            else:
                self._send({"code": 200, "message": "ok", "data": res})
        elif parsed.path == "/api/fs/mkdir":
            st.mkdir(data.get("path", "/"))
            self._send({"code": 200, "message": "ok", "data": None})
        elif parsed.path == "/api/fs/remove":
            st.remove(data.get("dir", "/"), data.get("names", []))
            self._send({"code": 200, "message": "ok", "data": None})
        elif parsed.path == "/api/fs/copy":
            res = st.start_copy(data["src_dir"], data["dst_dir"], data["names"])
            self._send({"code": 200, "message": "ok", "data": res})
        elif parsed.path == "/api/admin/task/copy/info":
            tid = (query.get("tid") or [""])[0]
            status_kind, info = st.task_info(tid)
            if status_kind == "404":
                self._send({"code": 404, "message": "404 task not found", "data": None})
            elif status_kind == "500":
                self._send({"code": 500, "message": "simulated taskInfo 500", "data": None})
            else:
                self._send({"code": 200, "message": "ok", "data": info})
        elif parsed.path == "/api/admin/task/copy/cancel":
            tid = (query.get("tid") or [""])[0]
            if st.task_cancel(tid):
                self._send({"code": 200, "message": "ok", "data": None})
            else:
                self._send({"code": 404, "message": "404 task not found", "data": None})
        elif parsed.path == "/api/admin/task/copy/delete":
            tid = (query.get("tid") or [""])[0]
            if st.task_delete(tid) == "500":
                self._send({"code": 500, "message": "simulated transient delete 500", "data": None})
            else:
                self._send({"code": 200, "message": "ok", "data": None})
        else:
            self._send({"code": 404, "message": "not found", "data": None})


# ---------------------------------------------------------------------------
# Lightweight in-process Aliyun Drive OpenAPI HTTP/1.1 mock
# ---------------------------------------------------------------------------

class _AliyunMockState:
    def __init__(self, drive_ids, *, bulky_json=True):
        self.lock = threading.Lock()
        self.bulky_json = bulky_json
        self.drives = {}
        self.items_by_id = {}
        self.children = {}
        self.uploads = {}
        self.seq = 0
        self.api_counts = defaultdict(int)
        self.base_url = ""
        for did in drive_ids:
            self.drives[did] = "root"
            self.children[(did, "root")] = []
            self.items_by_id[(did, "root")] = {
                "drive_id": did, "file_id": "root", "parent_file_id": "root",
                "name": "root", "type": "folder", "updated_at": "2026-01-01T00:00:00Z",
            }

    def add_folder(self, drive_id, parent_id, name):
        self.seq += 1
        fid = f"dir-{self.seq}"
        item = {
            "drive_id": drive_id, "file_id": fid, "parent_file_id": parent_id,
            "name": name, "type": "folder", "size": 0,
            "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
        }
        self.items_by_id[(drive_id, fid)] = item
        self.children[(drive_id, fid)] = []
        self.children[(drive_id, parent_id)].append(item)
        return fid

    def add_file(self, drive_id, parent_id, name, content=b"hello"):
        self.seq += 1
        fid = f"file-{self.seq}"
        item = {
            "drive_id": drive_id, "file_id": fid, "parent_file_id": parent_id,
            "name": name, "type": "file", "size": len(content),
            "content_hash": hashlib.sha1(content).hexdigest().upper(),
            "content_hash_name": "sha1", "crc64_hash": str(self.seq),
            "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
        }
        self.items_by_id[(drive_id, fid)] = item
        self.children[(drive_id, parent_id)].append(item)
        return fid

    def payload(self, item):
        out = dict(item)
        if self.bulky_json:
            fid = item["file_id"]
            out["thumbnail"] = f"https://cdn.alipan.test/thumb/{fid}/" + ("t" * 200)
            out["url"] = f"https://oss.alipan.test/signed/{fid}/" + ("u" * 200)
            out["image_media_metadata"] = {"width": 4032, "height": 3024, "exif": "e" * 200}
            out["ex_fields_info"] = {"extra": "x" * 100}
        return out

    def list_all_files(self, drive_id):
        result = set()

        def walk(parent_id, prefix):
            for it in self.children.get((drive_id, parent_id), []):
                rel = f"{prefix}/{it['name']}" if prefix else it["name"]
                if it["type"] == "folder":
                    walk(it["file_id"], rel)
                else:
                    result.add(rel)

        walk("root", "")
        return result


class _AliyunMockHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def _send(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", f"acw_tc={time.monotonic_ns()}; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8")) if raw else {}

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/download/"):
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 3:
                did, fid = parts[1], parts[2]
                st = self.server.state
                with st.lock:
                    st.api_counts["download_range"] += 1
                    item = st.items_by_id.get((did, fid))
                if item is None:
                    self._send({"code": "NotFound"}, status=404)
                    return
                total = int(item.get("size") or 16)
                payload = b"0123456789abcdef"[:total].ljust(total, b"x")
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    s, e = rng[6:].split("-", 1)
                    start = int(s) if s else 0
                    end = min(int(e) if e else total - 1, total - 1)
                    chunk = payload[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Set-Cookie", f"oss_dl={time.monotonic_ns()}; Path=/")
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
        self._send({"code": "NotFound"}, status=404)

    def do_PUT(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        st = self.server.state
        with st.lock:
            st.api_counts["put_part"] += 1
            parts = parsed.path.strip("/").split("/")
            if len(parts) >= 3 and parts[0] == "upload":
                up = st.uploads.get(parts[1])
                if up is not None:
                    up["bytes"] += len(body)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.send_header("Set-Cookie", f"oss_put={time.monotonic_ns()}; Path=/")
        self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        data = self._read()
        st = self.server.state
        did = data.get("drive_id") or next(iter(st.drives))

        if parsed.path == "/adrive/v1.0/user/getDriveInfo":
            with st.lock:
                st.api_counts["getDriveInfo"] += 1
            self._send({"default_drive_id": did, "resource_drive_id": did})
            return

        if parsed.path == "/adrive/v1.0/openFile/list":
            parent_id = data["parent_file_id"]
            limit = int(data.get("limit") or 200)
            offset = int(data.get("marker") or 0)
            with st.lock:
                st.api_counts["list"] += 1
                kids = st.children.get((did, parent_id))
                if kids is None:
                    self._send({"code": "NotFound.ParentFile", "message": "not found"}, status=404)
                    return
                page = kids[offset:offset + limit]
                next_marker = str(offset + limit) if offset + limit < len(kids) else ""
                items = [st.payload(it) for it in page]
            self._send({"items": items, "next_marker": next_marker})
            return

        if parsed.path == "/adrive/v1.0/openFile/search":
            query = data.get("query", "")
            parts = query.split("'")
            parent_id = parts[1] if len(parts) > 3 else "root"
            name = parts[3] if len(parts) > 3 else ""
            with st.lock:
                st.api_counts["search"] += 1
                kids = st.children.get((did, parent_id), [])
                items = [st.payload(it) for it in kids if it["name"] == name]
            self._send({"items": items, "next_marker": ""})
            return

        if parsed.path == "/adrive/v1.0/openFile/getDownloadUrl":
            fid = data["file_id"]
            with st.lock:
                st.api_counts["getDownloadUrl"] += 1
                item = st.items_by_id.get((did, fid))
                if item is None:
                    self._send({"code": "NotFound.File", "message": "missing"}, status=404)
                    return
                url = f"{st.base_url}/download/{did}/{fid}"
            # Small sleep makes concurrent multi-target single-flight dedup observable deterministically.
            time.sleep(0.005)
            self._send({"url": url, "expiration": "2099-01-01T00:00:00Z", "size": item.get("size", 16)})
            return

        if parsed.path == "/adrive/v1.0/openFile/create":
            parent_id = data["parent_file_id"]
            name = data["name"]
            ftype = data.get("type", "file")
            check_mode = data.get("check_name_mode", "ignore")
            size = int(data.get("size") or 0)
            with st.lock:
                st.api_counts["create"] += 1
                kids = st.children.get((did, parent_id))
                if kids is None:
                    self._send({"code": "NotFound.ParentFile", "message": "missing"}, status=404)
                    return
                existing = [it for it in kids if it["name"] == name]
                if ftype == "folder":
                    if existing:
                        self._send({"file_id": existing[0]["file_id"], "exist": True})
                        return
                    fid = st.add_folder(did, parent_id, name)
                    self._send({"file_id": fid, "exist": False})
                    return
                if check_mode == "refuse" and existing:
                    self._send({"file_id": existing[0]["file_id"], "exist": True})
                    return
                if data.get("content_hash") and data.get("proof_code"):
                    st.api_counts["rapid_upload"] += 1
                    st.seq += 1
                    fid = f"file-{st.seq}"
                    item = {
                        "drive_id": did, "file_id": fid, "parent_file_id": parent_id,
                        "name": name, "type": "file", "size": size,
                        "content_hash": str(data["content_hash"]).upper(),
                        "content_hash_name": "sha1", "crc64_hash": fid,
                        "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
                    }
                    st.items_by_id[(did, fid)] = item
                    kids.append(item)
                    self._send({"file_id": fid, "rapid_upload": True, "exist": False})
                    return
                st.seq += 1
                fid = f"file-{st.seq}"
                upload_id = f"up-{st.seq}"
                part_list = data.get("part_info_list") or [{"part_number": 1}]
                st.uploads[fid] = {
                    "drive_id": did, "parent_id": parent_id, "name": name,
                    "size": size, "upload_id": upload_id, "bytes": 0,
                }
                resp_parts = [
                    {"part_number": p["part_number"], "upload_url": f"{st.base_url}/upload/{fid}/{p['part_number']}"}
                    for p in part_list
                ]
            self._send({
                "file_id": fid, "upload_id": upload_id, "rapid_upload": False,
                "exist": False, "part_info_list": resp_parts,
            })
            return

        if parsed.path == "/adrive/v1.0/openFile/complete":
            fid = data["file_id"]
            with st.lock:
                st.api_counts["complete"] += 1
                up = st.uploads.pop(fid, None)
                if up is None:
                    self._send({"code": "NotFound.File", "message": "no upload"}, status=404)
                    return
                item = {
                    "drive_id": up["drive_id"], "file_id": fid, "parent_file_id": up["parent_id"],
                    "name": up["name"], "type": "file", "size": up["size"],
                    "content_hash": hashlib.sha1(f"{up['name']}:{up['size']}".encode()).hexdigest().upper(),
                    "content_hash_name": "sha1", "crc64_hash": fid,
                    "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
                }
                st.items_by_id[(up["drive_id"], fid)] = item
                st.children[(up["drive_id"], up["parent_id"])].append(item)
            self._send({"file_id": fid, "name": up["name"], "size": up["size"]})
            return

        if parsed.path in ("/adrive/v1.0/openFile/recyclebin/trash", "/adrive/v1.0/openFile/delete"):
            fid = data["file_id"]
            with st.lock:
                st.api_counts["delete"] += 1
                item = st.items_by_id.pop((did, fid), None)
                if item is not None:
                    parent = st.children.get((did, item["parent_file_id"]))
                    if parent is not None:
                        st.children[(did, item["parent_file_id"])] = [x for x in parent if x["file_id"] != fid]
            self._send({"file_id": fid})
            return

        self._send({"code": "NotFound", "message": parsed.path}, status=404)


# ---------------------------------------------------------------------------
# Fast end-to-end simulation smoke test cases
# ---------------------------------------------------------------------------

class SyncSimulationSmokeTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}))
        self.enterContext(mock.patch.multiple(locales, allLang={}, sysLang=None))
        self.enterContext(mock.patch.object(LNG, "_local", threading.local()))
        self.enterContext(mock.patch.multiple(engineService, clientList={}, copyLimiters={}, engineLocks={}))
        self.enterContext(mock.patch.object(jobService, "jobClientList", {}))
        self.enterContext(mock.patch("service.syncJob.taskService.syncStats.report"))
        self.enterContext(mock.patch.object(aliyun.AliyunDriveDriver, "_wait_rate", lambda self, kind: None))
        locales.initLang()

        self.originalCwd = os.getcwd()
        self.originalConfig = app_config.sysConfig
        self.originalLanguage = LNG.sysLanguage
        self.originalUsers = userMapper.users

        self.temp = tempfile.TemporaryDirectory(prefix="taosync_smoke_")
        self.base = Path(self.temp.name)
        (self.base / "data").mkdir()
        os.chdir(self.base)
        self.dbPath = str(self.base / "data" / "taoSync.db")
        cfg = {
            "db": {"dbname": self.dbPath},
            "server": {
                "password": "pw", "passwdStr": "smoke-secret", "expires": 2,
                "timeout": 0, "source_full_scan_days": 15, "anonymous_stats": False,
            },
        }
        app_config.sysConfig = cfg
        self.enterContext(mock.patch.object(app_config, "getConfig", return_value=cfg))
        self.enterContext(mock.patch.object(sqlBase, "getConfig", return_value=cfg))
        self.enterContext(mock.patch.object(sqlInit, "getConfig", return_value=cfg))
        LNG.sysLanguage = None
        userMapper.users = {}
        sqlInit.init_sql()

        conn = sqlite3.connect(self.dbPath)
        try:
            self.taosyncEngineId = conn.execute(
                "select id from alist_list where systemKey='taosync'"
            ).fetchone()[0]
        finally:
            conn.close()

    def tearDown(self):
        jobLinks.cancelSchedule()
        for client in list(jobService.jobClientList.values()):
            client.stopJob(remove=True)
            deadline = time.time() + 15
            while client.runLock.locked() and time.time() < deadline:
                time.sleep(0.02)
        for engine_id in list(engineService.clientList):
            engineService.invalidateClient(engine_id)
        jobService.jobClientList.clear()
        engineService.clientList.clear()
        engineService.copyLimiters.clear()
        app_config.sysConfig = self.originalConfig
        LNG.sysLanguage = self.originalLanguage
        userMapper.users = self.originalUsers
        os.chdir(self.originalCwd)
        self.temp.cleanup()

    def _start_server(self, handler_cls, state):
        server = _SmokeHTTPServer(handler_cls, state)
        port = server.server_address[1]
        url = f"http://127.0.0.1:{port}"
        if hasattr(state, "base_url"):
            state.base_url = url
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(2)

        self.addCleanup(stop)
        return server, url

    def _add_job(self, engine_id, src, dst, *, method=0, source_mode=0):
        job = {
            "enable": 1, "remark": "smoke", "srcPath": src, "dstPath": dst,
            "alistId": engine_id, "useCacheT": 0, "scanIntervalT": 0,
            "useCacheS": 0, "scanIntervalS": 0, "method": method,
            "sourceMode": source_mode, "interval": None, "isCron": 2,
            "year": None, "month": None, "day": None, "week": None,
            "day_of_week": None, "hour": None, "minute": None, "second": None,
            "start_date": None, "end_date": None, "exclude": None,
            "minFileSize": None, "maxFileSize": None,
        }
        before = set(jobService.jobClientList)
        jobService.addJobClient(job)
        return (set(jobService.jobClientList) - before).pop()

    def _run_job(self, job_id):
        jobService.doJobManual(job_id)
        client = jobService.getJobClientById(job_id)
        deadline = time.time() + 30
        while (client.runLock.locked() or client.currentJobTask is not None) and time.time() < deadline:
            time.sleep(0.01)
        self.assertFalse(client.runLock.locked(), "smoke sync job did not finish in time")
        conn = sqlite3.connect(self.dbPath)
        try:
            task_id, status = conn.execute(
                "select id, status from job_task where jobId=? order by id desc limit 1", (job_id,)
            ).fetchone()
            counts = taskService.getCuTaskNum(task_id)
        finally:
            conn.close()
        return task_id, status, counts

    def _add_aliyun_mount(self, name, drive_id, server_url, *, concurrency=6, rapid_upload=False, cache_days=0):
        storageMapper.addMount({
            "engineId": self.taosyncEngineId, "name": name, "driverType": "aliyun",
            "config": {
                "auth_mode": "direct", "client_id": f"cid-{drive_id}", "client_secret": "csec",
                "refresh_token": f"rt-{drive_id}", "access_token": "tok-valid",
                "expires_at": time.time() + 7200, "drive_type": "resource",
                "drive_id": drive_id, "root_folder_id": "root",
                "api_url": server_url, "rapid_upload": rapid_upload, "remove_way": "delete",
            },
            "enabled": 1, "copyConcurrency": concurrency, "cacheDays": cache_days,
        })

    def test_openlist_async_copy_failure_and_source_mode_incremental(self):
        state = _OpenListMockState(num_dirs=2, files_per_dir=10, fail_every=15)
        server, url = self._start_server(_OpenListMockHandler, state)
        self.enterContext(mock.patch.object(jobClient.CopyItem, "waitForChange", lambda self, interval: time.sleep(0.001)))

        engine_id = alistMapper.addAlist({"remark": "smoke-ol", "url": url, "userName": "admin", "token": "tok"})
        engineService.updateCopyConcurrency(engine_id, 6)
        job_id = self._add_job(engine_id, "/src/", "/dst/", method=0, source_mode=1)

        # Run 1: 19 succeed + 1 fails; verify connection pooling and cookie suppression.
        _, status1, counts1 = self._run_job(job_id)
        self.assertEqual(status1, 3)
        self.assertEqual(counts1["failNum"], 1)
        self.assertGreaterEqual(counts1["successNum"], 19)
        self.assertLess(server.tcp_connections, 12)
        ol_client = engineService.getClientById(engine_id)
        self.assertEqual(len(ol_client.session.cookies), 0)

        # Run 2: clear failure injection, modify 1 file, invalidate client; only changed + failed items copy.
        copies_before = state.api_counts["copy"]
        state.fail_every = 0
        state.dirs["/src/dir_00"][0]["size"] += 5
        engineService.invalidateClient(engine_id)
        _, status2, counts2 = self._run_job(job_id)
        self.assertEqual(status2, 2)
        self.assertEqual(counts2["failNum"], 0)
        self.assertEqual(state.api_counts["copy"] - copies_before, 2)
        self.assertEqual(len(state.dirs["/dst/dir_00"]), 10)
        self.assertEqual(len(state.dirs["/dst/dir_01"]), 10)
        self.assertEqual(len(state.tasks), 0)

    def test_openlist_taskinfo_abandon_cancels_before_delete_and_retries_delete(self):
        state = _OpenListMockState(
            num_dirs=1,
            files_per_dir=6,
            fail_every=0,
            fail_info_files={"f_01.bin": "500", "f_02.bin": "404"},
            fail_delete_once_files={"f_03.bin"},
        )
        server, url = self._start_server(_OpenListMockHandler, state)
        self.enterContext(mock.patch.object(jobClient.CopyItem, "waitForChange", lambda self, interval: time.sleep(0.001)))

        engine_id = alistMapper.addAlist({"remark": "smoke-ol-cleanup", "url": url, "userName": "admin", "token": "tok"})
        engineService.updateCopyConcurrency(engine_id, 4)
        job_id = self._add_job(engine_id, "/src/", "/dst/", method=0, source_mode=0)

        _, status, counts = self._run_job(job_id)
        self.assertEqual(status, 3)
        self.assertEqual(counts["failNum"], 2)
        landed = {e["name"] for e in state.dirs["/dst/dir_00"]}
        self.assertEqual(landed, {"f_00.bin", "f_03.bin", "f_04.bin", "f_05.bin"})

        events_by_file = defaultdict(list)
        for action, _tid, name in state.task_events:
            events_by_file[name].append(action)

        # Persistent non-404 taskInfo failures must cancel strictly before delete.
        self.assertEqual(
            events_by_file["f_01.bin"],
            ["info"] * jobClient.MAX_TASK_INFO_FAILURES + ["cancel", "delete"],
        )
        # 404 taskInfo must fail immediately without calling cancel or delete.
        self.assertEqual(events_by_file["f_02.bin"], ["info"])
        # Transient delete failure on a finished task retries once without cancel and keeps success.
        self.assertEqual(events_by_file["f_03.bin"], ["info", "delete", "delete"])
        # Healthy sibling files complete and delete cleanly without cancel.
        for ok_name in ("f_00.bin", "f_04.bin", "f_05.bin"):
            self.assertEqual(events_by_file[ok_name], ["info", "delete"])

        self.assertEqual(state.uncancelled_orphans, 0)
        self.assertEqual(len(state.tasks), 0)
        self.assertEqual(state.api_counts["task_cancel"], 1)
        self.assertLess(server.tcp_connections, 12)
        ol_client = engineService.getClientById(engine_id)
        self.assertEqual(len(ol_client.session.cookies), 0)

    def test_aliyun_multidir_bulky_json_keeps_scan_cache_and_releases_locks(self):
        state = _AliyunMockState(["drv-1"], bulky_json=True)
        num_dirs = 12
        src_root = self.base / "local_multidir"
        for d in range(num_dirs):
            dfid = state.add_folder("drv-1", "root", f"d_{d:02d}")
            state.add_file("drv-1", dfid, "keep.txt", b"hello")
            ldir = src_root / f"d_{d:02d}"
            ldir.mkdir(parents=True, exist_ok=True)
            (ldir / "keep.txt").write_bytes(b"hello")
            (ldir / "new.txt").write_bytes(b"world12345")

        _, url = self._start_server(_AliyunMockHandler, state)
        storageMapper.addMount({
            "engineId": self.taosyncEngineId, "name": "src", "driverType": "local",
            "config": {"root_path": str(src_root)}, "enabled": 1, "copyConcurrency": 6, "cacheDays": 0,
        })
        self._add_aliyun_mount("ali", "drv-1", url, concurrency=6, rapid_upload=False, cache_days=0)
        engineService.invalidateClient(self.taosyncEngineId)

        job_id = self._add_job(self.taosyncEngineId, "/src/", "/ali/", method=0, source_mode=0)
        _, status, counts = self._run_job(job_id)

        self.assertEqual(status, 2)
        self.assertEqual(counts["failNum"], 0)
        self.assertEqual(len(state.list_all_files("drv-1")), num_dirs * 2)
        # Concurrent uploads must not invalidate unrelated ScanState directory listings.
        self.assertLessEqual(state.api_counts["list"], num_dirs + 2)
        ts_client = engineService.getClientById(self.taosyncEngineId)
        ali_driver = ts_client.mounts["ali"]["driver"]
        self.assertEqual(len(ali_driver.destination_locks), 0)
        self.assertEqual(len(ali_driver.session.cookies), 0)

    def test_aliyun_multitarget_backpressure_and_singleflight_download_url(self):
        state = _AliyunMockState(["drv-src", "drv-a", "drv-b"], bulky_json=True)
        for d in range(4):
            dfid = state.add_folder("drv-src", "root", f"dir_{d:02d}")
            for f in range(6):
                state.add_file("drv-src", dfid, f"f_{f:02d}.bin", b"0123456789abcdef")

        _, url = self._start_server(_AliyunMockHandler, state)
        self._add_aliyun_mount("ali_src", "drv-src", url, concurrency=6, rapid_upload=True, cache_days=30)
        self._add_aliyun_mount("ali_a", "drv-a", url, concurrency=6, rapid_upload=True, cache_days=30)
        self._add_aliyun_mount("ali_b", "drv-b", url, concurrency=6, rapid_upload=True, cache_days=30)
        engineService.invalidateClient(self.taosyncEngineId)

        # Lower MAX_WAITING_COPY to exercise multi-target interleaved backpressure in milliseconds.
        self.enterContext(mock.patch.object(jobClient, "MAX_WAITING_COPY", 8))
        job_id = self._add_job(self.taosyncEngineId, "/ali_src/", "/ali_a/:/ali_b/", method=0, source_mode=0)
        _, status, counts = self._run_job(job_id)

        self.assertEqual(status, 2)
        self.assertEqual(counts["failNum"], 0)
        expected_files = state.list_all_files("drv-src")
        self.assertEqual(len(expected_files), 24)
        self.assertEqual(state.list_all_files("drv-a"), expected_files)
        self.assertEqual(state.list_all_files("drv-b"), expected_files)
        # Single source scan (5 src dirs + 2 dst roots = 7) and single-flight getDownloadUrl (exact 24).
        self.assertLessEqual(state.api_counts["list"], 8)
        self.assertEqual(state.api_counts["getDownloadUrl"], 24)
        self.assertEqual(state.api_counts["rapid_upload"], 48)
        ts_client = engineService.getClientById(self.taosyncEngineId)
        for mname in ("ali_src", "ali_a", "ali_b"):
            drv = ts_client.mounts[mname]["driver"]
            self.assertEqual(len(drv.destination_locks), 0)
            self.assertEqual(len(drv.session.cookies), 0)

    def test_aliyun_source_mode_incremental_add_and_mirror_delete(self):
        state = _AliyunMockState(["drv-soak"], bulky_json=True)
        src_root = self.base / "local_soak"
        for d in range(3):
            ldir = src_root / f"d_{d:02d}"
            ldir.mkdir(parents=True, exist_ok=True)
            for f in range(4):
                (ldir / f"r1_f{f:02d}.bin").write_bytes(b"payload-1")

        _, url = self._start_server(_AliyunMockHandler, state)
        storageMapper.addMount({
            "engineId": self.taosyncEngineId, "name": "src", "driverType": "local",
            "config": {"root_path": str(src_root)}, "enabled": 1, "copyConcurrency": 6, "cacheDays": 30,
        })
        self._add_aliyun_mount("ali", "drv-soak", url, concurrency=6, rapid_upload=False, cache_days=30)
        engineService.invalidateClient(self.taosyncEngineId)

        job_id = self._add_job(self.taosyncEngineId, "/src/", "/ali/", method=1, source_mode=1)
        _, status1, counts1 = self._run_job(job_id)
        self.assertEqual(status1, 2)
        self.assertEqual(counts1["failNum"], 0)
        self.assertEqual(len(state.list_all_files("drv-soak")), 12)

        # Run 2: add 3 files and remove 2 files on source, invalidate client mid-soak.
        for d in range(3):
            (src_root / f"d_{d:02d}" / "r2_new.bin").write_bytes(b"payload-2")
        (src_root / "d_00" / "r1_f00.bin").unlink()
        (src_root / "d_01" / "r1_f01.bin").unlink()
        engineService.invalidateClient(self.taosyncEngineId)

        _, status2, counts2 = self._run_job(job_id)
        self.assertEqual(status2, 2)
        self.assertEqual(counts2["failNum"], 0)
        self.assertEqual(state.api_counts["delete"], 2)
        self.assertEqual(len(state.list_all_files("drv-soak")), 13)
        self.assertNotIn("d_00/r1_f00.bin", state.list_all_files("drv-soak"))
        self.assertIn("d_02/r2_new.bin", state.list_all_files("drv-soak"))
        ts_client = engineService.getClientById(self.taosyncEngineId)
        ali_driver = ts_client.mounts["ali"]["driver"]
        self.assertEqual(len(ali_driver.destination_locks), 0)
        self.assertEqual(len(ali_driver.session.cookies), 0)


if __name__ == "__main__":
    unittest.main()
