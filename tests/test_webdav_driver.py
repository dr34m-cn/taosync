"""Unit, protocol, loopback HTTP/HTTPS, and end-to-end sync tests for WebDAV."""

import base64
import datetime
import email.utils
import gzip
import hashlib
import http.server
import io
import json
import os
import posixpath
import re
import shutil
import sqlite3
import ssl
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from common import config, sqlBase, sqlInit
from mapper import storageMapper
from service.engine import engineService
from service.storage import mountConfig, storageService
from service.storage.drivers import webdav as webdav_mod
from service.storage.drivers.base import TransferCancelled, stream_transfer
from service.storage.drivers.crypt import CryptDriver
from service.storage.drivers.local import LocalDriver
from service.storage.drivers.webdav import (
    PROVIDERS,
    WebDavDriver,
    WebDavError,
    _parse_multistatus,
    normalize_root,
    origin_and_base_path,
    resolve_url,
    url_identity,
)
from service.storage.factory import SECRET_FIELDS, createDriver, getDriverTypes
from service.storage.pathIdentity import alias_path, mount_paths_overlap
from service.syncJob import jobLinks, jobService


def _generate_self_signed_cert(temp_dir):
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
            x509.SubjectAlternativeName([x509.IPAddress(webdav_mod.ipaddress.ip_address("127.0.0.1"))]),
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


class LoopbackWebDavServer:
    """Real RFC 4918 HTTP/HTTPS WebDAV server backed by a temp filesystem.

    Supports Basic & Digest authentication, XML dialect switches, reverse-proxy
    prefix stripping, 302 cross-origin download redirects, mid-stream drops,
    rate-limit 429/503 faults, COPY 405/502 failures, non-empty DELETE 409,
    gzip Content-Encoding preservation, and non-Range 200 GET fallback.
    """

    def __init__(
        self,
        root_dir,
        *,
        base_path="/dav",
        auth_mode="basic",  # "none" | "basic" | "digest"
        username="alice",
        password="secret-password",
        use_tls=False,
        xml_dialect="D",  # "D" | "d" | "default"
        full_href=False,
        strip_href_prefix="",
        copy_error_status=None,
        nonempty_delete_409=False,
        ignore_range=False,
        html_mode=False,
        redirect_get_base=None,
        serve_gzip_encoding=False,
    ):
        self.root_dir = Path(root_dir)
        self.base_path = "/" + base_path.strip("/") if base_path.strip("/") else ""
        self.auth_mode = auth_mode
        self.username = username
        self.password = password
        self.use_tls = use_tls
        self.xml_dialect = xml_dialect
        self.full_href = full_href
        self.strip_href_prefix = strip_href_prefix.rstrip("/")
        self.copy_error_status = copy_error_status
        self.nonempty_delete_409 = nonempty_delete_409
        self.ignore_range = ignore_range
        self.html_mode = html_mode
        self.redirect_get_base = redirect_get_base
        self.serve_gzip_encoding = serve_gzip_encoding
        self.realm = "TaoSync-WebDAV"
        self.nonce = "abcdef1234567890"
        self.requests_log = []
        self.fault_queue = []  # list of (status, headers)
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
                    parent.requests_log.append((self.command, self.path, dict(self.headers)))

            def _pop_fault(self):
                with parent._lock:
                    return parent.fault_queue.pop(0) if parent.fault_queue else None

            def _send_simple(self, status, body=b"", headers=None):
                self.send_response(status)
                hdrs = dict(headers or {})
                hdrs.setdefault("Content-Length", str(len(body)))
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.end_headers()
                if body and self.command != "HEAD":
                    self.wfile.write(body)

            def _drain_body(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)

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

            def _href_for(self, posix_url_path, is_dir):
                path = posix_url_path
                if parent.strip_href_prefix and path.startswith(parent.strip_href_prefix):
                    path = path[len(parent.strip_href_prefix):] or "/"
                encoded = _encode_href(path, is_dir=is_dir)
                if parent.full_href:
                    return f"{parent.scheme}://127.0.0.1:{parent.port}{encoded}"
                return encoded

            def _propfind_response_xml(self, url_path, fs_path):
                is_dir = fs_path.is_dir()
                st = fs_path.stat()
                href = self._href_for(url_path, is_dir)
                mod = email.utils.formatdate(st.st_mtime, usegmt=True)
                created = datetime.datetime.fromtimestamp(st.st_ctime, tz=datetime.timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                if is_dir:
                    etag = f'"{int(st.st_mtime_ns)}"'
                else:
                    digest = hashlib.md5(fs_path.read_bytes()).hexdigest()
                    etag = f'"{digest}"'
                p = "" if parent.xml_dialect == "default" else f"{parent.xml_dialect}:"
                rtype = f"<{p}resourcetype><{p}collection/></{p}resourcetype>" if is_dir else f"<{p}resourcetype/>"
                size_xml = "" if is_dir else f"<{p}getcontentlength>{st.st_size}</{p}getcontentlength>"
                return (
                    f"<{p}response>"
                    f"<{p}href>{escape(href)}</{p}href>"
                    f"<{p}propstat>"
                    f"<{p}prop>{rtype}{size_xml}"
                    f"<{p}getlastmodified>{escape(mod)}</{p}getlastmodified>"
                    f"<{p}creationdate>{escape(created)}</{p}creationdate>"
                    f"<{p}getetag>{escape(etag)}</{p}getetag>"
                    f"</{p}prop>"
                    f"<{p}status>HTTP/1.1 200 OK</{p}status>"
                    f"</{p}propstat>"
                    f"<{p}propstat>"
                    f"<{p}prop><{p}displayname/></{p}prop>"
                    f"<{p}status>HTTP/1.1 404 Not Found</{p}status>"
                    f"</{p}propstat>"
                    f"</{p}response>"
                )

            def _before(self):
                self._record()
                fault = self._pop_fault()
                if fault is not None:
                    self._drain_body()
                    self._send_simple(fault[0], b"fault", fault[1])
                    return False
                if parent.html_mode:
                    self._drain_body()
                    self._send_simple(200, b"<html><body>Login</body></html>", {"Content-Type": "text/html"})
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
                    {
                        "DAV": "1, 2",
                        "Allow": "OPTIONS, GET, HEAD, PUT, DELETE, MKCOL, PROPFIND, COPY, MOVE",
                    },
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
                data = fs_path.read_bytes()
                etag = f'"{hashlib.md5(data).hexdigest()}"'
                self._send_simple(200, b"", {"Content-Length": str(len(data)), "ETag": etag})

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
                    self._send_simple(200, b"<html>dir index</html>", {"Content-Type": "text/html"})
                    return
                if parent.redirect_get_base:
                    rel = norm[len(parent.base_path):] if parent.base_path else norm
                    target = parent.redirect_get_base.rstrip("/") + _encode_href(rel)
                    self._send_simple(302, b"", {"Location": target})
                    return

                data = fs_path.read_bytes()
                etag = f'"{hashlib.md5(data).hexdigest()}"'
                extra_headers = {"ETag": etag}
                if parent.serve_gzip_encoding:
                    extra_headers["Content-Encoding"] = "gzip"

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
                    extra_headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
                    self._send_simple(206, sliced, extra_headers)
                    return

                with parent._lock:
                    drop_after = parent.drop_get_once_after
                    if drop_after is not None:
                        parent.drop_get_once_after = None

                if drop_after is not None and drop_after < len(data):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(data[:drop_after])
                    self.wfile.flush()
                    self.close_connection = True
                    return

                self._send_simple(200, data, extra_headers)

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
                        # Incomplete client stream: do NOT publish partial file!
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

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        if self.use_tls:
            self._cert_dir = tempfile.TemporaryDirectory()
            cert_file, key_file = _generate_self_signed_cert(self._cert_dir.name)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
            self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()
        return self

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread is not None:
            self.thread.join(timeout=5)
            self.thread = None
        if self._cert_dir is not None:
            self._cert_dir.cleanup()
            self._cert_dir = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *args):
        self.close()


