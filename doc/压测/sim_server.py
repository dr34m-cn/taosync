"""Standalone HTTP/1.1 Keep-Alive mock server for TaoSync stress benchmarks.

Runs mock OpenList and Aliyun Drive OpenAPI servers in a separate OS process so
server memory, bulky JSON generation, and Python GIL contention remain completely
isolated from TaoSync client RSS, tracemalloc, and throughput measurements.
"""

import ctypes
import hashlib
import http.server
import json
import os
import posixpath
import socketserver
import sys
import threading
import time
from collections import defaultdict
from urllib.parse import parse_qs, urlparse


def enable_high_res_timer():
    """Improve Windows timer granularity from ~15.6ms to ~1ms for QoS sleeps."""
    if os.name == "nt":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass


class CountingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls, state):
        self.state = state
        self.tcp_connections = 0
        self._conn_lock = threading.Lock()
        super().__init__(server_address, handler_cls)

    def get_request(self):
        sock, addr = super().get_request()
        with self._conn_lock:
            self.tcp_connections += 1
        return sock, addr


# ---------------------------------------------------------------------------
# OpenList / AList HTTP/1.1 Mock
# ---------------------------------------------------------------------------

class OpenListState:
    def __init__(self, config):
        self.lock = threading.Lock()
        self.dirs = {"/src": [], "/dst-a": [], "/dst-b": []}
        num_dirs = int(config["num_dirs"])
        files_per_dir = int(config["files_per_dir"])
        for d in range(num_dirs):
            dname = f"dir_{d:03d}"
            self.dirs["/src"].append({
                "name": dname,
                "is_dir": True,
                "size": 0,
                "modified": "2026-01-01T00:00:00Z",
                "hash_info": None,
            })
            self.dirs[f"/src/{dname}"] = [
                {
                    "name": f"file_{f:04d}.bin",
                    "is_dir": False,
                    "size": 4096 + f,
                    "modified": "2026-01-01T00:00:00Z",
                    "hash_info": {"sha1": f"{d:04x}{f:036x}"},
                }
                for f in range(files_per_dir)
            ]
        self.list_delay = float(config.get("list_delay", 0.001))
        self.copy_delay = float(config.get("copy_delay", 0.002))
        self.fail_every = int(config.get("fail_every", 0))
        self.info_fail_every = int(config.get("info_fail_every", 0))
        self.delete_fail_once_every = int(config.get("delete_fail_once_every", 0))
        self.async_copy = bool(config.get("async_copy", True))
        self.tasks = {}
        self.task_seq = 0
        self.copy_count = 0
        self.uncancelled_orphans = 0
        self.api_counts = defaultdict(int)
        self.num_dirs = num_dirs

    def _norm(self, path):
        p = str(path or "/").replace("\\", "/")
        if not p.startswith("/"):
            p = "/" + p
        p = posixpath.normpath(p)
        return "/" if p in ("", ".") else p

    def bump_source(self, run_idx):
        with self.lock:
            for d in range(self.num_dirs):
                for item in self.dirs[f"/src/dir_{d:03d}"]:
                    item["size"] += 1
                    item["modified"] = f"2026-01-{run_idx + 1:02d}T00:00:00Z"

    def list_dir(self, path, page, per_page):
        if self.list_delay:
            time.sleep(self.list_delay)
        p = self._norm(path)
        with self.lock:
            self.api_counts["list"] += 1
            entries = self.dirs.get(p)
            if entries is None:
                return None
            total = len(entries)
            start = (page - 1) * per_page
            chunk = list(entries[start:start + per_page])
        return {"content": chunk, "total": total}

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
                    "name": name,
                    "is_dir": True,
                    "size": 0,
                    "modified": "2026-01-01T00:00:00Z",
                    "hash_info": None,
                })

    def remove(self, dir_path, names):
        p = self._norm(dir_path)
        with self.lock:
            self.api_counts["remove"] += 1
            entries = self.dirs.get(p)
            if entries is not None:
                name_set = set(names)
                self.dirs[p] = [e for e in entries if e["name"] not in name_set]

    def start_copy(self, src_dir, dst_dir, names):
        src_p = self._norm(src_dir)
        dst_p = self._norm(dst_dir)
        tasks_out = []
        now = time.monotonic()
        with self.lock:
            self.api_counts["copy"] += 1
            src_entries = {e["name"]: e for e in self.dirs.get(src_p, [])}
            dst_entries = self.dirs.setdefault(dst_p, [])
            dst_names = {e["name"]: idx for idx, e in enumerate(dst_entries)}
            for name in names:
                self.copy_count += 1
                failed = self.fail_every > 0 and (self.copy_count % self.fail_every == 0)
                info_fail = self.async_copy and self.info_fail_every > 0 and (self.copy_count % self.info_fail_every == 0)
                delete_fail_once = (
                    self.async_copy
                    and not info_fail
                    and self.delete_fail_once_every > 0
                    and (self.copy_count % self.delete_fail_once_every == 0)
                )
                src_item = src_entries.get(name, {"name": name, "is_dir": False, "size": 1024})
                if not failed and not info_fail:
                    new_item = dict(src_item)
                    if name in dst_names:
                        dst_entries[dst_names[name]] = new_item
                    else:
                        dst_names[name] = len(dst_entries)
                        dst_entries.append(new_item)
                if self.async_copy:
                    self.task_seq += 1
                    tid = f"t-{self.task_seq}"
                    self.tasks[tid] = {
                        "id": tid,
                        "done_at": now + self.copy_delay,
                        "failed": failed,
                        "info_fail": info_fail,
                        "delete_fail_once": delete_fail_once,
                        "cancelled": False,
                    }
                    tasks_out.append({"id": tid})
                elif failed:
                    raise RuntimeError("simulated sync copy error")
        if not self.async_copy and self.copy_delay:
            time.sleep(self.copy_delay)
        return {"tasks": tasks_out}

    def task_info(self, tid):
        with self.lock:
            self.api_counts["task_info"] += 1
            t = self.tasks.get(tid)
            if t is None:
                return "404", None
            if t.get("info_fail"):
                return "500", None
            if t.get("cancelled"):
                return "ok", {"id": tid, "state": 4, "progress": 0.0, "error": "cancelled"}
            done_at = t["done_at"]
            failed = t["failed"]
        if time.monotonic() >= done_at:
            return "ok", {
                "id": tid,
                "state": 7 if failed else 2,
                "progress": 100.0,
                "error": "simulated transfer error" if failed else "",
            }
        return "ok", {"id": tid, "state": 1, "progress": 50.0, "error": ""}

    def task_cancel(self, tid):
        with self.lock:
            self.api_counts["task_cancel"] += 1
            t = self.tasks.get(tid)
            if t is None:
                return False
            t["cancelled"] = True
            return True

    def task_delete(self, tid):
        with self.lock:
            self.api_counts["task_delete"] += 1
            t = self.tasks.get(tid)
            if t is not None and t.get("delete_fail_once"):
                t["delete_fail_once"] = False
                return "500"
            if t is not None and t.get("info_fail") and not t.get("cancelled"):
                self.uncancelled_orphans += 1
            self.tasks.pop(tid, None)
            return "ok"


class OpenListHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", f"ol_trace={time.monotonic_ns()}; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8")) if raw else {}

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/__stats__":
            st = self.server.state
            with st.lock:
                counts = dict(st.api_counts)
                remaining_tasks = len(st.tasks)
                uncancelled_orphans = st.uncancelled_orphans
            self._send_json({
                "tcp_connections": self.server.tcp_connections,
                "api_counts": counts,
                "remaining_tasks": remaining_tasks,
                "uncancelled_orphans": uncancelled_orphans,
            })
        elif parsed.path == "/api/me":
            self._send_json({"code": 200, "message": "ok", "data": {"username": "admin"}})
        elif parsed.path == "/api/admin/storage/list":
            self._send_json({
                "code": 200,
                "message": "ok",
                "data": {
                    "content": [
                        {"mount_path": "/src", "driver": "webdav"},
                        {"mount_path": "/dst-a", "driver": "webdav"},
                        {"mount_path": "/dst-b", "driver": "webdav"},
                    ]
                },
            })
        else:
            self._send_json({"code": 404, "message": "not found", "data": None})

    def do_POST(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        data = self._read_json()
        st = self.server.state
        if parsed.path == "/__bump__":
            st.bump_source(int(data.get("run_idx", 1)))
            self._send_json({"ok": True})
        elif parsed.path == "/api/fs/list":
            res = st.list_dir(data.get("path", "/"), int(data.get("page", 1)), int(data.get("per_page", 200)))
            if res is None:
                self._send_json({"code": 500, "message": "object not found", "data": None})
            else:
                self._send_json({"code": 200, "message": "ok", "data": res})
        elif parsed.path == "/api/fs/mkdir":
            st.mkdir(data.get("path", "/"))
            self._send_json({"code": 200, "message": "ok", "data": None})
        elif parsed.path == "/api/fs/remove":
            st.remove(data.get("dir", "/"), data.get("names", []))
            self._send_json({"code": 200, "message": "ok", "data": None})
        elif parsed.path == "/api/fs/copy":
            try:
                res = st.start_copy(data["src_dir"], data["dst_dir"], data["names"])
                self._send_json({"code": 200, "message": "ok", "data": res})
            except Exception as exc:
                self._send_json({"code": 500, "message": str(exc), "data": None})
        elif parsed.path == "/api/admin/task/copy/info":
            tid = (query.get("tid") or [""])[0]
            status_kind, info = st.task_info(tid)
            if status_kind == "404":
                self._send_json({"code": 404, "message": "404 task not found", "data": None})
            elif status_kind == "500":
                self._send_json({"code": 500, "message": "simulated taskInfo 500", "data": None})
            else:
                self._send_json({"code": 200, "message": "ok", "data": info})
        elif parsed.path == "/api/admin/task/copy/cancel":
            tid = (query.get("tid") or [""])[0]
            if st.task_cancel(tid):
                self._send_json({"code": 200, "message": "ok", "data": None})
            else:
                self._send_json({"code": 404, "message": "404 task not found", "data": None})
        elif parsed.path == "/api/admin/task/copy/delete":
            tid = (query.get("tid") or [""])[0]
            if st.task_delete(tid) == "500":
                self._send_json({"code": 500, "message": "simulated transient delete 500", "data": None})
            else:
                self._send_json({"code": 200, "message": "ok", "data": None})
        else:
            self._send_json({"code": 404, "message": "not found", "data": None})


# ---------------------------------------------------------------------------
# Aliyun Drive OpenAPI HTTP/1.1 Mock with QoS
# ---------------------------------------------------------------------------

class AliyunQoSState:
    def __init__(self, config):
        self.lock = threading.Lock()
        self.qos_scale = float(config.get("qos_scale", 40.0))
        self.bulky_json = bool(config.get("bulky_json", True))
        self.drives = {}
        self.items_by_id = {}
        self.children = {}
        self.uploads = {}
        self.seq = 0
        self.api_counts = defaultdict(int)
        self.qos_locks = {}
        self.qos_next = {}
        self.base_url = ""

        for did in config["drive_ids"]:
            self.drives[did] = "root"
            self.children[(did, "root")] = []
            self.items_by_id[(did, "root")] = {
                "drive_id": did,
                "file_id": "root",
                "parent_file_id": "root",
                "name": "root",
                "type": "folder",
                "updated_at": "2026-01-01T00:00:00Z",
            }

        preset = config.get("preset")
        if preset == "multidir":
            did = config["drive_ids"][0]
            for d in range(int(config["num_dirs"])):
                dfid = self.add_folder(did, "root", f"d_{d:04d}")
                self.add_file(did, dfid, "keep.txt", b"hello")
        elif preset == "flat_thrash":
            did = config["drive_ids"][0]
            fid_a = self.add_folder(did, "root", "a_dir")
            fid_b = self.add_folder(did, "root", "b_dir")
            n_items = int(config["items_per_dir"])
            for i in range(n_items):
                self.add_file(did, fid_a, f"old_{i:05d}.dat", b"1234")
                self.add_file(did, fid_b, f"b_{i:05d}.dat", b"1234")
        elif preset == "multitarget_cloud":
            src_did = config["drive_ids"][0]
            num_dirs = int(config.get("num_dirs", 45))
            files_per_dir = int(config.get("files_per_dir", 100))
            for d in range(num_dirs):
                dfid = self.add_folder(src_did, "root", f"dir_{d:02d}")
                for f in range(files_per_dir):
                    self.add_file(src_did, dfid, f"f_{f:03d}.bin", b"0123456789abcdef")

    def _qos_gate(self, drive_id, kind):
        base_rates = {"list": 3.9, "link": 0.9, "other": 14.9, "search": 10.0}
        interval = 1.0 / (base_rates[kind] * self.qos_scale)
        key = (drive_id, kind)
        with self.lock:
            gate_lock = self.qos_locks.setdefault(key, threading.Lock())
        with gate_lock:
            now = time.monotonic()
            slot = max(now, self.qos_next.get(key, now))
            self.qos_next[key] = slot + interval
        delay = slot - now
        if delay > 0:
            time.sleep(delay)

    def _make_item_payload(self, item):
        out = dict(item)
        if self.bulky_json:
            fid = item["file_id"]
            out["domain_id"] = "bj29"
            out["category"] = "image" if item["type"] == "file" else "folder"
            out["status"] = "available"
            out["trashed"] = False
            out["thumbnail"] = f"https://cdn.alipan.test/thumb/{fid}/" + ("t" * 360)
            out["url"] = f"https://oss.alipan.test/signed/{fid}/" + ("u" * 420)
            out["image_media_metadata"] = {
                "width": 4032,
                "height": 3024,
                "exif": f"EXIF-{fid}-" + ("e" * 500),
            }
            out["ex_fields_info"] = {"sync_tag": f"tag-{fid}", "extra": "x" * 250}
        return out

    def add_folder(self, drive_id, parent_id, name):
        self.seq += 1
        fid = f"dir-{self.seq}"
        item = {
            "drive_id": drive_id,
            "file_id": fid,
            "parent_file_id": parent_id,
            "name": name,
            "type": "folder",
            "size": 0,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        self.items_by_id[(drive_id, fid)] = item
        self.children[(drive_id, fid)] = []
        self.children[(drive_id, parent_id)].append(item)
        return fid

    def add_file(self, drive_id, parent_id, name, content=b"hello"):
        sha1 = hashlib.sha1(content).hexdigest().upper()
        self.seq += 1
        fid = f"file-{self.seq}"
        item = {
            "drive_id": drive_id,
            "file_id": fid,
            "parent_file_id": parent_id,
            "name": name,
            "type": "file",
            "size": len(content),
            "content_hash": sha1,
            "content_hash_name": "sha1",
            "crc64_hash": str(self.seq),
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        self.items_by_id[(drive_id, fid)] = item
        self.children[(drive_id, parent_id)].append(item)
        return fid


class AliyunHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", f"acw_tc={time.monotonic_ns()}; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8")) if raw else {}

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/__stats__":
            st = self.server.state
            with st.lock:
                counts = dict(st.api_counts)
                remaining_tasks = len(st.tasks)
                uncancelled_orphans = st.uncancelled_orphans
            self._send_json({
                "tcp_connections": self.server.tcp_connections,
                "api_counts": counts,
                "remaining_tasks": remaining_tasks,
                "uncancelled_orphans": uncancelled_orphans,
            })
            return
        if parsed.path.startswith("/download/"):
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 3:
                did, fid = parts[1], parts[2]
                st = self.server.state
                with st.lock:
                    st.api_counts["download_range"] += 1
                    item = st.items_by_id.get((did, fid))
                if item is None:
                    self._send_json({"code": "NotFound"}, status=404)
                    return
                total = int(item.get("size") or 16)
                payload = b"0123456789abcdef"[:total].ljust(total, b"x")
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    s, e = rng[6:].split("-", 1)
                    start = int(s) if s else 0
                    end = int(e) if e else total - 1
                    end = min(end, total - 1)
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
        self._send_json({"code": "NotFound"}, status=404)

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
        data = self._read_json()
        st = self.server.state
        did = data.get("drive_id") or next(iter(st.drives))

        if parsed.path == "/adrive/v1.0/user/getDriveInfo":
            with st.lock:
                st.api_counts["getDriveInfo"] += 1
            self._send_json({"default_drive_id": did, "resource_drive_id": did})
            return

        if parsed.path == "/adrive/v1.0/openFile/list":
            st._qos_gate(did, "list")
            parent_id = data["parent_file_id"]
            limit = int(data.get("limit") or 200)
            offset = int(data.get("marker") or 0)
            with st.lock:
                st.api_counts["list"] += 1
                kids = st.children.get((did, parent_id))
                if kids is None:
                    self._send_json({"code": "NotFound.ParentFile", "message": "not found"}, status=404)
                    return
                page = kids[offset:offset + limit]
                next_marker = str(offset + limit) if offset + limit < len(kids) else ""
                items = [st._make_item_payload(item) for item in page]
            self._send_json({"items": items, "next_marker": next_marker})
            return

        if parsed.path == "/adrive/v1.0/openFile/search":
            st._qos_gate(did, "search")
            query = data.get("query", "")
            parts = query.split("'")
            parent_id = parts[1] if len(parts) > 3 else "root"
            name = parts[3] if len(parts) > 3 else ""
            with st.lock:
                st.api_counts["search"] += 1
                kids = st.children.get((did, parent_id), [])
                items = [st._make_item_payload(it) for it in kids if it["name"] == name]
            self._send_json({"items": items, "next_marker": ""})
            return

        if parsed.path == "/adrive/v1.0/openFile/getDownloadUrl":
            st._qos_gate(did, "link")
            fid = data["file_id"]
            with st.lock:
                st.api_counts["getDownloadUrl"] += 1
                item = st.items_by_id.get((did, fid))
                if item is None:
                    self._send_json({"code": "NotFound.File", "message": "missing file"}, status=404)
                    return
                url = f"{st.base_url}/download/{did}/{fid}"
            self._send_json({"url": url, "expiration": "2099-01-01T00:00:00Z", "size": item.get("size", 16)})
            return

        if parsed.path == "/adrive/v1.0/openFile/create":
            st._qos_gate(did, "other")
            parent_id = data["parent_file_id"]
            name = data["name"]
            ftype = data.get("type", "file")
            check_mode = data.get("check_name_mode", "ignore")
            size = int(data.get("size") or 0)
            with st.lock:
                st.api_counts["create"] += 1
                kids = st.children.get((did, parent_id))
                if kids is None:
                    self._send_json({"code": "NotFound.ParentFile", "message": "missing parent"}, status=404)
                    return
                existing = [it for it in kids if it["name"] == name]
                if ftype == "folder":
                    if existing:
                        self._send_json({"file_id": existing[0]["file_id"], "exist": True})
                        return
                    fid = st.add_folder(did, parent_id, name)
                    self._send_json({"file_id": fid, "exist": False})
                    return
                if check_mode == "refuse" and existing:
                    self._send_json({"file_id": existing[0]["file_id"], "exist": True})
                    return
                if data.get("content_hash") and data.get("proof_code"):
                    st.api_counts["rapid_upload"] += 1
                    st.seq += 1
                    fid = f"file-{st.seq}"
                    item = {
                        "drive_id": did,
                        "file_id": fid,
                        "parent_file_id": parent_id,
                        "name": name,
                        "type": "file",
                        "size": size,
                        "content_hash": str(data["content_hash"]).upper(),
                        "content_hash_name": "sha1",
                        "crc64_hash": fid,
                        "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-01-01T00:00:00Z",
                    }
                    st.items_by_id[(did, fid)] = item
                    kids.append(item)
                    self._send_json({"file_id": fid, "rapid_upload": True, "exist": False})
                    return
                st.seq += 1
                fid = f"file-{st.seq}"
                upload_id = f"up-{st.seq}"
                part_list = data.get("part_info_list") or [{"part_number": 1}]
                st.uploads[fid] = {
                    "drive_id": did,
                    "parent_id": parent_id,
                    "name": name,
                    "size": size,
                    "upload_id": upload_id,
                    "bytes": 0,
                }
                resp_parts = [
                    {"part_number": p["part_number"], "upload_url": f"{st.base_url}/upload/{fid}/{p['part_number']}"}
                    for p in part_list
                ]
            self._send_json({
                "file_id": fid,
                "upload_id": upload_id,
                "rapid_upload": False,
                "exist": False,
                "part_info_list": resp_parts,
            })
            return

        if parsed.path == "/adrive/v1.0/openFile/complete":
            st._qos_gate(did, "other")
            fid = data["file_id"]
            with st.lock:
                st.api_counts["complete"] += 1
                up = st.uploads.pop(fid, None)
                if up is None:
                    self._send_json({"code": "NotFound.File", "message": "no upload"}, status=404)
                    return
                item = {
                    "drive_id": up["drive_id"],
                    "file_id": fid,
                    "parent_file_id": up["parent_id"],
                    "name": up["name"],
                    "type": "file",
                    "size": up["size"],
                    "content_hash": hashlib.sha1(f"{up['name']}:{up['size']}".encode()).hexdigest().upper(),
                    "content_hash_name": "sha1",
                    "crc64_hash": fid,
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                }
                st.items_by_id[(up["drive_id"], fid)] = item
                st.children[(up["drive_id"], up["parent_id"])].append(item)
            self._send_json({"file_id": fid, "name": up["name"], "size": up["size"]})
            return

        if parsed.path in ("/adrive/v1.0/openFile/recyclebin/trash", "/adrive/v1.0/openFile/delete"):
            st._qos_gate(did, "other")
            fid = data["file_id"]
            with st.lock:
                st.api_counts["delete"] += 1
                item = st.items_by_id.pop((did, fid), None)
                if item is not None:
                    parent = st.children.get((did, item["parent_file_id"]))
                    if parent is not None:
                        st.children[(did, item["parent_file_id"])] = [x for x in parent if x["file_id"] != fid]
            self._send_json({"file_id": fid})
            return

        self._send_json({"code": "NotFound", "message": parsed.path}, status=404)


def main():
    enable_high_res_timer()
    mode = sys.argv[1]
    config = json.loads(sys.argv[2])
    if mode == "openlist":
        state = OpenListState(config)
        server = CountingHTTPServer(("127.0.0.1", 0), OpenListHandler, state)
    elif mode == "aliyun":
        state = AliyunQoSState(config)
        server = CountingHTTPServer(("127.0.0.1", 0), AliyunHandler, state)
        state.base_url = f"http://127.0.0.1:{server.server_address[1]}"
    else:
        raise ValueError(f"Unsupported mock mode: {mode}")
    port = server.server_address[1]
    print(json.dumps({"port": port}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
