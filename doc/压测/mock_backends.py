"""Reusable loopback HTTP/HTTPS servers and hierarchical protocol peers.

Provides full-content, thread-safe backends for TaoSync's pre-release
verification and stress suite across both engines (TaoSync built-in +
OpenList/AList) and all 8 storage drivers (local, webdav, s3, aliyun, ftp,
sftp, smb, crypt).
"""

import base64
import datetime
import email.utils
import errno
import ftplib
import hashlib
import http.server
import io
import json
import ntpath
import os
import posixpath
import re
import shutil
import socketserver
import ssl
import stat
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.sax.saxutils import escape


# ---------------------------------------------------------------------------
# Common HTTP server primitives
# ---------------------------------------------------------------------------

class CountingThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls):
        self.tcp_connections = 0
        self._conn_lock = threading.Lock()
        super().__init__(server_address, handler_cls)

    def get_request(self):
        sock, addr = super().get_request()
        with self._conn_lock:
            self.tcp_connections += 1
        return sock, addr


def _generate_self_signed_cert(temp_dir):
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = Path(temp_dir) / "server.crt"
    key_path = Path(temp_dir) / "server.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return str(cert_path), str(key_path)


def _encode_href(path, is_dir=False):
    parts = [quote(p, safe="-_.~") for p in path.split("/") if p]
    encoded = "/" + "/".join(parts) if parts else "/"
    if is_dir and not encoded.endswith("/"):
        encoded += "/"
    return encoded


def _iso_utc(ts):
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


# ---------------------------------------------------------------------------
# 1. Real Loopback WebDAV Server (HTTP/HTTPS, Basic/Digest/None, Set-Cookie)
# ---------------------------------------------------------------------------