@contextmanager
def _redirect_target_server(root_dir):
    """Separate-origin HTTP file server recording whether Authorization leaked."""
    seen_auth = []
    root = Path(root_dir)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            seen_auth.append(self.headers.get("Authorization"))
            rel = unquote(urlsplit(self.path).path).lstrip("/")
            file_path = root / rel
            if not file_path.is_file():
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen_auth
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class WebDavUrlAndConfigTests(unittest.TestCase):
    def test_resolve_url_normalizes_valid_urls_and_rejects_malformed(self):
        self.assertEqual(
            resolve_url("https://DAV.JIANGUOYUN.COM:443/dav/"),
            ("https", "dav.jianguoyun.com", "/dav", "https://dav.jianguoyun.com/dav"),
        )
        self.assertEqual(
            resolve_url("http://192.168.1.10:80/"),
            ("http", "192.168.1.10", "", "http://192.168.1.10"),
        )
        self.assertEqual(
            resolve_url("http://nas:5005/remote.php/dav/files/alice/"),
            ("http", "nas:5005", "/remote.php/dav/files/alice", "http://nas:5005/remote.php/dav/files/alice"),
        )
        self.assertEqual(
            resolve_url("http://[::1]:8080/my%20space/%E4%B8%AD%E6%96%87/"),
            ("http", "[::1]:8080", "/my space/中文", "http://[::1]:8080/my%20space/%E4%B8%AD%E6%96%87"),
        )

        invalid = [
            "",
            "dav.example.com/dav",
            "ftp://dav.example.com/dav",
            "https://user:pass@dav.example.com/dav",
            "https://dav.example.com/dav?a=1",
            "https://dav.example.com/dav#frag",
            "https://dav.example.com/dav/../secret",
            "https://dav.example.com/dav/./x",
            "https://dav.example.com/dav/a%2fb",
            "https://dav.example.com/dav/a%5cb",
            "https://dav.example.com/dav\\sub",
            "https://dav.example.com/dav\nheader",
            "https://dav.example.com:99999/dav",
            "https://bad host/dav",
        ]
        for bad in invalid:
            with self.subTest(url=bad), self.assertRaises(ValueError):
                resolve_url(bad)

    def test_driver_init_validates_fields_and_normalizes_config(self):
        driver = WebDavDriver({
            "provider": "nextcloud",
            "url": "https://cloud.example.com:443/remote.php/dav/files/alice/",
            "root_path": "backup\\2026/",
            "username": " alice ",
            "password": "pw",
            "verify_tls": False,
            "timeout": 45,
        })
        self.addCleanup(driver.close)
        self.assertEqual(driver.config, {
            "provider": "nextcloud",
            "url": "https://cloud.example.com/remote.php/dav/files/alice",
            "root_path": "/backup/2026",
            "username": "alice",
            "password": "pw",
            "verify_tls": False,
            "timeout": 45,
        })

        for bad in (
            {"url": "https://dav.example.com", "provider": "invalid"},
            {"url": "not-a-url"},
            {"url": "https://dav.example.com", "root_path": "/../escape"},
            {"url": "https://dav.example.com", "username": "bad\nuser"},
            {"url": "https://dav.example.com", "password": "bad\x00pw"},
            {"url": "https://dav.example.com", "timeout": 0},
            {"url": "https://dav.example.com", "timeout": 999},
            {"url": "https://dav.example.com", "timeout": "abc"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                WebDavDriver(bad)

        self.assertEqual(url_identity({"url": "https://Example.COM:443/dav/"}), "https://example.com/dav")
        self.assertEqual(origin_and_base_path({"url": "https://Example.COM:443/dav/"}), ("https://example.com", "/dav"))
        self.assertEqual(normalize_root("\\a\\b/"), "/a/b")
        self.assertIn("jianguoyun", PROVIDERS)


class WebDavXmlParsingTests(unittest.TestCase):
    def test_parses_multiple_namespaces_propstats_and_encoded_unicode(self):
        xml = b"""<?xml version="1.0" encoding="utf-8"?>
        <D:multistatus xmlns:D="DAV:" xmlns:oc="http://owncloud.org/ns">
          <D:response>
            <D:href>https://dav.example.com/dav/dir/</D:href>
            <D:propstat>
              <D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop>
              <D:status>HTTP/1.1 200 OK</D:status>
            </D:propstat>
          </D:response>
          <D:response>
            <D:href>/dav/dir/%E6%8A%A5%E5%91%8A%20%231%20%2B%20100%25.pdf</D:href>
            <D:propstat>
              <D:prop>
                <D:resourcetype/>
                <D:getcontentlength>4096</D:getcontentlength>
                <D:getlastmodified>Mon, 30 Nov 2026 08:00:00 GMT</D:getlastmodified>
                <D:creationdate>2026-11-30T07:00:00Z</D:creationdate>
                <D:getetag>W/"abc-123"</D:getetag>
              </D:prop>
              <D:status>HTTP/1.1 200 OK</D:status>
            </D:propstat>
            <D:propstat>
              <D:prop><D:getcontentlength>99999</D:getcontentlength></D:prop>
              <D:status>HTTP/1.1 404 Not Found</D:status>
            </D:propstat>
          </D:response>
        </D:multistatus>"""
        items = _parse_multistatus(xml)
        self.assertEqual(len(items), 2)
        self.assertTrue(items[0]["is_dir"])
        self.assertEqual(items[0]["path"], "/dav/dir")
        self.assertFalse(items[1]["is_dir"])
        self.assertEqual(items[1]["path"], "/dav/dir/报告 #1 + 100%.pdf")
        self.assertEqual(items[1]["size"], 4096)
        self.assertEqual(items[1]["etag"], "abc-123")
        self.assertIsNotNone(items[1]["modified_at"])
        self.assertIsNotNone(items[1]["created_at"])

    def test_rejects_xxe_doctype_and_non_multistatus(self):
        for payload in (
            b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><d:multistatus xmlns:d="DAV:"/>',
            b"<html/>",
            b"",
        ):
            with self.subTest(payload=payload[:20]), self.assertRaises(ValueError):
                _parse_multistatus(payload)


class WebDavLoopbackProtocolTests(unittest.TestCase):
    def test_basic_auth_full_crud_unicode_special_chars_and_copy(self):
        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(srv_dir, base_path="/dav") as srv:
            driver = WebDavDriver({
                "url": srv.url + "/",
                "username": "alice",
                "password": "secret-password",
            })
            self.addCleanup(driver.close)

            probe = driver.probe()
            self.assertEqual(probe["rootPath"], "/")
            self.assertEqual(probe["url"], srv.url)

            # Nested mkdir + idempotency + file conflict
            driver.mkdir("/工作资料/2026 预算")
            driver.mkdir("/工作资料/2026 预算")
            self.assertEqual(driver.entry_kind("/工作资料/2026 预算"), "dir")
            self.assertIsNone(driver.entry_kind("/missing"))

            special_name = "报告 #1 + 100% (终版).pdf"
            payload = hashlib.shake_256(b"webdav-payload").digest(256 * 1024 + 37)
            progress = []
            driver.upload(f"/工作资料/2026 预算/{special_name}", io.BytesIO(payload), len(payload), progress.append)
            self.assertEqual(progress[-1], 1.0)
            self.assertTrue(any(0 < p < 1 for p in progress))

            # Empty file & unknown-size upload
            driver.upload("/empty.txt", io.BytesIO(b""), 0)
            unknown_payload = b"unknown-length-body" * 1024
            driver.upload("/unknown.bin", io.BytesIO(unknown_payload), None)

            # Listing & metadata
            listing = driver.list("/工作资料/2026 预算", details=True)
            self.assertEqual(len(listing), 1)
            self.assertEqual(listing[0]["name"], special_name)
            self.assertEqual(listing[0]["size"], len(payload))
            self.assertTrue(listing[0]["fingerprint"])
            self.assertIsNotNone(listing[0]["modified_at"])

            meta = driver.file_metadata(f"/工作资料/2026 预算/{special_name}")
            self.assertEqual(meta["size"], len(payload))
            self.assertEqual(meta["fingerprint"], listing[0]["fingerprint"])

            with self.assertRaises(NotADirectoryError):
                driver.mkdir("/empty.txt")
            with self.assertRaises(NotADirectoryError):
                driver.list("/empty.txt")
            with self.assertRaises(IsADirectoryError):
                driver.file_metadata("/工作资料")
            with self.assertRaises(IsADirectoryError):
                driver.download("/工作资料", io.BytesIO())
            with self.assertRaises(IsADirectoryError):
                driver.upload("/工作资料", io.BytesIO(b"x"), 1)

            # Download + read_range
            out = io.BytesIO()
            dl_progress = []
            driver.download(f"/工作资料/2026 预算/{special_name}", out, dl_progress.append)
            self.assertEqual(out.getvalue(), payload)
            self.assertEqual(dl_progress[-1], 1.0)
            self.assertEqual(driver.read_range(f"/工作资料/2026 预算/{special_name}", 1234, 5678), payload[1234:1234 + 5678])

            out_unknown = io.BytesIO()
            driver.download("/unknown.bin", out_unknown)
            self.assertEqual(out_unknown.getvalue(), unknown_payload)

            # Server-side COPY
            driver.copy(f"/工作资料/2026 预算/{special_name}", "/copied/clone.pdf", size=len(payload))
            self.assertEqual((Path(srv_dir) / "copied" / "clone.pdf").read_bytes(), payload)
            self.assertTrue(any(method == "COPY" for method, _, _ in srv.requests_log))

            # Delete file, recursive dir, missing file
            driver.delete("/empty.txt")
            self.assertIsNone(driver.entry_kind("/empty.txt"))
            driver.delete("/工作资料")
            self.assertIsNone(driver.entry_kind("/工作资料"))
            with self.assertRaises(FileNotFoundError):
                driver.delete("/does-not-exist")

    def test_digest_auth_auto_negotiation_and_cold_start_streaming_upload(self):
        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
            srv_dir, base_path="/dav", auth_mode="digest", username="bob", password="digest-secret"
        ) as srv:
            # Cold-start streaming PUT (no prior probe/list!) must negotiate Digest & prime nonce.
            driver = WebDavDriver({"url": srv.url, "username": "bob", "password": "digest-secret"})
            self.addCleanup(driver.close)

            payload = hashlib.shake_256(b"digest-stream").digest(128 * 1024 + 19)
            driver.upload("/first.bin", io.BytesIO(payload), len(payload))
            self.assertEqual((Path(srv_dir) / "first.bin").read_bytes(), payload)

            # Subsequent operations reuse Digest auth cleanly.
            self.assertEqual(driver.probe()["rootPath"], "/")
            out = io.BytesIO()
            driver.download("/first.bin", out)
            self.assertEqual(out.getvalue(), payload)
            driver.delete("/first.bin")
            self.assertEqual(driver.list("/"), [])

    def test_anonymous_webdav_and_xml_dialects_and_reverse_proxy_prefix(self):
        for dialect, full_href, strip_prefix in (
            ("d", False, ""),
            ("default", True, ""),
            ("D", False, "/proxy"),
        ):
            with self.subTest(dialect=dialect, full_href=full_href, strip_prefix=strip_prefix):
                with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
                    srv_dir,
                    base_path="/proxy/dav" if strip_prefix else "/dav",
                    auth_mode="none",
                    xml_dialect=dialect,
                    full_href=full_href,
                    strip_href_prefix=strip_prefix,
                ) as srv:
                    (Path(srv_dir) / "sub").mkdir()
                    (Path(srv_dir) / "sub" / "hello.txt").write_bytes(b"hi")
                    driver = WebDavDriver({"url": srv.url})
                    self.addCleanup(driver.close)
                    self.assertEqual([e["name"] for e in driver.list("/")], ["sub"])
                    self.assertEqual([e["name"] for e in driver.list("/sub")], ["hello.txt"])

    def test_self_signed_https_verify_tls_flag(self):
        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
            srv_dir, base_path="/dav", use_tls=True
        ) as srv:
            strict = WebDavDriver({
                "url": srv.url,
                "username": "alice",
                "password": "secret-password",
                "verify_tls": True,
            })
            self.addCleanup(strict.close)
            with patch.object(webdav_mod, "_lang", return_value="en"):
                with self.assertRaises(WebDavError) as caught:
                    strict.probe()
                self.assertIn("self-signed", str(caught.exception).lower())

            relaxed = WebDavDriver({
                "url": srv.url,
                "username": "alice",
                "password": "secret-password",
                "verify_tls": False,
            })
            self.addCleanup(relaxed.close)
            self.assertEqual(relaxed.probe()["rootPath"], "/")
            relaxed.upload("/tls.bin", io.BytesIO(b"encrypted-wire"), 14)
            out = io.BytesIO()
            relaxed.download("/tls.bin", out)
            self.assertEqual(out.getvalue(), b"encrypted-wire")

    def test_cross_origin_302_download_strips_authorization_header(self):
        with tempfile.TemporaryDirectory() as srv_dir, _redirect_target_server(srv_dir) as (cdn_url, seen_auth):
            (Path(srv_dir) / "video.bin").write_bytes(b"cdn-stream-content")
            with LoopbackWebDavServer(srv_dir, base_path="/dav", redirect_get_base=cdn_url) as srv:
                driver = WebDavDriver({
                    "url": srv.url,
                    "username": "alice",
                    "password": "secret-password",
                })
                self.addCleanup(driver.close)
                out = io.BytesIO()
                driver.download("/video.bin", out)
                self.assertEqual(out.getvalue(), b"cdn-stream-content")
                self.assertEqual(seen_auth, [None])

    def test_resumable_download_gzip_raw_bytes_and_non_range_read_range(self):
        raw_gz = gzip.compress(b"do not decompress me on download!") * 64
        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
            srv_dir, base_path="/dav", serve_gzip_encoding=True
        ) as srv:
            (Path(srv_dir) / "archive.gz").write_bytes(raw_gz)
            srv.drop_get_once_after = len(raw_gz) // 3
            driver = WebDavDriver({"url": srv.url, "username": "alice", "password": "secret-password"})
            self.addCleanup(driver.close)

            with patch.object(WebDavDriver, "_pause"):
                out = io.BytesIO()
                driver.download("/archive.gz", out)
            self.assertEqual(out.getvalue(), raw_gz)

        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
            srv_dir, base_path="/dav", ignore_range=True
        ) as srv:
            (Path(srv_dir) / "blob.bin").write_bytes(b"0123456789abcdef")
            driver = WebDavDriver({"url": srv.url, "username": "alice", "password": "secret-password"})
            self.addCleanup(driver.close)
            self.assertEqual(driver.read_range("/blob.bin", 4, 6), b"456789")

    def test_copy_fallback_recursive_delete_fallback_and_retry_429_503(self):
        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
            srv_dir, base_path="/dav", copy_error_status=502, nonempty_delete_409=True
        ) as srv:
            driver = WebDavDriver({"url": srv.url, "username": "alice", "password": "secret-password"})
            self.addCleanup(driver.close)
            driver.upload("/dir/a.txt", io.BytesIO(b"hello-fallback"), 14)

            # COPY returns 502 (reverse proxy scheme mismatch) -> falls back to stream_transfer
            driver.copy("/dir/a.txt", "/dir/b.txt", size=14)
            self.assertEqual((Path(srv_dir) / "dir" / "b.txt").read_bytes(), b"hello-fallback")

            # DELETE returns 409 on non-empty dir -> falls back to recursive delete
            driver.delete("/dir")
            self.assertFalse((Path(srv_dir) / "dir").exists())

            # Retry on 429 (with Retry-After) and 503
            srv.fault_queue.extend([(429, {"Retry-After": "0"}), (503, {})])
            with patch.object(WebDavDriver, "_pause") as pause:
                self.assertEqual(driver.list("/"), [])
            self.assertEqual(pause.call_count, 2)

    def test_recursive_delete_clears_known_dirs_for_subsequent_streaming_upload(self):
        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
            srv_dir, base_path="/dav", nonempty_delete_409=True
        ) as srv:
            driver = WebDavDriver({"url": srv.url, "username": "alice", "password": "secret-password"})
            self.addCleanup(driver.close)
            driver.upload("/recreate/old.txt", io.BytesIO(b"old-data"), 8)
            self.assertTrue(driver._is_known_dir("/recreate"))

            driver.delete("/recreate")
            self.assertFalse((Path(srv_dir) / "recreate").exists())
            self.assertFalse(driver._is_known_dir("/recreate"))

            # Subsequent non-retryable streaming upload must recreate /recreate cleanly.
            driver.upload("/recreate/new.txt", io.BytesIO(b"new-stream-data"), 15)
            self.assertEqual((Path(srv_dir) / "recreate" / "new.txt").read_bytes(), b"new-stream-data")

    def test_digest_streaming_auth_propagates_cancel_and_reuses_thread_nonce(self):
        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
            srv_dir, base_path="/dav", auth_mode="digest", username="bob", password="digest-secret"
        ) as srv:
            driver = WebDavDriver({"url": srv.url, "username": "bob", "password": "digest-secret"})
            self.addCleanup(driver.close)

            # Cancelled event must never be swallowed by _prepare_streaming_auth.
            cancelled = threading.Event()
            cancelled.set()
            with self.assertRaises(TransferCancelled):
                driver._prepare_streaming_auth(cancel=cancelled)

            # Same worker thread primes Digest nonce once via OPTIONS, then reuses it across uploads.
            driver.upload("/f0.bin", io.BytesIO(b"body-0"), 6)
            options_after_first = sum(1 for m, _, _ in srv.requests_log if m == "OPTIONS")
            self.assertGreater(options_after_first, 0)
            for idx in (1, 2):
                driver.upload(f"/f{idx}.bin", io.BytesIO(f"body-{idx}".encode()), 6)
            options_after_third = sum(1 for m, _, _ in srv.requests_log if m == "OPTIONS")
            self.assertEqual(options_after_third, options_after_first)

            # A brand-new worker thread shares the negotiated Digest challenge &
            # monotonic nc without sending any extra OPTIONS probes.
            err = []
            worker_options = []

            def other_thread():
                try:
                    driver.upload("/from_worker2_a.bin", io.BytesIO(b"worker2a"), 8)
                    worker_options.append(sum(1 for m, _, _ in srv.requests_log if m == "OPTIONS"))
                    driver.upload("/from_worker2_b.bin", io.BytesIO(b"worker2b"), 8)
                    worker_options.append(sum(1 for m, _, _ in srv.requests_log if m == "OPTIONS"))
                except BaseException as exc:
                    err.append(exc)

            t = threading.Thread(target=other_thread)
            t.start()
            t.join(timeout=5)
            self.assertEqual(err, [])
            self.assertEqual(worker_options, [options_after_third, options_after_third])
            self.assertEqual((Path(srv_dir) / "from_worker2_a.bin").read_bytes(), b"worker2a")
            self.assertEqual((Path(srv_dir) / "from_worker2_b.bin").read_bytes(), b"worker2b")

            # Verify non-seekable streaming PUT does NOT replay an exhausted body on 401
            # and clears the stale shared nonce cleanly.
            srv.nonce = "rotated-nonce-9999"
            class _OneShotStream:
                def __init__(self, data):
                    self._buf = io.BytesIO(data)
                def read(self, n=-1):
                    return self._buf.read(n)
            put_before = sum(1 for m, _, _ in srv.requests_log if m == "PUT")
            with self.assertRaises(WebDavError) as caught_401:
                driver.upload("/stale_put.bin", _OneShotStream(b"12345678"), 8)
            self.assertEqual(caught_401.exception.status, 401)
            put_after = sum(1 for m, _, _ in srv.requests_log if m == "PUT")
            self.assertEqual(put_after - put_before, 1)
            self.assertFalse(driver._digest_nonce_ready())
            # Next upload re-primes the rotated nonce and succeeds cleanly.
            driver.upload("/after_rotate.bin", _OneShotStream(b"recovered"), 9)
            self.assertEqual((Path(srv_dir) / "after_rotate.bin").read_bytes(), b"recovered")

    def test_propfind_streaming_rejects_large_non_207_without_buffering_and_honors_cancel(self):
        driver = WebDavDriver({"url": "https://dav.example.test/dav"})
        self.addCleanup(driver.close)

        class _UnreadHugeRaw:
            def __init__(self):
                self.read_calls = 0
                self.decode_content = False

            def read(self, amt=-1):
                self.read_calls += 1
                raise AssertionError("must not read huge non-207 body")

        class _FakeResp:
            status_code = 200
            reason = "OK"
            headers = {"Content-Length": str(500 * 1024 * 1024)}
            _content_consumed = False

            def __init__(self):
                self.raw = _UnreadHugeRaw()
                self.closed = False

            def close(self):
                self.closed = True

        fake = _FakeResp()
        with patch.object(driver, "_request", return_value=fake):
            with self.assertRaises(WebDavError) as caught:
                driver._propfind("/", depth=0)
        self.assertEqual(caught.exception.status, 200)
        self.assertEqual(fake.raw.read_calls, 0)
        self.assertTrue(fake.closed)

        # Split-chunk DOCTYPE rejection & mid-stream cancellation in streaming XML parser.
        class _ChunkedStream:
            def __init__(self, chunks):
                self._chunks = list(chunks)

            def read(self, size=-1):
                return self._chunks.pop(0) if self._chunks else b""

        with self.assertRaises(ValueError):
            _parse_multistatus(_ChunkedStream([b"<?xml version='1.0'?><!DOC", b"TYPE x><d:multistatus xmlns:d='DAV:'/>"]))

        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(TransferCancelled):
            _parse_multistatus(b'<d:multistatus xmlns:d="DAV:"/>', cancel=cancel)

    def test_copy_recovers_stale_known_dirs_409_cancels_early_and_falls_back_on_proxy_codes(self):
        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
            srv_dir, base_path="/dav"
        ) as srv:
            driver = WebDavDriver({"url": srv.url, "username": "alice", "password": "secret-password"})
            self.addCleanup(driver.close)
            driver.upload("/src.txt", io.BytesIO(b"copy-body"), 9)

            # Cancel must win even when src == dst.
            cancelled = threading.Event()
            cancelled.set()
            with self.assertRaises(TransferCancelled):
                driver.copy("/src.txt", "/src.txt", cancel=cancelled)

            # Stale _known_dirs entry: directory vanished externally -> 409 triggers recreate + retry.
            driver.mkdir("/gone")
            self.assertTrue(driver._is_known_dir("/gone"))
            shutil.rmtree(Path(srv_dir) / "gone")
            driver.copy("/src.txt", "/gone/cloned.txt", size=9)
            self.assertEqual((Path(srv_dir) / "gone" / "cloned.txt").read_bytes(), b"copy-body")

        for proxy_status in (400, 403, 412, 500):
            with self.subTest(proxy_status=proxy_status):
                with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(
                    srv_dir, base_path="/dav", copy_error_status=proxy_status
                ) as srv:
                    driver = WebDavDriver({"url": srv.url, "username": "alice", "password": "secret-password"})
                    self.addCleanup(driver.close)
                    driver.upload("/a.txt", io.BytesIO(b"proxy-fallback"), 14)
                    driver.copy("/a.txt", "/b.txt", size=14)
                    self.assertEqual((Path(srv_dir) / "b.txt").read_bytes(), b"proxy-fallback")

    def test_pause_instant_cancel_wake_adapter_blocksize_and_download_edge_guards(self):
        # _pause wakes immediately via cancel.wait() instead of waiting out the full backoff.
        cancel = threading.Event()
        timer = threading.Timer(0.05, cancel.set)
        timer.start()
        t0 = time.monotonic()
        try:
            with self.assertRaises(TransferCancelled):
                WebDavDriver._pause(4, cancel)  # full backoff would be 4.0s
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - t0, 1.0)

        # Adapter uses 256 KiB transfer blocksize.
        driver = WebDavDriver({"url": "https://dav.example.test/dav", "verify_tls": False})
        self.addCleanup(driver.close)
        session = driver._session()
        adapter = session.get_adapter("https://dav.example.test/dav")
        self.assertEqual(adapter.poolmanager.connection_pool_kw.get("blocksize"), webdav_mod.TRANSFER_BLOCKSIZE)

        # Malformed or negative Content-Length on download raises IOError.
        for bad_len in ("not-a-number", "-5"):
            class _BadLenResp:
                status_code = 200
                headers = {"Content-Length": bad_len}

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

            with patch.object(driver, "_request", return_value=_BadLenResp()):
                with self.assertRaises(IOError):
                    driver.download("/x.bin", io.BytesIO())

        # Download progress is throttled for tiny chunks while always ending at 1.0.
        tiny_chunks = [b"a" * 4096 for _ in range(64)]  # 256 KiB in 64 tiny chunks

        class _TinyChunkResp:
            status_code = 200
            headers = {"Content-Length": str(256 * 1024)}
            raw = None

            def iter_content(self, _size):
                return iter(tiny_chunks)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        progress_hits = []
        out = io.BytesIO()
        with patch.object(driver, "_request", return_value=_TinyChunkResp()):
            driver.download("/tiny.bin", out, progress=progress_hits.append)
        self.assertEqual(len(out.getvalue()), 256 * 1024)
        self.assertEqual(progress_hits[-1], 1.0)
        self.assertLess(len(progress_hits), 15)

        # Unknown-size upload verifies stream EOF/completion even if _put returns early.
        with patch.object(driver, "_put", return_value=None):
            with self.assertRaises(IOError):
                driver.upload("/unknown.bin", io.BytesIO(b"hello"), None)

    def test_upload_stream_validation_and_cancellation_prevent_corrupt_commit(self):
        with tempfile.TemporaryDirectory() as srv_dir, LoopbackWebDavServer(srv_dir, base_path="/dav") as srv:
            driver = WebDavDriver({"url": srv.url, "username": "alice", "password": "secret-password"})
            self.addCleanup(driver.close)

            # Truncated stream must fail without committing
            with self.assertRaises(IOError):
                driver.upload("/short.bin", io.BytesIO(b"abc"), 10)
            self.assertFalse((Path(srv_dir) / "short.bin").exists())

            # Oversized stream must fail at EOF check BEFORE final bytes commit
            with self.assertRaises(IOError):
                driver.upload("/oversized.bin", io.BytesIO(b"abcdefghij"), 5)
            self.assertFalse((Path(srv_dir) / "oversized.bin").exists())

            # Cancelled upload must raise TransferCancelled without committing
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(TransferCancelled):
                driver.upload("/cancelled.bin", io.BytesIO(b"data"), 4, cancel=cancel)
            self.assertFalse((Path(srv_dir) / "cancelled.bin").exists())

    def test_localized_probe_diagnostics(self):
        with tempfile.TemporaryDirectory() as srv_dir:
            with LoopbackWebDavServer(srv_dir, base_path="/dav") as srv:
                bad_auth = WebDavDriver({"url": srv.url, "username": "alice", "password": "wrong"})
                self.addCleanup(bad_auth.close)
                with patch.object(webdav_mod, "_lang", return_value="zh_CN"):
                    with self.assertRaises(WebDavError) as caught:
                        bad_auth.probe()
                    self.assertIn("认证失败", str(caught.exception))

                missing_root = WebDavDriver({
                    "url": srv.url,
                    "root_path": "/nonexistent",
                    "username": "alice",
                    "password": "secret-password",
                })
                self.addCleanup(missing_root.close)
                with patch.object(webdav_mod, "_lang", return_value="en"):
                    with self.assertRaises(WebDavError) as caught:
                        missing_root.probe()
                    self.assertIn("root path does not exist", str(caught.exception).lower())

                (Path(srv_dir) / "plain.txt").write_bytes(b"hello")
                file_root = WebDavDriver({
                    "url": srv.url,
                    "root_path": "/plain.txt",
                    "username": "alice",
                    "password": "secret-password",
                })
                self.addCleanup(file_root.close)
                with self.assertRaises(ValueError):
                    file_root.probe()

            with LoopbackWebDavServer(srv_dir, base_path="/dav", html_mode=True) as html_srv:
                driver = WebDavDriver({"url": html_srv.url})
                self.addCleanup(driver.close)
                with patch.object(webdav_mod, "_lang", return_value="en"):
                    with self.assertRaises(WebDavError) as caught:
                        driver.probe()
                    self.assertIn("valid webdav response", str(caught.exception).lower())


class WebDavServiceAndSyncIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.object(
                config,
                "sysConfig",
                {
                    "db": {"dbname": str(self.temp / "taosync.db")},
                    "server": {
                        "password": "fixture",
                        "passwdStr": "synthetic install secret",
                        "timeout": 0,
                        "anonymous_stats": False,
                        "source_full_scan_days": 15,
                    },
                },
            )
        )
        self.enterContext(
            patch.multiple(engineService, clientList={}, engineLocks={}, copyLimiters={})
        )
        self.enterContext(patch.object(jobService, "jobClientList", {}))
        self.enterContext(patch("service.syncJob.taskService.syncStats.report"))
        self.addCleanup(self._cleanup_jobs)
        sqlInit.init_sql()
        self.engine_id = sqlBase.fetch_first_val("select id from alist_list where systemKey='taosync'")

    def _cleanup_jobs(self):
        jobLinks.cancelSchedule()
        for client in list(jobService.jobClientList.values()):
            client.stopJob(remove=True)
            deadline = time.monotonic() + 10
            while client.runLock.locked() and time.monotonic() < deadline:
                time.sleep(0.05)
        for client in list(engineService.clientList.values()):
            if hasattr(client, "close"):
                client.close()

    def _run_job(self, src_path, dst_path, method=0, source_mode=0):
        before = set(jobService.jobClientList)
        jobService.addJobClient({
            "enable": 1,
            "remark": "webdav-sync",
            "srcPath": src_path,
            "dstPath": dst_path,
            "alistId": self.engine_id,
            "useCacheT": 0,
            "scanIntervalT": 0,
            "useCacheS": 0,
            "scanIntervalS": 0,
            "method": method,
            "sourceMode": source_mode,
            "interval": None,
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
        job_id = (set(jobService.jobClientList) - before).pop()
        jobService.doJobManual(job_id)
        client = jobService.getJobClientById(job_id)
        deadline = time.monotonic() + 30
        while client.runLock.locked() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(client.runLock.locked(), "job did not finish")
        conn = sqlite3.connect(config.sysConfig["db"]["dbname"])
        conn.row_factory = sqlite3.Row
        try:
            row = dict(conn.execute(
                "select id, status, errMsg from job_task where jobId=? order by id desc limit 1",
                (job_id,),
            ).fetchone())
            items = [dict(r) for r in conn.execute(
                "select fileName, type, status, errMsg from job_task_item where taskId=?",
                (row["id"],),
            ).fetchall()]
        finally:
            conn.close()
        return job_id, row, items

    def test_factory_mount_lifecycle_secret_protection_and_picker(self):
        self.assertIn("webdav", getDriverTypes())
        self.assertEqual(SECRET_FIELDS["webdav"], {"password"})

        dav_dir = self.temp / "dav_root"
        dav_dir.mkdir()
        (dav_dir / "existing").mkdir()
        with LoopbackWebDavServer(dav_dir, base_path="/dav") as srv:
            # Test connection before adding mount
            probe = storageService.testWebDav({
                "engineId": self.engine_id,
                "config": {
                    "provider": "nextcloud",
                    "url": srv.url + "/",
                    "root_path": "/",
                    "username": "alice",
                    "password": "secret-password",
                },
            })
            self.assertEqual(probe["rootPath"], "/")

            # Remote folder picker: browse and create directory in place
            listed = storageService.remoteFolder({
                "engineId": self.engine_id,
                "driverType": "webdav",
                "path": "/",
                "config": {
                    "url": srv.url,
                    "root_path": "/",
                    "username": "alice",
                    "password": "secret-password",
                },
            })
            self.assertEqual(listed, {"directories": [{"name": "existing", "path": "/existing"}]})

            created = storageService.remoteFolder(
                {
                    "engineId": self.engine_id,
                    "driverType": "webdav",
                    "path": "/",
                    "name": "TaoSyncBackup",
                    "config": {
                        "url": srv.url,
                        "root_path": "/",
                        "username": "alice",
                        "password": "secret-password",
                    },
                },
                create=True,
            )
            self.assertEqual(created, {"directory": {"name": "TaoSyncBackup", "path": "/TaoSyncBackup"}})
            self.assertTrue((dav_dir / "TaoSyncBackup").is_dir())

            # Add mount and verify secret masking
            mount_id = storageService.addMount({
                "engineId": self.engine_id,
                "name": "MyDAV",
                "driverType": "webdav",
                "config": {
                    "provider": "nextcloud",
                    "url": srv.url + "/",
                    "root_path": "/TaoSyncBackup",
                    "username": "alice",
                    "password": "secret-password",
                    "verify_tls": True,
                    "timeout": 45,
                },
            })
            public = storageService.getMountList(self.engine_id)[0]
            self.assertEqual(public["config"]["password"], "")
            self.assertTrue(public["secretState"]["password"])
            self.assertEqual(public["config"]["url"], srv.url)

            # Editing root_path or timeout preserves stored password; testWebDav reuses stored password
            storageService.updateMount({
                "id": mount_id,
                "config": {
                    "provider": "nextcloud",
                    "url": srv.url,
                    "root_path": "/existing",
                    "username": "alice",
                    "password": "",
                    "verify_tls": True,
                    "timeout": 90,
                },
            })
            self.assertEqual(storageMapper.getMountById(mount_id)["config"]["password"], "secret-password")
            self.assertEqual(
                storageService.testWebDav({
                    "engineId": self.engine_id,
                    "mountId": mount_id,
                    "config": {
                        "url": srv.url,
                        "root_path": "/existing",
                        "username": "alice",
                        "password": "",
                        "verify_tls": True,
                    },
                })["rootPath"],
                "/existing",
            )

            # Changing URL, username, or downgrading verify_tls MUST NOT reuse stored password
            for changed in (
                {"url": "http://127.0.0.1:9999/dav"},
                {"username": "other"},
                {"verify_tls": False},
            ):
                with self.subTest(changed=changed), self.assertRaises(ValueError):
                    storageService.updateMount({
                        "id": mount_id,
                        "config": {
                            "url": srv.url,
                            "root_path": "/existing",
                            "username": "alice",
                            "password": "",
                            "verify_tls": True,
                            **changed,
                        },
                    })

            # Switching to anonymous (clearing username) clears password instead of leaking it
            storageService.updateMount({
                "id": mount_id,
                "config": {
                    "url": srv.url,
                    "root_path": "/existing",
                    "username": "",
                    "password": "",
                    "verify_tls": True,
                },
            })
            self.assertEqual(storageMapper.getMountById(mount_id)["config"]["password"], "")

    def test_end_to_end_real_sync_full_move_source_mode_same_mount_and_crypt(self):
        local_src = self.temp / "local_src"
        local_restore = self.temp / "local_restore"
        dav_dir = self.temp / "dav_storage"
        for d in (local_src, local_restore, dav_dir):
            d.mkdir()
        (dav_dir / "vault").mkdir()

        # Populate realistic source tree with Chinese names, spaces, special chars, binary & empty files
        (local_src / "相册 2026").mkdir()
        (local_src / "相册 2026" / "风景 #1 + 100%.jpg").write_bytes(hashlib.shake_256(b"photo").digest(150_000))
        (local_src / "empty.txt").write_bytes(b"")
        (local_src / "notes.md").write_text("Hello WebDAV 同步测试!\n", encoding="utf-8")

        with LoopbackWebDavServer(dav_dir, base_path="/dav") as srv:
            storageService.addMount({
                "engineId": self.engine_id,
                "name": "LocalSrc",
                "driverType": "local",
                "config": {"root_path": str(local_src)},
            })
            storageService.addMount({
                "engineId": self.engine_id,
                "name": "LocalRestore",
                "driverType": "local",
                "config": {"root_path": str(local_restore)},
            })
            dav_mount_id = storageService.addMount({
                "engineId": self.engine_id,
                "name": "WebDAV",
                "driverType": "webdav",
                "config": {
                    "url": srv.url,
                    "root_path": "/",
                    "username": "alice",
                    "password": "secret-password",
                },
            })
            storageService.addMount({
                "engineId": self.engine_id,
                "name": "DavVault",
                "driverType": "crypt",
                "config": {
                    "target_mount_id": dav_mount_id,
                    "target_path": "/vault",
                    "encryption_key": "webdav-crypt-passphrase",
                    "encrypt_dir_names": True,
                },
            })

            # 1. Local -> WebDAV (Full Sync, sourceMode=1)
            _, task_row, items = self._run_job("/LocalSrc/", "/WebDAV/mirror/", method=1, source_mode=1)
            self.assertEqual(task_row["status"], 2, task_row["errMsg"])
            self.assertTrue(all(item["status"] == 2 for item in items))
            self.assertEqual(
                (dav_dir / "mirror" / "相册 2026" / "风景 #1 + 100%.jpg").read_bytes(),
                (local_src / "相册 2026" / "风景 #1 + 100%.jpg").read_bytes(),
            )
            self.assertEqual((dav_dir / "mirror" / "empty.txt").read_bytes(), b"")
            self.assertEqual((dav_dir / "mirror" / "notes.md").read_text(encoding="utf-8"), "Hello WebDAV 同步测试!\n")

            # 2. Same-mount WebDAV -> WebDAV sync (uses server-side COPY)
            _, copy_row, copy_items = self._run_job("/WebDAV/mirror/", "/WebDAV/clone/", method=0)
            self.assertEqual(copy_row["status"], 2, copy_row["errMsg"])
            self.assertTrue(all(item["status"] == 2 for item in copy_items))
            self.assertEqual(
                (dav_dir / "clone" / "相册 2026" / "风景 #1 + 100%.jpg").read_bytes(),
                (local_src / "相册 2026" / "风景 #1 + 100%.jpg").read_bytes(),
            )
            self.assertTrue(any(method == "COPY" for method, _, _ in srv.requests_log))

            # 3. Encrypted backup Local -> DavVault (WebDAV) -> Restore to LocalRestore
            _, enc_row, _ = self._run_job("/LocalSrc/", "/DavVault/backup/", method=0)
            self.assertEqual(enc_row["status"], 2, enc_row["errMsg"])
            # Plaintext filename and content must NOT appear in raw WebDAV vault directory
            raw_vault_files = list((dav_dir / "vault").rglob("*"))
            self.assertTrue(raw_vault_files)
            self.assertFalse(any("notes.md" in p.name for p in raw_vault_files))

            _, dec_row, _ = self._run_job("/DavVault/backup/", "/LocalRestore/", method=0)
            self.assertEqual(dec_row["status"], 2, dec_row["errMsg"])
            self.assertEqual(
                (local_restore / "相册 2026" / "风景 #1 + 100%.jpg").read_bytes(),
                (local_src / "相册 2026" / "风景 #1 + 100%.jpg").read_bytes(),
            )
            self.assertEqual((local_restore / "notes.md").read_text(encoding="utf-8"), "Hello WebDAV 同步测试!\n")

            # 4. Move mode LocalRestore -> WebDAV/moved/ (verifies delivery then removes source)
            _, move_row, move_items = self._run_job("/LocalRestore/", "/WebDAV/moved/", method=2)
            self.assertEqual(move_row["status"], 2, move_row["errMsg"])
            self.assertTrue(all(item["status"] == 2 for item in move_items))
            self.assertEqual((dav_dir / "moved" / "notes.md").read_text(encoding="utf-8"), "Hello WebDAV 同步测试!\n")
            self.assertFalse((local_restore / "notes.md").exists())

    def test_path_overlap_and_alias_mapping(self):
        mounts = [
            {
                "id": 1,
                "name": "A",
                "driverType": "webdav",
                "config": {"url": "https://DAV.EXAMPLE.COM:443/dav/", "root_path": "/photos", "username": "alice"},
            },
            {
                "id": 2,
                "name": "B",
                "driverType": "webdav",
                "config": {"url": "https://dav.example.com/dav/photos", "root_path": "/", "username": "alice"},
            },
            {
                "id": 3,
                "name": "C",
                "driverType": "webdav",
                "config": {"url": "https://dav.example.com/dav/photos", "root_path": "/", "username": "bob"},
            },
        ]
        self.assertTrue(mount_paths_overlap(mounts, "/A/2026", "/B/2026/trip"))
        self.assertFalse(mount_paths_overlap(mounts, "/A/2026", "/C/2026"))
        self.assertEqual(alias_path(mounts[0], "/2026/pic.jpg", mounts[1]), "/2026/pic.jpg")
        self.assertIsNone(alias_path(mounts[0], "/2026/pic.jpg", mounts[2]))
        self.assertEqual(
            mountConfig.backingLocation("webdav", mounts[0]["config"]),
            ("https://dav.example.com/dav", "/photos", "alice"),
        )


if __name__ == "__main__":
    unittest.main()