class LoopbackWebDavServer:
    """RFC 4918 HTTP/HTTPS WebDAV loopback server backed by a temp directory."""

    def __init__(
        self,
        root_dir,
        *,
        base_path="/dav",
        auth_mode="basic",
        username="alice",
        password="secret-password",
        use_tls=False,
        xml_dialect="D",
        copy_error_status=None,
        nonempty_delete_409=False,
        ignore_range=False,
        redirect_get_base=None,
        serve_gzip_encoding=False,
        emit_cookies=True,
        fast_etag=False,
        record_requests=True,
    ):
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.base_path = "/" + base_path.strip("/") if base_path.strip("/") else ""
        self.auth_mode = auth_mode
        self.username = username
        self.password = password
        self.use_tls = use_tls
        self.xml_dialect = xml_dialect
        self.copy_error_status = copy_error_status
        self.nonempty_delete_409 = nonempty_delete_409
        self.ignore_range = ignore_range
        self.redirect_get_base = redirect_get_base
        self.serve_gzip_encoding = serve_gzip_encoding
        self.emit_cookies = emit_cookies
        self.fast_etag = fast_etag
        self.record_requests = record_requests
        self.realm = "TaoSync-WebDAV"
        self.nonce = "abcdef1234567890"
        self.requests_log = []
        self.method_counts = defaultdict(int)
        self.fault_queue = []
        self.drop_get_once_after = None
        self._lock = threading.Lock()
        self._cert_dir = None
        self.server = None
        self.thread = None
        self.port = None

    @property
    def scheme(self):
        return "https" if self.use_tls else "http"

    @property
    def url(self):
        return f"{self.scheme}://127.0.0.1:{self.port}{self.base_path}"

    @property
    def tcp_connections(self):
        return self.server.tcp_connections if self.server else 0

    def tree_snapshot(self, subdir=""):
        base = self.root_dir / subdir if subdir else self.root_dir
        out = {}
        if not base.exists():
            return out
        for p in sorted(base.rglob("*")):
            if p.is_file():
                rel = p.relative_to(base).as_posix()
                out[rel] = p.read_bytes()
        return out

    def start(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _check_auth(self):
                if parent.auth_mode == "none":
                    return True
                header = self.headers.get("Authorization", "")
                if parent.auth_mode == "basic":
                    expected = "Basic " + base64.b64encode(
                        f"{parent.username}:{parent.password}".encode("utf-8")
                    ).decode("ascii")
                    if header == expected:
                        return True
                    self._send_simple(401, b"Unauthorized", {"WWW-Authenticate": f'Basic realm="{parent.realm}"'})
                    return False
                if parent.auth_mode == "digest":
                    if header.startswith("Digest "):
                        fields = {}
                        for match in re.finditer(r'([a-zA-Z0-9_-]+)=(?:"([^"]*)"|([^,\s]+))', header[7:]):
                            fields[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
                        if (
                            fields.get("username") == parent.username
                            and fields.get("realm") == parent.realm
                            and fields.get("nonce") == parent.nonce
                        ):
                            ha1 = hashlib.md5(f"{parent.username}:{parent.realm}:{parent.password}".encode()).hexdigest()
                            uri = fields.get("uri", self.path)
                            ha2 = hashlib.md5(f"{self.command}:{uri}".encode()).hexdigest()
                            qop = fields.get("qop")
                            if qop:
                                expected_resp = hashlib.md5(
                                    f"{ha1}:{parent.nonce}:{fields.get('nc')}:{fields.get('cnonce')}:{qop}:{ha2}".encode()
                                ).hexdigest()
                            else:
                                expected_resp = hashlib.md5(f"{ha1}:{parent.nonce}:{ha2}".encode()).hexdigest()
                            if fields.get("response") == expected_resp:
                                return True
                    self._send_simple(
                        401,
                        b"Unauthorized",
                        {"WWW-Authenticate": f'Digest realm="{parent.realm}", nonce="{parent.nonce}", qop="auth"'},
                    )
                    return False
                return False

            def _record(self):
                with parent._lock:
                    parent.method_counts[self.command] += 1
                    if parent.record_requests and len(parent.requests_log) < 20000:
                        parent.requests_log.append((self.command, self.path, dict(self.headers)))

            def _pop_fault(self):
                with parent._lock:
                    return parent.fault_queue.pop(0) if parent.fault_queue else None

            def _send_simple(self, status, body=b"", headers=None):
                self.send_response(status)
                hdrs = dict(headers or {})
                hdrs.setdefault("Content-Length", str(len(body)))
                if parent.emit_cookies:
                    hdrs.setdefault("Set-Cookie", f"dav_sid={time.monotonic_ns()}; Path=/")
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.end_headers()
                if body and self.command != "HEAD":
                    self.wfile.write(body)

            def _drain_body(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(65536, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)

            def _fs_path(self, raw_url_path):
                decoded = unquote(urlsplit(raw_url_path).path)
                normalized = "/" + "/".join(p for p in decoded.split("/") if p) if decoded.strip("/") else "/"
                base = parent.base_path or "/"
                if base != "/":
                    if normalized == base:
                        rel = ""
                    elif normalized.startswith(base + "/"):
                        rel = normalized[len(base) + 1:]
                    else:
                        return None, normalized
                else:
                    rel = normalized.lstrip("/")
                parts = [p for p in rel.split("/") if p]
                if any(p in (".", "..") for p in parts):
                    return None, normalized
                return parent.root_dir.joinpath(*parts), normalized

            def _etag_for(self, fs_path, st, is_dir):
                if is_dir or parent.fast_etag:
                    return f'"{st.st_size}-{int(st.st_mtime_ns)}"'
                return f'"{hashlib.md5(fs_path.read_bytes()).hexdigest()}"'

            def _propfind_response_xml(self, url_path, fs_path):
                is_dir = fs_path.is_dir()
                st = fs_path.stat()
                href = _encode_href(url_path, is_dir=is_dir)
                mod = email.utils.formatdate(st.st_mtime, usegmt=True)
                etag = self._etag_for(fs_path, st, is_dir)
                p = "" if parent.xml_dialect == "default" else f"{parent.xml_dialect}:"
                rtype = f"<{p}resourcetype><{p}collection/></{p}resourcetype>" if is_dir else f"<{p}resourcetype/>"
                size_xml = "" if is_dir else f"<{p}getcontentlength>{st.st_size}</{p}getcontentlength>"
                return (
                    f"<{p}response>"
                    f"<{p}href>{escape(href)}</{p}href>"
                    f"<{p}propstat><{p}prop>{rtype}{size_xml}"
                    f"<{p}getlastmodified>{escape(mod)}</{p}getlastmodified>"
                    f"<{p}getetag>{escape(etag)}</{p}getetag>"
                    f"</{p}prop><{p}status>HTTP/1.1 200 OK</{p}status></{p}propstat>"
                    f"</{p}response>"
                )

            def _before(self):
                self._record()
                fault = self._pop_fault()
                if fault is not None:
                    self._drain_body()
                    self._send_simple(fault[0], b"fault", fault[1])
                    return False
                if not self._check_auth():
                    self._drain_body()
                    return False
                return True

            def do_OPTIONS(self):
                if not self._before():
                    return
                self._send_simple(
                    200,
                    b"",
                    {"DAV": "1, 2", "Allow": "OPTIONS, GET, HEAD, PUT, DELETE, MKCOL, PROPFIND, COPY, MOVE"},
                )

            def do_PROPFIND(self):
                if not self._before():
                    return
                self._drain_body()
                fs_path, norm = self._fs_path(self.path)
                if fs_path is None or not fs_path.exists():
                    self._send_simple(404, b"Not Found")
                    return
                depth = self.headers.get("Depth", "0").strip()
                items = [self._propfind_response_xml(norm, fs_path)]
                if depth == "1" and fs_path.is_dir():
                    for child in sorted(fs_path.iterdir(), key=lambda p: p.name):
                        child_url = posixpath.join(norm, child.name)
                        items.append(self._propfind_response_xml(child_url, child))
                if parent.xml_dialect == "default":
                    xml = (
                        '<?xml version="1.0" encoding="utf-8"?>'
                        '<multistatus xmlns="DAV:">' + "".join(items) + "</multistatus>"
                    ).encode("utf-8")
                else:
                    ns = parent.xml_dialect
                    xml = (
                        f'<?xml version="1.0" encoding="utf-8"?>'
                        f'<{ns}:multistatus xmlns:{ns}="DAV:">' + "".join(items) + f"</{ns}:multistatus>"
                    ).encode("utf-8")
                self._send_simple(207, xml, {"Content-Type": "application/xml; charset=utf-8"})

            def do_MKCOL(self):
                if not self._before():
                    return
                self._drain_body()
                fs_path, _ = self._fs_path(self.path)
                if fs_path is None:
                    self._send_simple(403, b"Forbidden")
                    return
                if fs_path.exists():
                    self._send_simple(405, b"Already Exists")
                    return
                if not fs_path.parent.exists():
                    self._send_simple(409, b"Conflict")
                    return
                fs_path.mkdir()
                self._send_simple(201, b"")

            def do_HEAD(self):
                if not self._before():
                    return
                fs_path, _ = self._fs_path(self.path)
                if fs_path is None or not fs_path.exists():
                    self._send_simple(404, b"")
                    return
                if fs_path.is_dir():
                    self._send_simple(200, b"", {"Content-Length": "0"})
                    return
                st = fs_path.stat()
                etag = self._etag_for(fs_path, st, False)
                self._send_simple(200, b"", {"Content-Length": str(st.st_size), "ETag": etag})

            def do_GET(self):
                if not self._before():
                    return
                fs_path, norm = self._fs_path(self.path)
                if fs_path is None or not fs_path.exists():
                    self._send_simple(404, b"Not Found")
                    return
                if fs_path.is_dir():
                    if not self.path.endswith("/"):
                        self._send_simple(301, b"", {"Location": self.path + "/"})
                        return
                    self._send_simple(200, b"<html>dir</html>", {"Content-Type": "text/html"})
                    return
                if parent.redirect_get_base:
                    rel = norm[len(parent.base_path):] if parent.base_path else norm
                    target = parent.redirect_get_base.rstrip("/") + _encode_href(rel)
                    self._send_simple(302, b"", {"Location": target})
                    return
                st = fs_path.stat()
                data = fs_path.read_bytes()
                etag = self._etag_for(fs_path, st, False)
                extra = {"ETag": etag}
                if parent.serve_gzip_encoding:
                    extra["Content-Encoding"] = "gzip"
                if_match = self.headers.get("If-Match")
                if if_match and if_match != etag:
                    self._send_simple(412, b"Precondition Failed")
                    return
                range_header = self.headers.get("Range")
                if range_header and not parent.ignore_range and range_header.startswith("bytes="):
                    spec = range_header[6:].split(",", 1)[0]
                    start_s, end_s = spec.split("-", 1)
                    start = int(start_s)
                    end = int(end_s) if end_s else len(data) - 1
                    end = min(end, len(data) - 1)
                    if start > end or start >= len(data):
                        self._send_simple(416, b"Range Not Satisfiable")
                        return
                    sliced = data[start:end + 1]
                    extra["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
                    self._send_simple(206, sliced, extra)
                    return
                with parent._lock:
                    drop_after = parent.drop_get_once_after
                    if drop_after is not None:
                        parent.drop_get_once_after = None
                if drop_after is not None and drop_after < len(data):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    for k, v in extra.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(data[:drop_after])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self._send_simple(200, data, extra)

            def do_PUT(self):
                if not self._before():
                    return
                fs_path, _ = self._fs_path(self.path)
                if fs_path is None:
                    self._drain_body()
                    self._send_simple(403, b"Forbidden")
                    return
                if fs_path.exists() and fs_path.is_dir():
                    self._drain_body()
                    self._send_simple(405, b"Method Not Allowed")
                    return
                if not fs_path.parent.exists():
                    self._drain_body()
                    self._send_simple(409, b"Conflict")
                    return
                raw_len = self.headers.get("Content-Length")
                if raw_len is None:
                    self._send_simple(411, b"Length Required")
                    return
                expected = int(raw_len)
                received = bytearray()
                while len(received) < expected:
                    chunk = self.rfile.read(min(65536, expected - len(received)))
                    if not chunk:
                        self.close_connection = True
                        return
                    received.extend(chunk)
                created = not fs_path.exists()
                fs_path.write_bytes(bytes(received))
                self._send_simple(201 if created else 204, b"")

            def do_DELETE(self):
                if not self._before():
                    return
                self._drain_body()
                fs_path, _ = self._fs_path(self.path)
                if fs_path is None or not fs_path.exists():
                    self._send_simple(404, b"Not Found")
                    return
                if fs_path.is_dir():
                    if parent.nonempty_delete_409 and any(fs_path.iterdir()):
                        self._send_simple(409, b"Directory Not Empty")
                        return
                    shutil.rmtree(fs_path)
                else:
                    fs_path.unlink()
                self._send_simple(204, b"")

            def do_COPY(self):
                if not self._before():
                    return
                self._drain_body()
                if parent.copy_error_status is not None:
                    self._send_simple(parent.copy_error_status, b"Copy Disabled")
                    return
                src_path, _ = self._fs_path(self.path)
                if src_path is None or not src_path.exists():
                    self._send_simple(404, b"Not Found")
                    return
                dest_hdr = self.headers.get("Destination", "")
                dst_path, _ = self._fs_path(dest_hdr)
                if dst_path is None or not dst_path.parent.exists():
                    self._send_simple(409, b"Conflict")
                    return
                existed = dst_path.exists()
                if existed and self.headers.get("Overwrite", "T").upper() == "F":
                    self._send_simple(412, b"Precondition Failed")
                    return
                shutil.copyfile(src_path, dst_path)
                self._send_simple(204 if existed else 201, b"")

        self.server = CountingThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        if self.use_tls:
            self._cert_dir = tempfile.TemporaryDirectory()
            cert_file, key_file = _generate_self_signed_cert(self._cert_dir.name)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
            self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread is not None:
            self.thread.join(timeout=3)
            self.thread = None
        if self._cert_dir is not None:
            self._cert_dir.cleanup()
            self._cert_dir = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()


# ---------------------------------------------------------------------------
# 2. Real Loopback S3 Server (HTTP/1.1 Keep-Alive, path-style, full bytes)
# ---------------------------------------------------------------------------

class LoopbackS3Server:
    """In-memory real HTTP/1.1 S3-compatible loopback server (path-style)."""

    def __init__(self, buckets=("test-bucket",), *, emit_cookies=True, copy_not_implemented=False):
        self._lock = threading.Lock()
        self.objects = {b: {} for b in buckets}  # bucket -> key -> {"data": bytes, "etag": str, "mtime": float}
        self.uploads = {}  # upload_id -> {"bucket": b, "key": k, "parts": {num: (bytes, etag)}}
        self._seq = 0
        self.emit_cookies = emit_cookies
        self.copy_not_implemented = copy_not_implemented
        self.fault_queue = []
        self.drop_get_once_after = None
        self.api_counts = defaultdict(int)
        self.server = None
        self.thread = None
        self.port = None

    @property
    def endpoint(self):
        return f"http://127.0.0.1:{self.port}"

    @property
    def tcp_connections(self):
        return self.server.tcp_connections if self.server else 0

    def put_object(self, bucket, key, data, etag=None):
        key = key.lstrip("/")
        raw = bytes(data)
        with self._lock:
            self.objects.setdefault(bucket, {})[key] = {
                "data": raw,
                "etag": etag or hashlib.md5(raw).hexdigest(),
                "mtime": time.time(),
            }

    def get_object(self, bucket, key):
        key = key.lstrip("/")
        with self._lock:
            obj = self.objects.get(bucket, {}).get(key)
            return obj["data"] if obj is not None else None

    def delete_object(self, bucket, key):
        key = key.lstrip("/")
        with self._lock:
            self.objects.get(bucket, {}).pop(key, None)

    def tree_snapshot(self, bucket, prefix=""):
        pref = prefix.strip("/")
        pref_slash = (pref + "/") if pref else ""
        out = {}
        with self._lock:
            for k, v in sorted(self.objects.get(bucket, {}).items()):
                if k.endswith("/"):
                    continue
                if pref_slash:
                    if not k.startswith(pref_slash):
                        continue
                    rel = k[len(pref_slash):]
                else:
                    rel = k
                out[rel] = v["data"]
        return out

    def start(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _send(self, status, body=b"", headers=None):
                self.send_response(status)
                hdrs = dict(headers or {})
                hdrs.setdefault("Content-Length", str(len(body)))
                if parent.emit_cookies:
                    hdrs.setdefault("Set-Cookie", f"s3_sid={time.monotonic_ns()}; Path=/")
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.end_headers()
                if body and self.command != "HEAD":
                    self.wfile.write(body)

            def _xml_error(self, status, code, message=""):
                body = (
                    f'<?xml version="1.0" encoding="UTF-8"?>'
                    f"<Error><Code>{escape(code)}</Code><Message>{escape(message)}</Message></Error>"
                ).encode("utf-8")
                self._send(status, body, {"Content-Type": "application/xml"})

            def _read_body(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return b""
                buf = bytearray()
                while len(buf) < length:
                    chunk = self.rfile.read(min(65536, length - len(buf)))
                    if not chunk:
                        break
                    buf.extend(chunk)
                return bytes(buf)

            def _pop_fault(self):
                with parent._lock:
                    return parent.fault_queue.pop(0) if parent.fault_queue else None

            def _split_bucket_key(self):
                parsed = urlsplit(self.path)
                raw_path = parsed.path.lstrip("/")
                if "/" in raw_path:
                    bucket_enc, key_enc = raw_path.split("/", 1)
                    bucket = unquote(bucket_enc)
                    key = unquote(key_enc)
                else:
                    bucket = unquote(raw_path)
                    key = ""
                query = parse_qs(parsed.query, keep_blank_values=True)
                return bucket, key, query

            def do_HEAD(self):
                fault = self._pop_fault()
                if fault is not None:
                    self._send(fault[0], b"", fault[1])
                    return
                bucket, key, _ = self._split_bucket_key()
                with parent._lock:
                    parent.api_counts["head"] += 1
                    obj = parent.objects.get(bucket, {}).get(key)
                if obj is None:
                    self._send(404, b"")
                    return
                self._send(
                    200,
                    b"",
                    {
                        "Content-Length": str(len(obj["data"])),
                        "ETag": f'"{obj["etag"]}"',
                        "Last-Modified": email.utils.formatdate(obj["mtime"], usegmt=True),
                    },
                )

            def do_GET(self):
                fault = self._pop_fault()
                if fault is not None:
                    self._send(fault[0], b"fault", fault[1])
                    return
                bucket, key, query = self._split_bucket_key()
                if not key and "list-type" in query:
                    prefix = (query.get("prefix") or [""])[0]
                    delimiter = (query.get("delimiter") or [""])[0]
                    max_keys = int((query.get("max-keys") or ["1000"])[0])
                    token = (query.get("continuation-token") or [""])[0]
                    encoding_type = (query.get("encoding-type") or [""])[0]
                    with parent._lock:
                        parent.api_counts["list"] += 1
                        if bucket not in parent.objects:
                            self._xml_error(404, "NoSuchBucket", bucket)
                            return
                        all_items = sorted(parent.objects[bucket].items())
                    entries = []
                    common = set()
                    for k, meta in all_items:
                        if not k.startswith(prefix):
                            continue
                        rest = k[len(prefix):]
                        if delimiter and delimiter in rest:
                            cp = prefix + rest.split(delimiter, 1)[0] + delimiter
                            common.add(cp)
                        else:
                            entries.append(("key", k, meta))
                    combined = sorted(
                        entries + [("prefix", cp, None) for cp in common],
                        key=lambda x: x[1],
                    )
                    offset = int(token) if token else 0
                    page = combined[offset:offset + max_keys]
                    truncated = offset + max_keys < len(combined)
                    next_token = str(offset + max_keys) if truncated else ""

                    def enc(s):
                        return quote(s, safe="/-_.~") if encoding_type == "url" else s

                    parts = ['<?xml version="1.0" encoding="UTF-8"?><ListBucketResult>']
                    if encoding_type == "url":
                        parts.append("<EncodingType>url</EncodingType>")
                    parts.append(f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>")
                    if next_token:
                        parts.append(f"<NextContinuationToken>{escape(next_token)}</NextContinuationToken>")
                    for kind, item_key, meta in page:
                        if kind == "key":
                            parts.append(
                                f"<Contents><Key>{escape(enc(item_key))}</Key>"
                                f"<Size>{len(meta['data'])}</Size>"
                                f"<ETag>\"{escape(meta['etag'])}\"</ETag>"
                                f"<LastModified>{_iso_utc(meta['mtime'])}</LastModified></Contents>"
                            )
                        else:
                            parts.append(f"<CommonPrefixes><Prefix>{escape(enc(item_key))}</Prefix></CommonPrefixes>")
                    parts.append("</ListBucketResult>")
                    self._send(200, "".join(parts).encode("utf-8"), {"Content-Type": "application/xml"})
                    return

                with parent._lock:
                    parent.api_counts["get"] += 1
                    obj = parent.objects.get(bucket, {}).get(key)
                    drop_after = parent.drop_get_once_after
                    if obj is not None and drop_after is not None:
                        parent.drop_get_once_after = None
                if obj is None:
                    self._xml_error(404, "NoSuchKey", key)
                    return
                data = obj["data"]
                etag = f'"{obj["etag"]}"'
                if_match = self.headers.get("If-Match")
                if if_match and if_match != etag:
                    self._xml_error(412, "PreconditionFailed", "ETag mismatch")
                    return
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    s, e = rng[6:].split("-", 1)
                    start = int(s) if s else 0
                    end = int(e) if e else len(data) - 1
                    end = min(end, len(data) - 1)
                    if start > end or start >= len(data):
                        self._xml_error(416, "InvalidRange", rng)
                        return
                    chunk = data[start:end + 1]
                    self._send(
                        206,
                        chunk,
                        {
                            "ETag": etag,
                            "Content-Range": f"bytes {start}-{end}/{len(data)}",
                            "Last-Modified": email.utils.formatdate(obj["mtime"], usegmt=True),
                        },
                    )
                    return
                if drop_after is not None and drop_after < len(data):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("ETag", etag)
                    self.end_headers()
                    self.wfile.write(data[:drop_after])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self._send(
                    200,
                    data,
                    {
                        "ETag": etag,
                        "Last-Modified": email.utils.formatdate(obj["mtime"], usegmt=True),
                    },
                )

            def do_PUT(self):
                body = self._read_body()
                fault = self._pop_fault()
                if fault is not None:
                    self._send(fault[0], b"fault", fault[1])
                    return
                bucket, key, query = self._split_bucket_key()
                upload_id = (query.get("uploadId") or [""])[0]
                part_num = (query.get("partNumber") or [""])[0]
                copy_src = self.headers.get("x-amz-copy-source")

                if upload_id and part_num:
                    with parent._lock:
                        parent.api_counts["upload_part"] += 1
                        up = parent.uploads.get(upload_id)
                        if up is None:
                            self._xml_error(404, "NoSuchUpload", upload_id)
                            return
                        part_data = body
                        if copy_src:
                            src_clean = unquote(copy_src.lstrip("/"))
                            sb, sk = src_clean.split("/", 1)
                            src_obj = parent.objects.get(sb, {}).get(sk)
                            if src_obj is None:
                                self._xml_error(404, "NoSuchKey", sk)
                                return
                            rng = self.headers.get("x-amz-copy-source-range", "")
                            if rng.startswith("bytes="):
                                s, e = rng[6:].split("-", 1)
                                part_data = src_obj["data"][int(s):int(e) + 1]
                            else:
                                part_data = src_obj["data"]
                        etag = hashlib.md5(part_data).hexdigest()
                        up["parts"][int(part_num)] = (part_data, etag)
                    if copy_src:
                        xml = f'<CopyPartResult><ETag>"{etag}"</ETag></CopyPartResult>'.encode("utf-8")
                        self._send(200, xml, {"Content-Type": "application/xml", "ETag": f'"{etag}"'})
                    else:
                        self._send(200, b"", {"ETag": f'"{etag}"'})
                    return

                if copy_src:
                    if parent.copy_not_implemented:
                        self._xml_error(501, "NotImplemented", "Copy disabled")
                        return
                    src_clean = unquote(copy_src.lstrip("/"))
                    sb, sk = src_clean.split("/", 1)
                    with parent._lock:
                        parent.api_counts["copy_object"] += 1
                        src_obj = parent.objects.get(sb, {}).get(sk)
                        if src_obj is None:
                            self._xml_error(404, "NoSuchKey", sk)
                            return
                        new_obj = {
                            "data": src_obj["data"],
                            "etag": src_obj["etag"],
                            "mtime": time.time(),
                        }
                        parent.objects.setdefault(bucket, {})[key] = new_obj
                    xml = f'<CopyObjectResult><ETag>"{new_obj["etag"]}"</ETag></CopyObjectResult>'.encode("utf-8")
                    self._send(200, xml, {"Content-Type": "application/xml"})
                    return

                etag = hashlib.md5(body).hexdigest()
                with parent._lock:
                    parent.api_counts["put"] += 1
                    parent.objects.setdefault(bucket, {})[key] = {
                        "data": body,
                        "etag": etag,
                        "mtime": time.time(),
                    }
                self._send(200, b"", {"ETag": f'"{etag}"'})

            def do_POST(self):
                body = self._read_body()
                fault = self._pop_fault()
                if fault is not None:
                    self._send(fault[0], b"fault", fault[1])
                    return
                bucket, key, query = self._split_bucket_key()
                if not key and "delete" in query:
                    root = ET.fromstring(body)
                    keys_to_del = [el.text or "" for el in root.findall(".//Object/Key")]
                    with parent._lock:
                        parent.api_counts["batch_delete"] += 1
                        bdict = parent.objects.get(bucket, {})
                        for k in keys_to_del:
                            bdict.pop(k, None)
                    self._send(200, b'<?xml version="1.0" encoding="UTF-8"?><DeleteResult></DeleteResult>',
                               {"Content-Type": "application/xml"})
                    return
                if "uploads" in query:
                    with parent._lock:
                        parent.api_counts["create_multipart"] += 1
                        parent._seq += 1
                        uid = f"mp-{parent._seq}"
                        parent.uploads[uid] = {"bucket": bucket, "key": key, "parts": {}}
                    xml = f"<InitiateMultipartUploadResult><UploadId>{uid}</UploadId></InitiateMultipartUploadResult>".encode("utf-8")
                    self._send(200, xml, {"Content-Type": "application/xml"})
                    return
                if "uploadId" in query:
                    uid = query["uploadId"][0]
                    root = ET.fromstring(body)
                    requested = [int(el.text) for el in root.findall(".//Part/PartNumber")]
                    with parent._lock:
                        parent.api_counts["complete_multipart"] += 1
                        up = parent.uploads.pop(uid, None)
                        if up is None:
                            self._xml_error(404, "NoSuchUpload", uid)
                            return
                        assembled = bytearray()
                        md5_raw = bytearray()
                        for num in requested:
                            pdata, petag = up["parts"][num]
                            assembled.extend(pdata)
                            md5_raw.extend(bytes.fromhex(petag))
                        final_etag = f"{hashlib.md5(bytes(md5_raw)).hexdigest()}-{len(requested)}"
                        parent.objects.setdefault(up["bucket"], {})[up["key"]] = {
                            "data": bytes(assembled),
                            "etag": final_etag,
                            "mtime": time.time(),
                        }
                    xml = f'<CompleteMultipartUploadResult><ETag>"{final_etag}"</ETag></CompleteMultipartUploadResult>'.encode("utf-8")
                    self._send(200, xml, {"Content-Type": "application/xml"})
                    return
                self._xml_error(400, "InvalidRequest", self.path)

            def do_DELETE(self):
                self._read_body()
                fault = self._pop_fault()
                if fault is not None:
                    self._send(fault[0], b"fault", fault[1])
                    return
                bucket, key, query = self._split_bucket_key()
                if "uploadId" in query:
                    with parent._lock:
                        parent.api_counts["abort_multipart"] += 1
                        parent.uploads.pop(query["uploadId"][0], None)
                    self._send(204, b"")
                    return
                with parent._lock:
                    parent.api_counts["delete"] += 1
                    parent.objects.get(bucket, {}).pop(key, None)
                self._send(204, b"")

        self.server = CountingThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread is not None:
            self.thread.join(timeout=3)
            self.thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()


# ---------------------------------------------------------------------------
# 3. Full-Content Loopback Aliyun Drive OpenAPI Server
# ---------------------------------------------------------------------------

class LoopbackAliyunServer:
    """Full-content Aliyun OpenAPI HTTP/1.1 loopback server (real bytes + SHA1)."""

    def __init__(self, drive_ids=("drv-src", "drv-dst-a", "drv-dst-b"), *, allow_rapid=True, emit_cookies=True):
        self._lock = threading.Lock()
        self.allow_rapid = allow_rapid
        self.emit_cookies = emit_cookies
        self.drives = {}
        self.items_by_id = {}
        self.children = {}
        self.blobs = {}          # (did, fid) -> bytes
        self.blobs_by_sha1 = {}  # sha1_upper -> bytes
        self.uploads = {}
        self._seq = 0
        self.api_counts = defaultdict(int)
        self.fault_queue = []
        self.drop_get_once_after = None
        self.server = None
        self.thread = None
        self.port = None
        for did in drive_ids:
            self._init_drive(did)

    def _init_drive(self, did):
        self.drives[did] = "root"
        self.children[(did, "root")] = []
        self.items_by_id[(did, "root")] = {
            "drive_id": did,
            "file_id": "root",
            "parent_file_id": "root",
            "name": "root",
            "type": "folder",
            "size": 0,
            "updated_at": _iso_utc(time.time()),
        }

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    @property
    def tcp_connections(self):
        return self.server.tcp_connections if self.server else 0

    def _ensure_folder_locked(self, did, rel_parts):
        cur = "root"
        for part in rel_parts:
            kids = self.children[(did, cur)]
            found = next((k for k in kids if k["name"] == part and k["type"] == "folder"), None)
            if found is not None:
                cur = found["file_id"]
            else:
                self._seq += 1
                fid = f"dir-{self._seq}"
                item = {
                    "drive_id": did,
                    "file_id": fid,
                    "parent_file_id": cur,
                    "name": part,
                    "type": "folder",
                    "size": 0,
                    "created_at": _iso_utc(time.time()),
                    "updated_at": _iso_utc(time.time()),
                }
                self.items_by_id[(did, fid)] = item
                self.children[(did, fid)] = []
                kids.append(item)
                cur = fid
        return cur

    def put_file(self, did, rel_path, data):
        raw = bytes(data)
        parts = [p for p in rel_path.strip("/").split("/") if p]
        with self._lock:
            parent_id = self._ensure_folder_locked(did, parts[:-1])
            name = parts[-1]
            kids = self.children[(did, parent_id)]
            for old in list(kids):
                if old["name"] == name:
                    kids.remove(old)
                    self.items_by_id.pop((did, old["file_id"]), None)
                    self.blobs.pop((did, old["file_id"]), None)
            self._seq += 1
            fid = f"file-{self._seq}"
            sha1 = hashlib.sha1(raw).hexdigest().upper()
            item = {
                "drive_id": did,
                "file_id": fid,
                "parent_file_id": parent_id,
                "name": name,
                "type": "file",
                "size": len(raw),
                "content_hash": sha1,
                "content_hash_name": "sha1",
                "crc64_hash": str(self._seq),
                "created_at": _iso_utc(time.time()),
                "updated_at": _iso_utc(time.time()),
            }
            self.items_by_id[(did, fid)] = item
            self.blobs[(did, fid)] = raw
            self.blobs_by_sha1[sha1] = raw
            kids.append(item)
            return fid

    def tree_snapshot(self, did, subdir=""):
        out = {}
        with self._lock:
            start_id = "root"
            for part in [p for p in subdir.strip("/").split("/") if p]:
                found = next((k for k in self.children.get((did, start_id), []) if k["name"] == part and k["type"] == "folder"), None)
                if found is None:
                    return out
                start_id = found["file_id"]

            def walk(fid, prefix):
                for item in self.children.get((did, fid), []):
                    rel = f"{prefix}/{item['name']}" if prefix else item["name"]
                    if item["type"] == "folder":
                        walk(item["file_id"], rel)
                    else:
                        out[rel] = self.blobs.get((did, item["file_id"]), b"")

            walk(start_id, "")
        return out

    def start(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _send_json(self, payload, status=200):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if parent.emit_cookies:
                    self.send_header("Set-Cookie", f"acw_tc={time.monotonic_ns()}; Path=/")
                self.end_headers()
                self.wfile.write(body)

            def _read_body(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return b""
                buf = bytearray()
                while len(buf) < length:
                    chunk = self.rfile.read(min(65536, length - len(buf)))
                    if not chunk:
                        break
                    buf.extend(chunk)
                return bytes(buf)

            def _pop_fault(self):
                with parent._lock:
                    return parent.fault_queue.pop(0) if parent.fault_queue else None

            def do_GET(self):
                parsed = urlsplit(self.path)
                if parsed.path.startswith("/download/"):
                    parts = parsed.path.strip("/").split("/")
                    if len(parts) == 3:
                        did, fid = parts[1], parts[2]
                        with parent._lock:
                            parent.api_counts["download"] += 1
                            raw = parent.blobs.get((did, fid))
                            drop_after = parent.drop_get_once_after
                            if raw is not None and drop_after is not None:
                                parent.drop_get_once_after = None
                        if raw is None:
                            self._send_json({"code": "NotFound.File"}, 404)
                            return
                        rng = self.headers.get("Range")
                        if rng and rng.startswith("bytes="):
                            s, e = rng[6:].split("-", 1)
                            start = int(s) if s else 0
                            end = int(e) if e else len(raw) - 1
                            end = min(end, len(raw) - 1)
                            chunk = raw[start:end + 1]
                            self.send_response(206)
                            self.send_header("Content-Range", f"bytes {start}-{end}/{len(raw)}")
                            self.send_header("Content-Length", str(len(chunk)))
                            if parent.emit_cookies:
                                self.send_header("Set-Cookie", f"oss_dl={time.monotonic_ns()}; Path=/")
                            self.end_headers()
                            self.wfile.write(chunk)
                            return
                        if drop_after is not None and drop_after < len(raw):
                            self.send_response(200)
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw[:drop_after])
                            self.wfile.flush()
                            self.close_connection = True
                            return
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                self._send_json({"code": "NotFound"}, 404)

            def do_PUT(self):
                body = self._read_body()
                parts = urlsplit(self.path).path.strip("/").split("/")
                with parent._lock:
                    parent.api_counts["put_part"] += 1
                    if len(parts) >= 3 and parts[0] == "upload":
                        up = parent.uploads.get(parts[1])
                        if up is not None:
                            up["parts"][int(parts[2])] = body
                self.send_response(200)
                self.send_header("Content-Length", "0")
                if parent.emit_cookies:
                    self.send_header("Set-Cookie", f"oss_put={time.monotonic_ns()}; Path=/")
                self.end_headers()

            def do_POST(self):
                raw = self._read_body()
                fault = self._pop_fault()
                if fault is not None:
                    self._send_json({"code": "TooManyRequests", "message": "injected fault"}, fault[0])
                    return
                data = json.loads(raw.decode("utf-8")) if raw else {}
                path = urlsplit(self.path).path
                did = data.get("drive_id") or next(iter(parent.drives))

                if path == "/adrive/v1.0/user/getDriveInfo":
                    with parent._lock:
                        parent.api_counts["getDriveInfo"] += 1
                    self._send_json({"default_drive_id": did, "resource_drive_id": did})
                    return

                if path == "/adrive/v1.0/openFile/list":
                    pid = data["parent_file_id"]
                    limit = int(data.get("limit") or 200)
                    offset = int(data.get("marker") or 0)
                    with parent._lock:
                        parent.api_counts["list"] += 1
                        kids = parent.children.get((did, pid))
                        if kids is None:
                            self._send_json({"code": "NotFound.ParentFile", "message": "not found"}, 404)
                            return
                        page = [dict(x) for x in kids[offset:offset + limit]]
                        nxt = str(offset + limit) if offset + limit < len(kids) else ""
                    self._send_json({"items": page, "next_marker": nxt})
                    return

                if path == "/adrive/v1.0/openFile/search":
                    query = data.get("query", "")
                    parts = query.split("'")
                    pid = parts[1] if len(parts) > 3 else "root"
                    name = parts[3] if len(parts) > 3 else ""
                    with parent._lock:
                        parent.api_counts["search"] += 1
                        items = [dict(x) for x in parent.children.get((did, pid), []) if x["name"] == name]
                    self._send_json({"items": items, "next_marker": ""})
                    return

                if path == "/adrive/v1.0/openFile/getDownloadUrl":
                    fid = data["file_id"]
                    with parent._lock:
                        parent.api_counts["getDownloadUrl"] += 1
                        item = parent.items_by_id.get((did, fid))
                        if item is None:
                            self._send_json({"code": "NotFound.File", "message": "missing"}, 404)
                            return
                        url = f"{parent.url}/download/{did}/{fid}"
                    self._send_json({"url": url, "expiration": "2099-01-01T00:00:00Z", "size": item["size"]})
                    return

                if path == "/adrive/v1.0/openFile/create":
                    pid = data["parent_file_id"]
                    name = data["name"]
                    ftype = data.get("type", "file")
                    check_mode = data.get("check_name_mode", "ignore")
                    size = int(data.get("size") or 0)
                    with parent._lock:
                        parent.api_counts["create"] += 1
                        kids = parent.children.get((did, pid))
                        if kids is None:
                            self._send_json({"code": "NotFound.ParentFile", "message": "missing parent"}, 404)
                            return
                        existing = [x for x in kids if x["name"] == name]
                        if ftype == "folder":
                            if existing:
                                self._send_json({"file_id": existing[0]["file_id"], "exist": True})
                                return
                            parent._seq += 1
                            fid = f"dir-{parent._seq}"
                            item = {
                                "drive_id": did,
                                "file_id": fid,
                                "parent_file_id": pid,
                                "name": name,
                                "type": "folder",
                                "size": 0,
                                "created_at": _iso_utc(time.time()),
                                "updated_at": _iso_utc(time.time()),
                            }
                            parent.items_by_id[(did, fid)] = item
                            parent.children[(did, fid)] = []
                            kids.append(item)
                            self._send_json({"file_id": fid, "exist": False})
                            return
                        if check_mode == "refuse" and existing:
                            self._send_json({"file_id": existing[0]["file_id"], "exist": True})
                            return
                        req_hash = str(data.get("content_hash") or "").upper()
                        if parent.allow_rapid and req_hash and data.get("proof_code") and req_hash in parent.blobs_by_sha1:
                            blob = parent.blobs_by_sha1[req_hash]
                            if len(blob) == size:
                                parent.api_counts["rapid_upload"] += 1
                                parent._seq += 1
                                fid = f"file-{parent._seq}"
                                item = {
                                    "drive_id": did,
                                    "file_id": fid,
                                    "parent_file_id": pid,
                                    "name": name,
                                    "type": "file",
                                    "size": size,
                                    "content_hash": req_hash,
                                    "content_hash_name": "sha1",
                                    "crc64_hash": str(parent._seq),
                                    "created_at": _iso_utc(time.time()),
                                    "updated_at": _iso_utc(time.time()),
                                }
                                parent.items_by_id[(did, fid)] = item
                                parent.blobs[(did, fid)] = blob
                                kids.append(item)
                                self._send_json({"file_id": fid, "rapid_upload": True, "exist": False})
                                return
                        parent._seq += 1
                        fid = f"file-{parent._seq}"
                        uid = f"up-{parent._seq}"
                        part_list = data.get("part_info_list") or [{"part_number": 1}]
                        parent.uploads[fid] = {
                            "drive_id": did,
                            "parent_id": pid,
                            "name": name,
                            "size": size,
                            "upload_id": uid,
                            "parts": {},
                        }
                        resp_parts = [
                            {"part_number": p["part_number"], "upload_url": f"{parent.url}/upload/{fid}/{p['part_number']}"}
                            for p in part_list
                        ]
                    self._send_json({
                        "file_id": fid,
                        "upload_id": uid,
                        "rapid_upload": False,
                        "exist": False,
                        "part_info_list": resp_parts,
                    })
                    return

                if path == "/adrive/v1.0/openFile/complete":
                    fid = data["file_id"]
                    with parent._lock:
                        parent.api_counts["complete"] += 1
                        up = parent.uploads.pop(fid, None)
                        if up is None:
                            self._send_json({"code": "NotFound.File", "message": "no upload"}, 404)
                            return
                        blob = b"".join(up["parts"][k] for k in sorted(up["parts"]))
                        sha1 = hashlib.sha1(blob).hexdigest().upper()
                        item = {
                            "drive_id": up["drive_id"],
                            "file_id": fid,
                            "parent_file_id": up["parent_id"],
                            "name": up["name"],
                            "type": "file",
                            "size": len(blob),
                            "content_hash": sha1,
                            "content_hash_name": "sha1",
                            "crc64_hash": fid,
                            "created_at": _iso_utc(time.time()),
                            "updated_at": _iso_utc(time.time()),
                        }
                        parent.items_by_id[(up["drive_id"], fid)] = item
                        parent.blobs[(up["drive_id"], fid)] = blob
                        parent.blobs_by_sha1[sha1] = blob
                        parent.children[(up["drive_id"], up["parent_id"])].append(item)
                    self._send_json({"file_id": fid, "name": up["name"], "size": len(blob)})
                    return

                if path == "/adrive/v1.0/openFile/update":
                    fid = data["file_id"]
                    new_name = data["name"]
                    with parent._lock:
                        parent.api_counts["update"] += 1
                        item = parent.items_by_id.get((did, fid))
                        if item is None:
                            self._send_json({"code": "NotFound.File"}, 404)
                            return
                        item["name"] = new_name
                        item["updated_at"] = _iso_utc(time.time())
                    self._send_json(dict(item))
                    return

                if path in ("/adrive/v1.0/openFile/recyclebin/trash", "/adrive/v1.0/openFile/delete"):
                    fid = data["file_id"]
                    with parent._lock:
                        parent.api_counts["delete"] += 1
                        item = parent.items_by_id.pop((did, fid), None)
                        parent.blobs.pop((did, fid), None)
                        if item is not None:
                            kids = parent.children.get((did, item["parent_file_id"]))
                            if kids is not None:
                                parent.children[(did, item["parent_file_id"])] = [x for x in kids if x["file_id"] != fid]
                    self._send_json({"file_id": fid})
                    return

                self._send_json({"code": "NotFound", "message": path}, 404)

        self.server = CountingThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread is not None:
            self.thread.join(timeout=3)
            self.thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()


# ---------------------------------------------------------------------------
# 4. Enhanced Loopback OpenList / AList Server (records refresh, supports faults)
# ---------------------------------------------------------------------------

class LoopbackOpenListServer:
    """In-memory HTTP/1.1 OpenList/AList loopback server for end-to-end tests."""

    def __init__(self, *, async_copy=True, copy_delay=0.002, emit_cookies=True):
        self._lock = threading.Lock()
        self.dirs = {"/": [], "/src": [], "/local-src": [], "/dst-a": [], "/dst-b": []}
        self.dirs["/"] = [
            {"name": "src", "is_dir": True, "size": 0, "modified": "2026-01-01T00:00:00Z", "hash_info": None},
            {"name": "local-src", "is_dir": True, "size": 0, "modified": "2026-01-01T00:00:00Z", "hash_info": None},
            {"name": "dst-a", "is_dir": True, "size": 0, "modified": "2026-01-01T00:00:00Z", "hash_info": None},
            {"name": "dst-b", "is_dir": True, "size": 0, "modified": "2026-01-01T00:00:00Z", "hash_info": None},
        ]
        self.blobs = {}  # full_path -> bytes
        self.async_copy = async_copy
        self.copy_delay = copy_delay
        self.emit_cookies = emit_cookies
        self.tasks = {}
        self.task_seq = 0
        self.list_calls = []  # (path, refresh, page, per_page, ts)
        self.task_events = []  # (action, tid, filename)
        self.uncancelled_orphans = 0
        self.api_counts = defaultdict(int)
        # Map filename -> mode: "fail" (don't copy & error), "fail_after_land" (copy to dst AND report error)
        self.fail_files = {}
        self.fail_dirs = set()  # dst_dir prefixes that fail copy
        # Map filename -> "500" | "404" for /api/admin/task/copy/info
        self.fail_info_files = {}
        # Map filename -> "500" | "404" for /api/admin/task/copy/cancel
        self.fail_cancel_files = {}
        # Set of filenames whose first /api/admin/task/copy/delete returns 500
        self.fail_delete_once_files = set()
        self.server = None
        self.thread = None
        self.port = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    @property
    def tcp_connections(self):
        return self.server.tcp_connections if self.server else 0

    @staticmethod
    def _norm(path):
        p = str(path or "/").replace("\\", "/")
        if not p.startswith("/"):
            p = "/" + p
        p = posixpath.normpath(p)
        return "/" if p in ("", ".") else p

    def _mkdir_locked(self, path):
        p = self._norm(path)
        if p == "/":
            return
        cur = ""
        for part in p.strip("/").split("/"):
            parent_p = cur or "/"
            cur = cur + "/" + part
            self.dirs.setdefault(cur, [])
            parent_list = self.dirs.setdefault(parent_p, [])
            if not any(e["name"] == part for e in parent_list):
                parent_list.append({
                    "name": part,
                    "is_dir": True,
                    "size": 0,
                    "modified": _iso_utc(time.time()),
                    "hash_info": None,
                })

    def put_file(self, full_path, data):
        p = self._norm(full_path)
        raw = bytes(data)
        parent_p, name = posixpath.split(p)
        sha1 = hashlib.sha1(raw).hexdigest()
        with self._lock:
            self._mkdir_locked(parent_p)
            entries = self.dirs[parent_p]
            entries[:] = [e for e in entries if e["name"] != name]
            entries.append({
                "name": name,
                "is_dir": False,
                "size": len(raw),
                "modified": _iso_utc(time.time()),
                "hash_info": {"sha1": sha1},
            })
            self.blobs[p] = raw

    def remove_path(self, full_path):
        p = self._norm(full_path)
        parent_p, name = posixpath.split(p)
        with self._lock:
            if parent_p in self.dirs:
                self.dirs[parent_p] = [e for e in self.dirs[parent_p] if e["name"] != name]
            prefix = p.rstrip("/") + "/"
            for k in list(self.dirs):
                if k == p or k.startswith(prefix):
                    del self.dirs[k]
            for k in list(self.blobs):
                if k == p or k.startswith(prefix):
                    del self.blobs[k]

    def tree_snapshot(self, root_path):
        r = self._norm(root_path).rstrip("/")
        prefix = r + "/"
        out = {}
        with self._lock:
            for k, v in sorted(self.blobs.items()):
                if k.startswith(prefix):
                    out[k[len(prefix):]] = v
        return out

    def start(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _send_json(self, payload, status=200):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if parent.emit_cookies:
                    self.send_header("Set-Cookie", f"ol_sid={time.monotonic_ns()}; Path=/")
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                return json.loads(raw.decode("utf-8")) if raw else {}

            def do_GET(self):
                parsed = urlsplit(self.path)
                if parsed.path == "/api/me":
                    self._send_json({"code": 200, "message": "ok", "data": {"username": "admin"}})
                elif parsed.path == "/api/admin/storage/list":
                    self._send_json({
                        "code": 200,
                        "message": "ok",
                        "data": {
                            "content": [
                                {"mount_path": "/src", "driver": "webdav"},
                                {"mount_path": "/local-src", "driver": "local"},
                                {"mount_path": "/dst-a", "driver": "webdav"},
                                {"mount_path": "/dst-b", "driver": "webdav"},
                            ]
                        },
                    })
                else:
                    self._send_json({"code": 404, "message": "not found", "data": None})

            def do_POST(self):
                parsed = urlsplit(self.path)
                query = parse_qs(parsed.query)
                data = self._read_json()

                if parsed.path == "/api/fs/list":
                    p = parent._norm(data.get("path", "/"))
                    page = int(data.get("page", 1))
                    per_page = int(data.get("per_page", 200))
                    refresh = bool(data.get("refresh", False))
                    with parent._lock:
                        parent.api_counts["list"] += 1
                        parent.list_calls.append((p, refresh, page, per_page, time.monotonic()))
                        entries = parent.dirs.get(p)
                        if entries is None:
                            self._send_json({"code": 500, "message": "object not found", "data": None})
                            return
                        total = len(entries)
                        start = (page - 1) * per_page
                        chunk = [dict(x) for x in entries[start:start + per_page]]
                    self._send_json({"code": 200, "message": "ok", "data": {"content": chunk, "total": total}})
                    return

                if parsed.path == "/api/fs/get":
                    p = parent._norm(data.get("path", "/"))
                    parent_p, name = posixpath.split(p)
                    with parent._lock:
                        parent.api_counts["get"] += 1
                        found = next((dict(x) for x in parent.dirs.get(parent_p, []) if x["name"] == name), None)
                    if found is None:
                        self._send_json({"code": 500, "message": "object not found", "data": None})
                    else:
                        self._send_json({"code": 200, "message": "ok", "data": found})
                    return

                if parsed.path == "/api/fs/mkdir":
                    with parent._lock:
                        parent.api_counts["mkdir"] += 1
                        parent._mkdir_locked(data.get("path", "/"))
                    self._send_json({"code": 200, "message": "ok", "data": None})
                    return

                if parsed.path == "/api/fs/remove":
                    dir_p = parent._norm(data.get("dir", "/"))
                    names = data.get("names", [])
                    for n in names:
                        parent.remove_path(posixpath.join(dir_p, n))
                    with parent._lock:
                        parent.api_counts["remove"] += 1
                    self._send_json({"code": 200, "message": "ok", "data": None})
                    return

                if parsed.path == "/api/fs/copy":
                    src_p = parent._norm(data["src_dir"])
                    dst_p = parent._norm(data["dst_dir"])
                    names = data["names"]
                    tasks_out = []
                    now = time.monotonic()
                    with parent._lock:
                        parent.api_counts["copy"] += 1
                        src_entries = {e["name"]: e for e in parent.dirs.get(src_p, [])}
                        parent._mkdir_locked(dst_p)
                        dst_entries = parent.dirs[dst_p]
                        for name in names:
                            src_full = posixpath.join(src_p, name)
                            dst_full = posixpath.join(dst_p, name)
                            dir_failed = any(dst_p == d or dst_p.startswith(d.rstrip("/") + "/") for d in parent.fail_dirs)
                            mode = "fail" if dir_failed else parent.fail_files.get(name)
                            info_fault = parent.fail_info_files.get(name)
                            cancel_fault = parent.fail_cancel_files.get(name)
                            should_land = mode != "fail" and info_fault is None
                            should_error = mode in ("fail", "fail_after_land")
                            if should_land and name in src_entries:
                                dst_entries[:] = [e for e in dst_entries if e["name"] != name]
                                dst_entries.append(dict(src_entries[name]))
                                if src_full in parent.blobs:
                                    parent.blobs[dst_full] = parent.blobs[src_full]
                            if parent.async_copy:
                                parent.task_seq += 1
                                tid = f"ol-t-{parent.task_seq}"
                                parent.tasks[tid] = {
                                    "id": tid,
                                    "name": name,
                                    "done_at": now + parent.copy_delay,
                                    "failed": should_error,
                                    "info_fault": info_fault,
                                    "cancel_fault": cancel_fault,
                                    "delete_fail_once": name in parent.fail_delete_once_files,
                                    "cancel_attempted": False,
                                    "cancelled": False,
                                }
                                tasks_out.append({"id": tid})
                            elif should_error:
                                self._send_json({"code": 500, "message": f"simulated copy failure for {name}", "data": None})
                                return
                    if not parent.async_copy and parent.copy_delay:
                        time.sleep(parent.copy_delay)
                    self._send_json({"code": 200, "message": "ok", "data": {"tasks": tasks_out}})
                    return

                if parsed.path == "/api/admin/task/copy/info":
                    tid = (query.get("tid") or [""])[0]
                    with parent._lock:
                        parent.api_counts["task_info"] += 1
                        t = parent.tasks.get(tid)
                        if t is not None:
                            parent.task_events.append(("info", tid, t["name"]))
                            info_fault = t.get("info_fault")
                            if info_fault == "500":
                                self._send_json({"code": 500, "message": "simulated taskInfo 500", "data": None})
                                return
                            if info_fault == "404":
                                parent.tasks.pop(tid, None)
                                self._send_json({"code": 404, "message": "404 task not found", "data": None})
                                return
                    if t is None:
                        self._send_json({"code": 404, "message": "404 task not found", "data": None})
                        return
                    if t["cancelled"]:
                        self._send_json({"code": 200, "message": "ok", "data": {"id": tid, "state": 4, "progress": 0.0, "error": "cancelled"}})
                        return
                    if time.monotonic() >= t["done_at"]:
                        self._send_json({
                            "code": 200,
                            "message": "ok",
                            "data": {
                                "id": tid,
                                "state": 7 if t["failed"] else 2,
                                "progress": 100.0,
                                "error": "simulated async error" if t["failed"] else "",
                            },
                        })
                        return
                    self._send_json({"code": 200, "message": "ok", "data": {"id": tid, "state": 1, "progress": 50.0, "error": ""}})
                    return

                if parsed.path == "/api/admin/task/copy/cancel":
                    tid = (query.get("tid") or [""])[0]
                    with parent._lock:
                        parent.api_counts["task_cancel"] += 1
                        t = parent.tasks.get(tid)
                        name = t["name"] if t is not None else ""
                        parent.task_events.append(("cancel", tid, name))
                        if t is None:
                            self._send_json({"code": 404, "message": "404 task not found", "data": None})
                            return
                        t["cancel_attempted"] = True
                        cancel_fault = t.get("cancel_fault")
                        if cancel_fault == "500":
                            self._send_json({"code": 500, "message": "simulated cancel 500", "data": None})
                            return
                        if cancel_fault == "404":
                            parent.tasks.pop(tid, None)
                            self._send_json({"code": 404, "message": "404 task not found", "data": None})
                            return
                        t["cancelled"] = True
                    self._send_json({"code": 200, "message": "ok", "data": None})
                    return

                if parsed.path == "/api/admin/task/copy/delete":
                    tid = (query.get("tid") or [""])[0]
                    with parent._lock:
                        parent.api_counts["task_delete"] += 1
                        t = parent.tasks.get(tid)
                        name = t["name"] if t is not None else ""
                        parent.task_events.append(("delete", tid, name))
                        if t is not None and t.get("delete_fail_once"):
                            t["delete_fail_once"] = False
                            self._send_json({"code": 500, "message": "simulated transient delete 500", "data": None})
                            return
                        if t is not None and t.get("info_fault") == "500" and not t.get("cancel_attempted"):
                            parent.uncancelled_orphans += 1
                        parent.tasks.pop(tid, None)
                    self._send_json({"code": 200, "message": "ok", "data": None})
                    return

                self._send_json({"code": 404, "message": "not found", "data": None})

        self.server = CountingThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread is not None:
            self.thread.join(timeout=3)
            self.thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()


# ---------------------------------------------------------------------------
# 5. Thread-safe Hierarchical Protocol Peers (FTP / SFTP / SMB)
# ---------------------------------------------------------------------------

class TreeFtpPeer:
    """Thread-safe hierarchical in-memory FTP peer implementing MLSD/MLST/RETR/STOR."""

    def __init__(self, initial_dirs=("/",)):
        self._lock = threading.RLock()
        self._dirs = set()
        self._files = {}  # full_path -> {"data": bytes, "unique": str, "modify": str}
        self._seq = 0
        for d in initial_dirs:
            self.mkdir_tree(d)

    @staticmethod
    def _norm(path):
        p = posixpath.normpath("/" + str(path or "/").lstrip("/"))
        return "/" if p in ("", ".") else p

    def mkdir_tree(self, path):
        p = self._norm(path)
        with self._lock:
            self._dirs.add("/")
            cur = ""
            for part in p.strip("/").split("/"):
                if part:
                    cur += "/" + part
                    self._dirs.add(cur)

    def put_file(self, path, data):
        p = self._norm(path)
        raw = bytes(data)
        with self._lock:
            self.mkdir_tree(posixpath.dirname(p))
            self._seq += 1
            self._files[p] = {
                "data": raw,
                "unique": f"u{self._seq}",
                "modify": f"2026010100{(self._seq // 60) % 60:02d}{self._seq % 60:02d}",
            }

    def tree_snapshot(self, root="/"):
        r = self._norm(root).rstrip("/")
        prefix = (r + "/") if r else "/"
        out = {}
        with self._lock:
            for k, v in sorted(self._files.items()):
                if r == "":
                    out[k.lstrip("/")] = v["data"]
                elif k.startswith(prefix):
                    out[k[len(prefix):]] = v["data"]
        return out

    # -- ftplib interface --------------------------------------------------

    def mlsd(self, path):
        p = self._norm(path)
        with self._lock:
            if p not in self._dirs:
                raise ftplib.error_perm(f"550 {p}: No such file or directory")
            rows = []
            prefix = "/" if p == "/" else p + "/"
            for d in sorted(self._dirs):
                if d != p and d.startswith(prefix):
                    rest = d[len(prefix):]
                    if "/" not in rest:
                        rows.append((rest, {"type": "dir"}))
            for f, meta in sorted(self._files.items()):
                if f.startswith(prefix):
                    rest = f[len(prefix):]
                    if "/" not in rest:
                        rows.append((
                            rest,
                            {
                                "type": "file",
                                "size": str(len(meta["data"])),
                                "modify": meta["modify"],
                                "unique": meta["unique"],
                            },
                        ))
            return rows

    def sendcmd(self, cmd):
        if cmd.startswith("MLST "):
            p = self._norm(cmd[5:].strip())
            with self._lock:
                if p in self._dirs:
                    return f"250-Listing\n type=dir; {p}\n250 End"
                if p in self._files:
                    meta = self._files[p]
                    return f"250-Listing\n type=file;size={len(meta['data'])};modify={meta['modify']};unique={meta['unique']}; {p}\n250 End"
                raise ftplib.error_perm(f"550 {p}: No such file or directory")
        raise ftplib.error_perm("502 command not implemented")

    def voidcmd(self, cmd):
        return "200 OK"

    def size(self, path):
        p = self._norm(path)
        with self._lock:
            if p not in self._files:
                raise ftplib.error_perm(f"550 {p}: No such file")
            return len(self._files[p]["data"])

    def mkd(self, path):
        p = self._norm(path)
        with self._lock:
            parent = posixpath.dirname(p) or "/"
            if parent not in self._dirs:
                raise ftplib.error_perm("550 parent missing")
            if p in self._files or p in self._dirs:
                raise ftplib.error_perm("550 already exists")
            self._dirs.add(p)
            return p

    def delete(self, path):
        p = self._norm(path)
        with self._lock:
            if p not in self._files:
                raise ftplib.error_perm(f"550 {p}: No such file")
            del self._files[p]

    def rmd(self, path):
        p = self._norm(path)
        with self._lock:
            if p not in self._dirs:
                raise ftplib.error_perm("550 no such dir")
            prefix = p.rstrip("/") + "/"
            if any(d.startswith(prefix) for d in self._dirs) or any(f.startswith(prefix) for f in self._files):
                raise ftplib.error_perm("550 directory not empty")
            self._dirs.discard(p)

    def retrbinary(self, cmd, callback, blocksize=8192):
        p = self._norm(cmd.split(" ", 1)[1])
        with self._lock:
            if p not in self._files:
                raise ftplib.error_perm("550 not found")
            data = self._files[p]["data"]
        for i in range(0, len(data), blocksize):
            callback(data[i:i + blocksize])
        return "226 Transfer complete"

    def storbinary(self, cmd, fp, blocksize=8192, callback=None):
        p = self._norm(cmd.split(" ", 1)[1])
        buf = bytearray()
        while True:
            chunk = fp.read(blocksize)
            if not chunk:
                break
            buf.extend(chunk)
            if callback:
                callback(chunk)
        with self._lock:
            parent = posixpath.dirname(p) or "/"
            if parent not in self._dirs:
                raise ftplib.error_perm("550 parent missing")
            self._seq += 1
            self._files[p] = {
                "data": bytes(buf),
                "unique": f"u{self._seq}",
                "modify": f"2026010100{(self._seq // 60) % 60:02d}{self._seq % 60:02d}",
            }
        return "226 Transfer complete"

    def rename(self, src, dst):
        s, d = self._norm(src), self._norm(dst)
        with self._lock:
            if s not in self._files:
                raise ftplib.error_perm("550 source missing")
            if d in self._dirs:
                raise ftplib.error_perm("550 target is dir")
            self._files[d] = self._files.pop(s)
        return "250 Rename successful"

    def quit(self):
        return "221 Goodbye"

    def close(self):
        pass


class _SftpFileHandle:
    def __init__(self, peer, path, mode):
        self._peer = peer
        self._path = path
        self._mode = mode
        if "r" in mode:
            self._buf = io.BytesIO(peer._read_bytes(path))
        else:
            self._buf = io.BytesIO()
        self._closed = False

    def set_pipelined(self, flag=True):
        pass

    def read(self, size=-1):
        return self._buf.read(size)

    def write(self, data):
        return self._buf.write(data)

    def close(self):
        if not self._closed:
            self._closed = True
            if "w" in self._mode:
                self._peer._commit_bytes(self._path, self._buf.getvalue())

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.close()
        else:
            self._closed = True


class TreeSftpPeer:
    """Thread-safe hierarchical in-memory SFTP peer matching Paramiko SFTPClient."""

    def __init__(self, initial_dirs=("/",)):
        self._lock = threading.RLock()
        self._dirs = set()
        self._files = {}  # full_path -> {"data": bytes, "mtime": float}
        self._seq = 0
        for d in initial_dirs:
            self.mkdir_tree(d)

    @staticmethod
    def _norm(path):
        p = posixpath.normpath("/" + str(path or "/").lstrip("/"))
        return "/" if p in ("", ".") else p

    def mkdir_tree(self, path):
        p = self._norm(path)
        with self._lock:
            self._dirs.add("/")
            cur = ""
            for part in p.strip("/").split("/"):
                if part:
                    cur += "/" + part
                    self._dirs.add(cur)

    def put_file(self, path, data):
        p = self._norm(path)
        with self._lock:
            self.mkdir_tree(posixpath.dirname(p))
            self._seq += 1
            self._files[p] = {"data": bytes(data), "mtime": 1700000000.0 + self._seq}

    def tree_snapshot(self, root="/"):
        r = self._norm(root).rstrip("/")
        prefix = (r + "/") if r else "/"
        out = {}
        with self._lock:
            for k, v in sorted(self._files.items()):
                if r == "":
                    out[k.lstrip("/")] = v["data"]
                elif k.startswith(prefix):
                    out[k[len(prefix):]] = v["data"]
        return out

    def _read_bytes(self, path):
        p = self._norm(path)
        with self._lock:
            if p not in self._files:
                raise FileNotFoundError(errno.ENOENT, "no such file", p)
            return self._files[p]["data"]

    def _commit_bytes(self, path, data):
        p = self._norm(path)
        with self._lock:
            self._seq += 1
            self._files[p] = {"data": bytes(data), "mtime": 1700000000.0 + self._seq}

    # -- Paramiko SFTPClient interface -------------------------------------

    def normalize(self, path):
        return self._norm(path)

    def lstat(self, path):
        p = self._norm(path)
        with self._lock:
            if p in self._dirs:
                return SimpleNamespace(filename=posixpath.basename(p) or "/", st_mode=stat.S_IFDIR | 0o755, st_size=0, st_mtime=1700000000.0)
            if p in self._files:
                meta = self._files[p]
                return SimpleNamespace(filename=posixpath.basename(p), st_mode=stat.S_IFREG | 0o644, st_size=len(meta["data"]), st_mtime=meta["mtime"])
            raise FileNotFoundError(errno.ENOENT, "no such file", p)

    def listdir_attr(self, path):
        p = self._norm(path)
        with self._lock:
            if p not in self._dirs:
                raise FileNotFoundError(errno.ENOENT, "no such dir", p)
            rows = []
            prefix = "/" if p == "/" else p + "/"
            for d in sorted(self._dirs):
                if d != p and d.startswith(prefix):
                    rest = d[len(prefix):]
                    if "/" not in rest:
                        rows.append(SimpleNamespace(filename=rest, st_mode=stat.S_IFDIR | 0o755, st_size=0, st_mtime=1700000000.0))
            for f, meta in sorted(self._files.items()):
                if f.startswith(prefix):
                    rest = f[len(prefix):]
                    if "/" not in rest:
                        rows.append(SimpleNamespace(filename=rest, st_mode=stat.S_IFREG | 0o644, st_size=len(meta["data"]), st_mtime=meta["mtime"]))
            return rows

    def mkdir(self, path):
        p = self._norm(path)
        with self._lock:
            parent = posixpath.dirname(p) or "/"
            if parent not in self._dirs:
                raise FileNotFoundError(errno.ENOENT, "missing parent", parent)
            if p in self._dirs or p in self._files:
                raise FileExistsError(errno.EEXIST, "exists", p)
            self._dirs.add(p)

    def open(self, path, mode="rb"):
        p = self._norm(path)
        with self._lock:
            if "x" in mode and (p in self._files or p in self._dirs):
                raise FileExistsError(errno.EEXIST, "exists", p)
            if "r" in mode and p not in self._files:
                raise FileNotFoundError(errno.ENOENT, "missing", p)
        return _SftpFileHandle(self, p, mode)

    def posix_rename(self, src, dst):
        s, d = self._norm(src), self._norm(dst)
        with self._lock:
            if s not in self._files:
                raise FileNotFoundError(errno.ENOENT, "missing", s)
            if d in self._dirs:
                raise IsADirectoryError(errno.EISDIR, "is dir", d)
            self._files[d] = self._files.pop(s)

    def rename(self, src, dst):
        s, d = self._norm(src), self._norm(dst)
        with self._lock:
            if d in self._files or d in self._dirs:
                raise FileExistsError(errno.EEXIST, "exists", d)
            self.posix_rename(s, d)

    def remove(self, path):
        p = self._norm(path)
        with self._lock:
            if p not in self._files:
                raise FileNotFoundError(errno.ENOENT, "missing", p)
            del self._files[p]

    def rmdir(self, path):
        p = self._norm(path)
        with self._lock:
            if p not in self._dirs:
                raise FileNotFoundError(errno.ENOENT, "missing", p)
            prefix = p.rstrip("/") + "/"
            if any(d.startswith(prefix) for d in self._dirs) or any(f.startswith(prefix) for f in self._files):
                raise OSError(errno.ENOTEMPTY, "not empty", p)
            self._dirs.discard(p)


class _SmbFileHandle:
    def __init__(self, client, remote, mode):
        self._client = client
        self._remote = remote
        self._mode = mode
        if "r" in mode:
            self._buf = io.BytesIO(client._read_bytes(remote))
        else:
            self._buf = io.BytesIO()
        self._closed = False

    def seek(self, offset, whence=0):
        return self._buf.seek(offset, whence)

    def read(self, size=-1):
        return self._buf.read(size)

    def write(self, data):
        return self._buf.write(data)

    def close(self):
        if not self._closed:
            self._closed = True
            if "w" in self._mode:
                self._client._commit_bytes(self._remote, self._buf.getvalue())

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.close()
        else:
            self._closed = True


class TreeSmbClient:
    """Thread-safe hierarchical in-memory smbclient drop-in (case-insensitive)."""

    def __init__(self, server, share, initial_subdirs=("",)):
        self._lock = threading.RLock()
        self.root = f"\\\\{server}\\{share}"
        self._dirs = {}   # key_lower -> canonical_path
        self._files = {}  # key_lower -> {"path": canonical, "data": bytes, "ino": int, "mtime_ns": int}
        self._seq = 0
        self.path = SimpleNamespace(exists=self._exists)
        self._dirs[self.root.casefold()] = self.root
        for sub in initial_subdirs:
            if sub:
                self.makedirs(ntpath.join(self.root, sub.replace("/", "\\").strip("\\")), exist_ok=True)

    @staticmethod
    def _norm(remote):
        return ntpath.normpath(str(remote).replace("/", "\\")).rstrip("\\")

    def put_file(self, rel_path, data):
        rel = rel_path.replace("/", "\\").strip("\\")
        full = ntpath.join(self.root, rel)
        self.makedirs(ntpath.dirname(full), exist_ok=True)
        self._commit_bytes(full, bytes(data))

    def tree_snapshot(self, subdir=""):
        base = self._norm(ntpath.join(self.root, subdir.replace("/", "\\").strip("\\"))) if subdir else self.root
        base_low = base.casefold() + "\\"
        out = {}
        with self._lock:
            for meta in sorted(self._files.values(), key=lambda m: m["path"]):
                if meta["path"].casefold().startswith(base_low):
                    rel = meta["path"][len(base) + 1:].replace("\\", "/")
                    out[rel] = meta["data"]
        return out

    def _read_bytes(self, remote):
        k = self._norm(remote).casefold()
        with self._lock:
            if k not in self._files:
                raise FileNotFoundError(errno.ENOENT, "missing", remote)
            return self._files[k]["data"]

    def _commit_bytes(self, remote, data):
        p = self._norm(remote)
        k = p.casefold()
        with self._lock:
            self._seq += 1
            self._files[k] = {
                "path": p,
                "data": bytes(data),
                "ino": 1000 + self._seq,
                "mtime_ns": 1700000000_000_000_000 + self._seq * 1_000_000,
            }

    def _exists(self, remote, **kwargs):
        k = self._norm(remote).casefold()
        with self._lock:
            return k in self._files or k in self._dirs

    # -- smbclient API -----------------------------------------------------

    def register_session(self, server, **kwargs):
        cache = kwargs.get("connection_cache")
        conn_key = (server, kwargs.get("port", 445))
        if isinstance(cache, dict) and conn_key in cache:
            conn = cache[conn_key]
        else:
            conn = SimpleNamespace(
                sequence_lock=threading.Lock(),
                sequence_window={"low": 0, "high": 64},
                echo=lambda sid=1, credit_request=64: None,
                disconnect=lambda close=False: None,
            )
            if isinstance(cache, dict):
                cache[conn_key] = conn
        return SimpleNamespace(connection=conn, session_id=1)

    def stat(self, remote, follow_symlinks=False, **kwargs):
        k = self._norm(remote).casefold()
        with self._lock:
            if k in self._dirs:
                return SimpleNamespace(
                    st_mode=stat.S_IFDIR | 0o755,
                    st_size=0,
                    st_file_attributes=0x10,
                    st_ino=1,
                    st_mtime=1700000000.0,
                    st_mtime_ns=1700000000_000_000_000,
                    st_ctime=1700000000.0,
                )
            if k in self._files:
                meta = self._files[k]
                mt = meta["mtime_ns"] / 1_000_000_000.0
                return SimpleNamespace(
                    st_mode=stat.S_IFREG | 0o644,
                    st_size=len(meta["data"]),
                    st_file_attributes=0x20,
                    st_ino=meta["ino"],
                    st_mtime=mt,
                    st_mtime_ns=meta["mtime_ns"],
                    st_ctime=mt,
                )
            raise FileNotFoundError(errno.ENOENT, "missing", remote)

    @contextmanager
    def scandir(self, remote, **kwargs):
        p = self._norm(remote)
        k = p.casefold()
        with self._lock:
            if k not in self._dirs:
                raise FileNotFoundError(errno.ENOENT, "missing dir", remote)
            prefix = k + "\\"
            entries = []
            for dk, dpath in sorted(self._dirs.items()):
                if dk.startswith(prefix):
                    rest = dpath[len(p) + 1:]
                    if "\\" not in rest:
                        entries.append(SimpleNamespace(
                            name=rest,
                            path=dpath,
                            smb_info=SimpleNamespace(file_attributes=0x10),
                            is_dir=lambda follow_symlinks=False: True,
                            is_symlink=lambda: False,
                        ))
            for fk, meta in sorted(self._files.items()):
                if fk.startswith(prefix):
                    rest = meta["path"][len(p) + 1:]
                    if "\\" not in rest:
                        entries.append(SimpleNamespace(
                            name=rest,
                            path=meta["path"],
                            smb_info=SimpleNamespace(file_attributes=0x20),
                            is_dir=lambda follow_symlinks=False: False,
                            is_symlink=lambda: False,
                        ))
        yield entries

    def makedirs(self, remote, exist_ok=False, **kwargs):
        p = self._norm(remote)
        if not p.casefold().startswith(self.root.casefold()):
            raise ValueError(f"outside SMB root: {p}")
        with self._lock:
            if p.casefold() in self._files:
                raise FileExistsError(errno.EEXIST, "file exists", p)
            rel = p[len(self.root):].strip("\\")
            cur = self.root
            for part in rel.split("\\") if rel else []:
                cur = cur + "\\" + part
                ck = cur.casefold()
                if ck in self._files:
                    raise NotADirectoryError(cur)
                self._dirs.setdefault(ck, cur)

    def open_file(self, remote, mode="rb", **kwargs):
        return _SmbFileHandle(self, remote, mode)

    def replace(self, src, dst, **kwargs):
        sk = self._norm(src).casefold()
        dp = self._norm(dst)
        dk = dp.casefold()
        with self._lock:
            if sk not in self._files:
                raise FileNotFoundError(errno.ENOENT, "missing", src)
            if dk in self._dirs:
                raise IsADirectoryError(errno.EISDIR, "is dir", dst)
            meta = self._files.pop(sk)
            meta["path"] = dp
            self._files[dk] = meta

    def remove(self, remote, **kwargs):
        k = self._norm(remote).casefold()
        with self._lock:
            if k not in self._files:
                raise FileNotFoundError(errno.ENOENT, "missing", remote)
            del self._files[k]

    def rmdir(self, remote, **kwargs):
        k = self._norm(remote).casefold()
        with self._lock:
            if k not in self._dirs:
                raise FileNotFoundError(errno.ENOENT, "missing", remote)
            prefix = k + "\\"
            if any(dk.startswith(prefix) for dk in self._dirs) or any(fk.startswith(prefix) for fk in self._files):
                raise OSError(errno.ENOTEMPTY, "not empty", remote)
            del self._dirs[k]


@contextmanager
def patch_protocol_peers(*, ftp_peers=None, sftp_peers=None, smb_clients=None):
    """Route FtpDriver, SftpDriver, and SmbDriver connections to in-memory peers."""
    from service.storage.drivers.ftp import FtpDriver
    from service.storage.drivers.sftp import SftpDriver
    from service.storage.drivers.smb import SmbDriver

    ftp_map = ftp_peers or {}
    sftp_map = sftp_peers or {}
    smb_map = smb_clients or {}

    orig_ftp = FtpDriver._connect
    orig_sftp = SftpDriver._connect
    orig_smb = SmbDriver._client

    @contextmanager
    def fake_ftp_connect(self):
        peer = ftp_map.get((self.host, self.port)) or ftp_map.get(self.host)
        if peer is None:
            with orig_ftp(self) as conn:
                yield conn
        else:
            yield peer

    @contextmanager
    def fake_sftp_connect(self):
        peer = sftp_map.get((self.host, self.port)) or sftp_map.get(self.host)
        if peer is None:
            with orig_sftp(self) as conn:
                yield conn
        else:
            yield peer

    def fake_smb_client(self):
        client = smb_map.get((self.server, self.share)) or smb_map.get(self.server)
        if client is None:
            return orig_smb(self)
        client.register_session(self.server, **self._connection_kwargs())
        return client

    with patch.object(FtpDriver, "_connect", fake_ftp_connect), \
         patch.object(SftpDriver, "_connect", fake_sftp_connect), \
         patch.object(SmbDriver, "_client", fake_smb_client):
        yield
