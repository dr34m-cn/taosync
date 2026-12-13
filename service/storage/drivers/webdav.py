"""WebDAV (RFC 4918) storage driver.

Supports standard WebDAV servers including Jianguoyun, Nextcloud, ownCloud,
Synology/QNAP NAS WebDAV, AList/OpenList WebDAV, Koofr, InfiniCLOUD, Apache
mod_dav, Nginx, Caddy, rclone, dufs and WsgiDAV.

Features:
- HTTP Basic and automatic HTTP Digest authentication (plus anonymous access).
- Optional TLS verification toggle for self-signed LAN/NAS certificates.
- Streaming uploads with exact Content-Length and EOF verification before the
  final bytes are transmitted, plus SpooledTemporaryFile sizing when length is
  unknown so servers that reject Transfer-Encoding: chunked work reliably.
- Resumable streaming downloads with Range/If-Match recovery, safe redirect
  handling (stripping Authorization on cross-origin redirects), and random
  Range reads for CryptDriver compatibility.
- Server-side COPY with automatic streaming fallback when COPY is unsupported
  or blocked by a reverse proxy.
"""

from collections import OrderedDict
import datetime
import email.utils
from http.cookiejar import DefaultCookiePolicy
import io
import ipaddress
import math
import mimetypes
import posixpath
import re
import tempfile
import threading
import time
import warnings
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from requests.auth import HTTPBasicAuth, HTTPDigestAuth
from urllib3.exceptions import HTTPError as Urllib3HTTPError
from urllib3.exceptions import InsecureRequestWarning, LocationParseError

from common.LNG import get_context_lang
from common.fileFingerprint import fileFingerprint
from common.locales import t

from .base import StorageDriver, TransferCancelled, check_cancel, normalize_path


PROVIDERS = (
    "other",
    "jianguoyun",
    "nextcloud",
    "owncloud",
    "synology",
    "alist",
    "koofr",
    "infinicloud",
)

MIB = 1024 * 1024
PROGRESS_STEP = 65536
SPOOLED_LIMIT = 8 * MIB
RETRY_STATUS = frozenset((429, 500, 502, 503, 504))
RETRIES = 3
MAX_REDIRECTS = 5
DEFAULT_TIMEOUT = 60.0
MIN_TIMEOUT = 1.0
MAX_TIMEOUT = 300.0
POOL_CONNECTIONS = 16
POOL_MAXSIZE = 100
TRANSFER_BLOCKSIZE = 256 * 1024
KNOWN_DIR_LIMIT = 512
COPY_FALLBACK_STATUS = frozenset((400, 403, 405, 412, 500, 501, 502))

_DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HTTP_STATUS_RE = re.compile(r"HTTP/\d(?:\.\d)?\s+(\d{3})\b", re.IGNORECASE)
_ENCODED_SEP_RE = re.compile(r"%(?:2f|5c)", re.IGNORECASE)

_PROPFIND_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<d:propfind xmlns:d="DAV:">'
    b"<d:prop>"
    b"<d:resourcetype/>"
    b"<d:getcontentlength/>"
    b"<d:getlastmodified/>"
    b"<d:getetag/>"
    b"<d:creationdate/>"
    b"</d:prop>"
    b"</d:propfind>"
)


def _lang():
    return get_context_lang()


def _has_control(value):
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def _is_valid_host(host):
    if not host or len(host) > 253:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return False
    if not ascii_host or len(ascii_host) > 253:
        return False
    return all(_DNS_LABEL.match(label) for label in ascii_host.split("."))


def _encode_path(path):
    parts = [quote(part, safe="-_.~") for part in str(path or "").split("/") if part]
    return "/" + "/".join(parts) if parts else "/"


def _clean_decoded_path(raw_path):
    if _ENCODED_SEP_RE.search(raw_path or ""):
        raise ValueError("invalid webdav url")
    decoded = unquote(raw_path or "")
    if _has_control(decoded) or "\\" in decoded:
        raise ValueError("invalid webdav url")
    parts = []
    for part in decoded.split("/"):
        if part == "":
            continue
        if part in (".", ".."):
            raise ValueError("invalid webdav url")
        parts.append(part)
    return "/" + "/".join(parts) if parts else ""


def resolve_url(raw_url):
    """Validate and normalize a WebDAV URL into (scheme, netloc, base_path, url).

    ``base_path`` is decoded POSIX text (``""`` or ``"/dav"`` without trailing
    slash). ``url`` is the normalized ``http(s)://host[:port][encoded_base]``.
    """
    raw = str(raw_url or "").strip()
    if not raw or _has_control(raw) or any(char.isspace() for char in raw) or "\\" in raw:
        raise ValueError("invalid webdav url")
    if "://" not in raw:
        raise ValueError("invalid webdav url")
    parsed = urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    port = parsed.port  # raises ValueError on invalid port
    if (
        scheme not in ("http", "https")
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not _is_valid_host(host)
    ):
        raise ValueError("invalid webdav url")
    if ":" in host:
        host = "[{}]".format(host)
    default_port = 443 if scheme == "https" else 80
    netloc = host if (port is None or port == default_port) else "{}:{}".format(host, port)
    base_path = _clean_decoded_path(parsed.path)
    encoded_base = "" if not base_path else _encode_path(base_path)
    normalized = "{}://{}{}".format(scheme, netloc, encoded_base)
    return scheme, netloc, base_path, normalized


def url_identity(config):
    """Best-effort normalized WebDAV URL for credential comparisons (never raises)."""
    try:
        return resolve_url(config.get("url"))[3]
    except ValueError:
        return str(config.get("url") or "").strip().rstrip("/").casefold()


def origin_and_base_path(config):
    """Return ``(origin, base_path)`` or ``None`` if URL is invalid."""
    try:
        scheme, netloc, base_path, _ = resolve_url(config.get("url"))
    except ValueError:
        return None
    return "{}://{}".format(scheme, netloc), base_path or "/"


def normalize_root(value):
    root = str(value or "").replace("\\", "/")
    return "/" + "/".join(part for part in root.split("/") if part)


def _url_origin(url):
    try:
        parsed = urlsplit(url)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return ""
    if scheme not in ("http", "https") or not host:
        return ""
    if ":" in host:
        host = "[{}]".format(host)
    default_port = 443 if scheme == "https" else 80
    netloc = host if (port is None or port == default_port) else "{}:{}".format(host, port)
    return "{}://{}".format(scheme, netloc)


def _valid_name(name):
    return (
        bool(name)
        and name not in (".", "..")
        and "/" not in name
        and "\\" not in name
        and not _has_control(name)
    )


def _local_name(tag):
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    return tag.lower()


def _is_dav_element(element, name):
    tag = element.tag
    if not isinstance(tag, str):
        return False
    if tag.startswith("{"):
        ns, local = tag[1:].split("}", 1)
        return ns.lower() == "dav:" and local.lower() == name
    return tag.lower() == name


def _find_dav(element, name):
    for child in element:
        if _is_dav_element(child, name):
            return child
    return None


def _findall_dav(element, name):
    return [child for child in element if _is_dav_element(child, name)]


def _parse_status_code(text):
    match = _HTTP_STATUS_RE.search(str(text or ""))
    return int(match.group(1)) if match else None


def _timestamp(value):
    """Parse RFC 1123 or ISO-8601 date strings into whole epoch seconds."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        if "," in text:
            parsed = email.utils.parsedate_to_datetime(text)
        else:
            parsed = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
        return int(parsed.timestamp())
    except (TypeError, ValueError, IndexError):
        try:
            parsed = email.utils.parsedate_to_datetime(text)
            if parsed is not None:
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=datetime.timezone.utc)
                return int(parsed.timestamp())
        except (TypeError, ValueError, IndexError):
            pass
        return None


def _clean_etag(value):
    text = str(value or "").strip()
    if text.startswith(("W/", "w/")):
        text = text[2:].strip()
    return text.strip('"')


class _WebDavAdapter(HTTPAdapter):
    """Use larger socket write blocks for high-throughput LAN/NAS streaming."""

    def init_poolmanager(self, connections, maxsize, block=False, **kwargs):
        kwargs["blocksize"] = TRANSFER_BLOCKSIZE
        return super().init_poolmanager(connections, maxsize, block=block, **kwargs)

    def proxy_manager_for(self, proxy, **kwargs):
        kwargs["blocksize"] = TRANSFER_BLOCKSIZE
        return super().proxy_manager_for(proxy, **kwargs)


class _XmlGuardStream:
    """Stream XML bytes in bounded chunks while checking cancellation and blocking DTD/ENTITY."""

    def __init__(self, stream, cancel=None):
        self._stream = stream
        self._cancel = cancel
        self._head = bytearray()
        self._head_done = False
        self.total_bytes = 0

    def read(self, size=-1):
        check_cancel(self._cancel)
        want = 65536 if (size is None or size < 0) else min(int(size), 65536)
        if want == 0:
            return b""
        chunk = self._stream.read(want)
        check_cancel(self._cancel)
        if not chunk:
            return b""
        self.total_bytes += len(chunk)
        if not self._head_done:
            need = 8192 - len(self._head)
            if need > 0:
                self._head.extend(chunk[:need])
            low = bytes(self._head).lower()
            if b"<!doctype" in low or b"<!entity" in low:
                raise ValueError("XML declarations are not accepted")
            if len(self._head) >= 8192:
                self._head_done = True
                self._head.clear()
        return chunk


def _decode_href_path(href):
    text = str(href or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    decoded = unquote(parsed.path or "")
    parts = [part for part in decoded.split("/") if part]
    return "/" + "/".join(parts) if parts else "/"


def _extract_response_item(resp):
    href_el = _find_dav(resp, "href")
    href = (href_el.text or "").strip() if href_el is not None else ""
    if not href:
        return None
    resp_status_el = _find_dav(resp, "status")
    resp_status = _parse_status_code(resp_status_el.text) if resp_status_el is not None else None
    is_dir = False
    size = None
    modified_at = None
    created_at = None
    etag = ""
    statuses = []
    if resp_status is not None:
        statuses.append(resp_status)
    for propstat in _findall_dav(resp, "propstat"):
        status_el = _find_dav(propstat, "status")
        code = _parse_status_code(status_el.text) if status_el is not None else 200
        if code is not None:
            statuses.append(code)
        if code is not None and not (200 <= code < 300):
            continue
        prop = _find_dav(propstat, "prop")
        if prop is None:
            continue
        rtype = _find_dav(prop, "resourcetype")
        if rtype is not None:
            if any(_local_name(child.tag) == "collection" for child in rtype):
                is_dir = True
        length_el = _find_dav(prop, "getcontentlength")
        if length_el is not None and length_el.text and length_el.text.strip():
            try:
                parsed_size = int(length_el.text.strip())
                if parsed_size >= 0:
                    size = parsed_size
            except ValueError:
                pass
        mod_el = _find_dav(prop, "getlastmodified")
        if mod_el is not None and mod_el.text:
            stamp = _timestamp(mod_el.text)
            if stamp is not None:
                modified_at = stamp
        created_el = _find_dav(prop, "creationdate")
        if created_el is not None and created_el.text:
            stamp = _timestamp(created_el.text)
            if stamp is not None:
                created_at = stamp
        etag_el = _find_dav(prop, "getetag")
        if etag_el is not None and etag_el.text:
            cleaned = _clean_etag(etag_el.text)
            if cleaned:
                etag = cleaned
    return {
        "href": href,
        "path": _decode_href_path(href),
        "is_dir": is_dir,
        "size": size,
        "modified_at": modified_at,
        "created_at": created_at,
        "etag": etag,
        "statuses": statuses,
    }


def _parse_multistatus_stream(stream, cancel=None):
    guarded = _XmlGuardStream(stream, cancel=cancel)
    root = None
    depth = 0
    items = []
    try:
        for event, elem in ET.iterparse(guarded, events=("start", "end")):
            if event == "start":
                if root is None:
                    root = elem
                    if not _is_dav_element(root, "multistatus"):
                        raise ValueError("unexpected XML root element")
                depth += 1
            else:
                depth -= 1
                if depth == 1 and _is_dav_element(elem, "response"):
                    item = _extract_response_item(elem)
                    if item is not None:
                        items.append(item)
                    elem.clear()
                    del root[:]
    except ET.ParseError:
        if guarded.total_bytes == 0:
            raise ValueError("empty XML document") from None
        raise
    if root is None:
        raise ValueError("empty XML document")
    return items


def _parse_multistatus(content, cancel=None):
    if isinstance(content, (bytes, bytearray)):
        if not content:
            raise ValueError("empty XML document")
        return _parse_multistatus_stream(io.BytesIO(content), cancel=cancel)
    if isinstance(content, str):
        if not content:
            raise ValueError("empty XML document")
        return _parse_multistatus_stream(io.BytesIO(content.encode("utf-8")), cancel=cancel)
    if content is None or not callable(getattr(content, "read", None)):
        raise ValueError("empty XML document")
    return _parse_multistatus_stream(content, cancel=cancel)


def _iter_raw_chunks(response, chunk_size):
    """Yield raw bytes without transparently decompressing Content-Encoding."""
    raw = getattr(response, "raw", None)
    if raw is not None and callable(getattr(raw, "stream", None)):
        return raw.stream(chunk_size, decode_content=False)
    return response.iter_content(chunk_size)


def _close_response(response, drain_limit=16384):
    """Drain tiny unread error/redirect bodies so Keep-Alive connections stay reusable,
    while closing large unexpected streaming bodies immediately without buffering."""
    try:
        raw = getattr(response, "raw", None)
        if raw is not None and not getattr(response, "_content_consumed", True):
            headers = getattr(response, "headers", None)
            raw_len = headers.get("Content-Length") if headers is not None else None
            if raw_len is not None:
                try:
                    length = int(str(raw_len).strip())
                except ValueError:
                    length = -1
                if 0 <= length <= drain_limit and callable(getattr(raw, "read", None)):
                    raw.read(length + 1)
    except Exception:
        pass
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()


class WebDavError(RuntimeError):
    def __init__(self, status, detail="", attempts=1, message_key=None):
        self.status = status
        self.detail = detail
        self.attempts = attempts
        lang = _lang()
        if message_key:
            text = t(message_key, lang)
        elif status == 401:
            text = t("webdav_auth_failed", lang)
        elif status == 403:
            text = t("webdav_forbidden", lang)
        elif status == 404:
            text = t("webdav_not_found", lang)
        elif status == 405:
            text = t("webdav_method_not_allowed", lang)
        elif status == 409:
            text = t("webdav_conflict", lang)
        elif status == 423:
            text = t("webdav_locked", lang)
        elif status == 429:
            text = t("webdav_rate_limited", lang)
        elif status == 507:
            text = t("webdav_insufficient_storage", lang)
        else:
            text = t("webdav_request_failed", lang).format(
                status=status,
                detail=detail or "-",
            )
        super().__init__(text)


class _UploadStream:
    """Bounded streaming wrapper enforcing exact Content-Length and EOF check.

    When the final chunk reaches ``expected_size``, one extra byte is probed
    from ``source`` *before* returning those final bytes to the HTTP stack.
    If the upstream reader fails at EOF (e.g. authenticated decryption failure
    in CryptDriver) or yields unexpected trailing bytes, the request aborts
    before ``Content-Length`` bytes reach the WebDAV server.
    """

    def __init__(self, source, expected_size, progress=None, cancel=None):
        self.source = source
        self.expected_size = int(expected_size)
        self.progress = progress
        self.cancel = cancel
        self.done = 0
        self.eof_verified = False
        self._last_reported = -1

    def __len__(self):
        return self.expected_size

    def read(self, size=-1):
        check_cancel(self.cancel)
        if self.eof_verified:
            return b""
        remaining = self.expected_size - self.done
        if remaining <= 0:
            self._verify_eof()
            return b""
        want = remaining if (size is None or size < 0) else min(int(size), remaining)
        if want == 0:
            return b""
        chunk = self.source.read(want)
        check_cancel(self.cancel)
        if not chunk:
            raise IOError(t("webdav_size_mismatch", _lang()))
        if len(chunk) > remaining:
            raise IOError(t("webdav_size_mismatch", _lang()))
        self.done += len(chunk)
        if self.done == self.expected_size:
            self._verify_eof()
        if self.progress and self.expected_size > 0:
            if self._last_reported < 0 or self.done - self._last_reported >= PROGRESS_STEP or self.done == self.expected_size:
                self._last_reported = self.done
                self.progress(min(self.done / self.expected_size, 0.999))
        return chunk

    def _verify_eof(self):
        check_cancel(self.cancel)
        extra = self.source.read(1)
        check_cancel(self.cancel)
        if extra:
            raise IOError(t("webdav_size_mismatch", _lang()))
        self.eof_verified = True


class _SharedDigestAuth(HTTPDigestAuth):
    """Share negotiated HTTP Digest challenges across worker threads & runs.

    ``requests.auth.HTTPDigestAuth`` isolates ``chal`` and ``nonce_count`` in
    ``threading.local()``, which forces every fresh ``ThreadPoolExecutor``
    worker in subsequent sync runs to re-probe ``OPTIONS`` (with 401 retries)
    before streaming uploads. Sharing the challenge dict with a lock-protected
    monotonic ``nc`` eliminates redundant probes across threads/runs while
    guarding non-seekable streaming bodies against unsafe 401 replay.
    """

    def __init__(self, username, password):
        super().__init__(username, password)
        self._state_lock = threading.Lock()
        self._shared_chal = {}
        self._shared_nonce = ""
        self._shared_nc = 0

    def has_challenge(self):
        with self._state_lock:
            if self._shared_chal and self._shared_nonce:
                return True
        local = getattr(self, "_thread_local", None)
        return bool(getattr(local, "chal", None))

    def clear_challenge(self):
        with self._state_lock:
            self._shared_chal = {}
            self._shared_nonce = ""
            self._shared_nc = 0
        local = getattr(self, "_thread_local", None)
        if local is not None:
            local.chal = {}
            local.last_nonce = ""
            local.nonce_count = 0

    def build_digest_header(self, method, url):
        chal = getattr(self._thread_local, "chal", None) or {}
        nonce = chal.get("nonce", "")
        with self._state_lock:
            if not nonce and self._shared_chal:
                chal = dict(self._shared_chal)
                self._thread_local.chal = chal
                nonce = chal.get("nonce", "")
            if nonce:
                if nonce == self._shared_nonce:
                    self._shared_nc += 1
                else:
                    self._shared_chal = dict(chal)
                    self._shared_nonce = nonce
                    self._shared_nc = 1
                # Pre-set thread-local counter to (shared_nc - 1) with matching
                # last_nonce so super().build_digest_header increments to shared_nc.
                self._thread_local.last_nonce = nonce
                self._thread_local.nonce_count = self._shared_nc - 1
        return super().build_digest_header(method, url)

    def handle_401(self, r, **kwargs):
        body = getattr(r.request, "body", None)
        non_replayable = (
            body is not None
            and not isinstance(body, (bytes, bytearray, str))
            and getattr(self._thread_local, "pos", None) is None
        )
        if non_replayable:
            self._thread_local.num_401_calls = 1
            return r
        return super().handle_401(r, **kwargs)

    def __call__(self, r):
        self.init_per_thread_state()
        with self._state_lock:
            if self._shared_chal and self._shared_nonce and self._thread_local.last_nonce != self._shared_nonce:
                self._thread_local.chal = dict(self._shared_chal)
                self._thread_local.last_nonce = self._shared_nonce
        if self._thread_local.last_nonce:
            r.headers["Authorization"] = self.build_digest_header(r.method, r.url)
        try:
            self._thread_local.pos = r.body.tell()
        except (AttributeError, OSError):
            self._thread_local.pos = None
        r.register_hook("response", self.handle_401)
        r.register_hook("response", self.handle_redirect)
        self._thread_local.num_401_calls = 1
        return r


class WebDavDriver(StorageDriver):
    driver_type = "webdav"
    supports_random_read = True

    def __init__(self, config):
        lang = _lang()
        provider = str(config.get("provider") or "other").strip().lower()
        if provider not in PROVIDERS:
            raise ValueError(t("webdav_provider_invalid", lang))
        try:
            scheme, netloc, base_path, normalized_url = resolve_url(config.get("url"))
        except ValueError:
            raise ValueError(t("webdav_url_invalid", lang)) from None

        username = str(config.get("username") or "").strip()
        password = str(config.get("password") or "")
        if _has_control(username) or _has_control(password):
            raise ValueError(t("webdav_credentials_invalid", lang))

        raw_root = str(config.get("root_path") or "")
        if _has_control(raw_root) or any(part in (".", "..") for part in raw_root.replace("\\", "/").split("/")):
            raise ValueError(t("webdav_root_invalid", lang))
        root = normalize_root(raw_root)

        verify_tls = config.get("verify_tls")
        verify_tls = True if verify_tls is None else bool(verify_tls)

        raw_timeout = config.get("timeout", DEFAULT_TIMEOUT)
        try:
            timeout = float(DEFAULT_TIMEOUT if raw_timeout in (None, "") else raw_timeout)
        except (TypeError, ValueError):
            raise ValueError(t("webdav_timeout_invalid", lang)) from None
        if not math.isfinite(timeout) or not (MIN_TIMEOUT <= timeout <= MAX_TIMEOUT):
            raise ValueError(t("webdav_timeout_invalid", lang))

        self.provider = provider
        self.scheme = scheme
        self.netloc = netloc
        self._host = (urlsplit(normalized_url).hostname or "").lower()
        self.origin = "{}://{}".format(scheme, netloc)
        self.base_path = base_path
        self.root = root
        self.username = username
        self.password = password
        self.verify_tls = verify_tls
        self.timeout = timeout
        self.config = {
            "provider": provider,
            "url": normalized_url,
            "root_path": root,
            "username": username,
            "password": password,
            "verify_tls": verify_tls,
            "timeout": int(timeout) if timeout.is_integer() else timeout,
        }

        self._http_session = None
        self._session_lock = threading.Lock()
        self._auth_lock = threading.Lock()
        self._auth_mode = "basic"
        self._auth_confirmed = False
        self._basic_auth = HTTPBasicAuth(username, password) if (username or password) else None
        self._digest_auth = _SharedDigestAuth(username, password) if (username or password) else None
        self._known_dirs = OrderedDict()
        self._known_dirs_lock = threading.Lock()

    # -- HTTP session & auth -----------------------------------------------

    def _session(self):
        session = self._http_session
        if session is not None:
            return session
        with self._session_lock:
            if self._http_session is None:
                session = requests.Session()
                # Disable cookies so concurrent worker threads do not mutate a
                # shared cookie jar or retain unbounded server cookies.
                session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
                session.mount("http://", _WebDavAdapter(pool_connections=POOL_CONNECTIONS, pool_maxsize=POOL_MAXSIZE))
                session.mount("https://", _WebDavAdapter(pool_connections=POOL_CONNECTIONS, pool_maxsize=POOL_MAXSIZE))
                if not self.verify_tls and self._host:
                    # Scope TLS warning suppression to this mount's host only so other
                    # drivers (S3, Aliyun, updates) keep standard certificate warnings.
                    warnings.filterwarnings(
                        "ignore",
                        message=r"Unverified HTTPS request is being made to host '{}'.".format(re.escape(self._host)),
                        category=InsecureRequestWarning,
                    )
                self._http_session = session
            return self._http_session

    def close(self):
        with self._session_lock:
            session = self._http_session
            self._http_session = None
        if session is not None:
            try:
                session.close()
            except Exception:
                pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def _current_auth(self):
        if self._basic_auth is None:
            return None
        with self._auth_lock:
            return self._digest_auth if self._auth_mode == "digest" else self._basic_auth

    def _switch_to_digest(self):
        with self._auth_lock:
            if self._auth_mode == "digest":
                return False
            self._auth_mode = "digest"
            return True

    def _digest_nonce_ready(self):
        return self._digest_auth is not None and self._digest_auth.has_challenge()

    def _clear_digest_nonce(self):
        if self._digest_auth is not None:
            self._digest_auth.clear_challenge()

    def _prepare_streaming_auth(self, cancel=None):
        """Ensure Digest auth is negotiated and this thread's nonce is primed
        before a non-seekable streaming PUT."""
        check_cancel(cancel)
        if self._basic_auth is None:
            return
        with self._auth_lock:
            need_probe = (not self._auth_confirmed) or (
                self._auth_mode == "digest" and not self._digest_nonce_ready()
            )
        if not need_probe:
            return
        try:
            resp = self._request("OPTIONS", self._url("/", trailing_slash=True),
                                 ok=(200, 204, 403, 404, 405), cancel=cancel)
            resp.close()
        except TransferCancelled:
            raise
        except WebDavError as exc:
            if exc.status == 401:
                raise
            # Best-effort nonce priming; fall back to HEAD on root.
            try:
                resp = self._request("HEAD", self._url("/", trailing_slash=True),
                                     ok=(200, 204, 403, 404, 405), cancel=cancel)
                resp.close()
            except TransferCancelled:
                raise
            except WebDavError as head_exc:
                if head_exc.status == 401:
                    raise
            except Exception:
                pass
        except Exception:
            pass

    @staticmethod
    def _pause(attempt, cancel, retry_after=None):
        delay = min(8.0, 0.5 * 2 ** (attempt - 1))
        if retry_after is not None:
            try:
                delay = max(delay, min(10.0, float(retry_after)))
            except (TypeError, ValueError):
                pass
        check_cancel(cancel)
        wait = getattr(cancel, "wait", None)
        if callable(wait):
            wait(delay)
            check_cancel(cancel)
            return
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            check_cancel(cancel)
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))

    def _send_once(self, method, url, headers, body, auth, stream):
        timeout = (min(15.0, self.timeout), self.timeout)
        return self._session().request(
            method,
            url,
            data=body,
            headers=headers,
            auth=auth,
            stream=stream,
            timeout=timeout,
            verify=self.verify_tls,
            allow_redirects=False,
        )

    def _request(
        self,
        method,
        url,
        headers=None,
        body=None,
        stream=False,
        ok=(200,),
        cancel=None,
        allow_cross_origin_redirect=False,
        retryable=None,
    ):
        replayable = body is None or isinstance(body, (bytes, bytearray))
        can_retry = replayable if retryable is None else bool(retryable)
        req_headers = dict(headers or {})
        attempt = 0

        while True:
            check_cancel(cancel)
            current_url = url
            current_headers = dict(req_headers)
            current_auth = self._current_auth()
            redirects = 0
            switched_digest = False

            while True:
                check_cancel(cancel)
                try:
                    response = self._send_once(
                        method, current_url, current_headers, body, current_auth, stream
                    )
                except (LocationParseError, requests.exceptions.InvalidURL):
                    raise ValueError(t("webdav_url_invalid", _lang())) from None
                except requests.exceptions.SSLError as exc:
                    raise WebDavError(0, str(exc), attempts=attempt + 1, message_key="webdav_ssl_error") from exc
                except requests.RequestException:
                    if not can_retry or attempt >= RETRIES:
                        raise
                    attempt += 1
                    self._pause(attempt, cancel)
                    response = None
                    break

                # Auto-negotiate HTTP Digest auth when Basic gets a 401 Digest challenge.
                if (
                    response.status_code == 401
                    and not switched_digest
                    and replayable
                    and current_auth is not None
                    and _url_origin(current_url) == self.origin
                ):
                    challenge = response.headers.get("WWW-Authenticate", "")
                    if "digest" in challenge.lower():
                        _close_response(response)
                        self._switch_to_digest()
                        current_auth = self._current_auth()
                        switched_digest = True
                        continue

                # Explicit redirect handling preserves WebDAV methods on same-origin
                # redirects (e.g. /dir -> /dir/) and strips credentials cross-origin.
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    if location and redirects < MAX_REDIRECTS:
                        next_url = urljoin(current_url, location)
                        next_origin = _url_origin(next_url)
                        same_origin = next_origin == self.origin
                        if same_origin and replayable:
                            _close_response(response)
                            current_url = next_url
                            redirects += 1
                            continue
                        if not same_origin and allow_cross_origin_redirect and method in ("GET", "HEAD") and next_origin:
                            _close_response(response)
                            current_url = next_url
                            current_auth = None
                            current_headers = {
                                k: v for k, v in current_headers.items()
                                if k.lower() not in ("authorization", "cookie")
                            }
                            redirects += 1
                            continue

                if response.status_code != 401 and current_auth is not None and _url_origin(current_url) == self.origin:
                    with self._auth_lock:
                        self._auth_confirmed = True

                if response.status_code in ok:
                    try:
                        response._webdav_final_url = current_url
                        response._webdav_attempts = attempt + 1
                    except Exception:
                        pass
                    return response

                if response.status_code in RETRY_STATUS and can_retry and attempt < RETRIES:
                    retry_after = response.headers.get("Retry-After")
                    _close_response(response)
                    attempt += 1
                    self._pause(attempt, cancel, retry_after=retry_after)
                    response = None
                    break

                if response.status_code == 401 and current_auth is self._digest_auth:
                    self._clear_digest_nonce()

                raise self._error(response, attempts=attempt + 1)

            if response is not None:
                return response

    @staticmethod
    def _error(response, attempts=1):
        detail = str(getattr(response, "reason", "") or "").strip()
        _close_response(response)
        return WebDavError(response.status_code, detail, attempts=attempts)

    # -- paths & known directory cache -------------------------------------

    def _full_path(self, path, allow_root=True):
        virtual = normalize_path(path, allow_root=allow_root)
        if _has_control(virtual):
            raise ValueError(t("webdav_root_invalid", _lang()))
        parts = []
        for chunk in (self.base_path, self.root, virtual):
            for seg in str(chunk or "").split("/"):
                if seg:
                    parts.append(seg)
        return "/" + "/".join(parts) if parts else "/"

    def _url(self, path, allow_root=True, trailing_slash=False):
        full = self._full_path(path, allow_root=allow_root)
        encoded = _encode_path(full)
        if trailing_slash and not encoded.endswith("/"):
            encoded += "/"
        return self.origin + encoded

    def _mark_dir(self, virtual_path):
        normalized = normalize_path(virtual_path)
        with self._known_dirs_lock:
            self._known_dirs[normalized] = True
            self._known_dirs.move_to_end(normalized)
            while len(self._known_dirs) > KNOWN_DIR_LIMIT:
                self._known_dirs.popitem(last=False)

    def _is_known_dir(self, virtual_path):
        normalized = normalize_path(virtual_path)
        if normalized == "/":
            return True
        with self._known_dirs_lock:
            if normalized in self._known_dirs:
                self._known_dirs.move_to_end(normalized)
                return True
            return False

    def _forget_dir(self, virtual_path):
        normalized = normalize_path(virtual_path)
        prefix = "/" if normalized == "/" else normalized + "/"
        with self._known_dirs_lock:
            stale = [
                key for key in self._known_dirs
                if key == normalized or key.startswith(prefix)
            ]
            for key in stale:
                self._known_dirs.pop(key, None)

    # -- PROPFIND helpers --------------------------------------------------

    def _propfind(self, path, depth, allow_root=True, trailing_slash=False, cancel=None):
        url = self._url(path, allow_root=allow_root, trailing_slash=trailing_slash)
        headers = {
            "Depth": str(depth),
            "Content-Type": "application/xml; charset=utf-8",
        }
        response = self._request(
            "PROPFIND",
            url,
            headers=headers,
            body=_PROPFIND_BODY,
            stream=True,
            ok=(207, 200),
            cancel=cancel,
        )
        try:
            if response.status_code != 207:
                raise WebDavError(
                    response.status_code,
                    "expected 207 Multi-Status",
                    message_key="webdav_invalid_response",
                )
            try:
                raw = getattr(response, "raw", None)
                if raw is not None and callable(getattr(raw, "read", None)):
                    raw.decode_content = True
                    items = _parse_multistatus_stream(raw, cancel=cancel)
                else:
                    items = _parse_multistatus(response.content, cancel=cancel)
            except TransferCancelled:
                raise
            except (ET.ParseError, ValueError) as exc:
                raise WebDavError(
                    response.status_code,
                    str(exc),
                    message_key="webdav_invalid_response",
                ) from exc
            final_url = getattr(response, "_webdav_final_url", url)
            return items, _decode_href_path(final_url)
        finally:
            _close_response(response)

    @staticmethod
    def _match_self_path(items, expected_path):
        expected = expected_path.rstrip("/") or "/"
        for item in items:
            if (item["path"].rstrip("/") or "/") == expected:
                return expected
        # Fallback when a reverse proxy strips or rewrites a path prefix:
        # identify the unique shortest path that is an ancestor of all items.
        if items:
            shortest = min(items, key=lambda row: len(row["path"].rstrip("/") or "/"))
            base = shortest["path"].rstrip("/") or "/"
            prefix = "/" if base == "/" else base + "/"
            if all(
                (row["path"].rstrip("/") or "/") == base or row["path"].startswith(prefix)
                for row in items
            ):
                return base
        return expected

    @staticmethod
    def _fingerprint(etag, modified_at):
        return fileFingerprint("webdav", etag or None, modified_at)

    # -- probe -------------------------------------------------------------

    def probe(self):
        """Verify connection, authentication, WebDAV protocol and configured root."""
        try:
            items, requested_path = self._propfind("/", depth=0, trailing_slash=True)
        except WebDavError as exc:
            if exc.status in (404, 410):
                raise WebDavError(exc.status, exc.detail, message_key="webdav_root_missing") from exc
            raise
        if not items:
            raise WebDavError(207, "empty multistatus", message_key="webdav_invalid_response")
        base_path = self._match_self_path(items, requested_path)
        self_entry = next(
            (item for item in items if (item["path"].rstrip("/") or "/") == base_path),
            items[0],
        )
        if not self_entry["is_dir"]:
            raise ValueError(t("webdav_root_not_dir", _lang()))
        return {
            "rootPath": self.config["root_path"],
            "url": self.config["url"],
        }

    # -- driver contract ---------------------------------------------------

    def list(self, path, details=False):
        normalized = normalize_path(path)
        try:
            items, requested_path = self._propfind(normalized, depth=1, trailing_slash=True)
        except WebDavError as exc:
            if exc.status in (404, 410):
                raise FileNotFoundError(path) from None
            raise

        base_path = self._match_self_path(items, requested_path)
        prefix = "/" if base_path == "/" else base_path + "/"
        self_entry = None
        entries = {}

        for index in range(len(items)):
            item = items[index]
            items[index] = None
            item_path = item["path"].rstrip("/") or "/"
            if item_path == base_path:
                self_entry = item
                continue
            if not item_path.startswith(prefix):
                continue
            rel = item_path[len(prefix):]
            if "/" in rel or not _valid_name(rel):
                continue
            is_dir = bool(item["is_dir"])
            entry = {
                "name": rel,
                "is_dir": is_dir,
                "size": None if is_dir else int(item["size"] or 0),
            }
            if details:
                if item["modified_at"] is not None:
                    entry["modified_at"] = item["modified_at"]
                if item["created_at"] is not None:
                    entry["created_at"] = item["created_at"]
                if not is_dir:
                    entry["fingerprint"] = self._fingerprint(item["etag"], item["modified_at"])
            entries[rel] = entry

        if self_entry is not None and not self_entry["is_dir"]:
            raise NotADirectoryError(path)
        if self_entry is None and not entries and normalized != "/":
            raise FileNotFoundError(path)

        self._mark_dir(normalized)
        result = list(entries.values())
        result.sort(key=lambda row: (not row["is_dir"], row["name"].casefold()))
        return result

    def file_metadata(self, path):
        normalized = normalize_path(path, allow_root=False)
        try:
            items, requested_path = self._propfind(normalized, depth=0, allow_root=False)
        except WebDavError as exc:
            if exc.status in (404, 410):
                raise FileNotFoundError(path) from None
            raise
        if not items:
            raise FileNotFoundError(path)
        base_path = self._match_self_path(items, requested_path)
        item = next(
            (row for row in items if (row["path"].rstrip("/") or "/") == base_path),
            items[0],
        )
        if item["is_dir"]:
            raise IsADirectoryError(path)
        size = item["size"]
        if size is None:
            size = self._head_size(normalized)
        result = {
            "name": posixpath.basename(normalized),
            "is_dir": False,
            "size": int(size or 0),
            "modified_at": item["modified_at"],
            "fingerprint": self._fingerprint(item["etag"], item["modified_at"]),
        }
        if item["created_at"] is not None:
            result["created_at"] = item["created_at"]
        return result

    def _head_size(self, normalized):
        try:
            resp = self._request(
                "HEAD",
                self._url(normalized, allow_root=False),
                ok=(200,),
                allow_cross_origin_redirect=True,
            )
            try:
                raw = resp.headers.get("Content-Length")
                return int(raw) if raw is not None else 0
            finally:
                resp.close()
        except Exception:
            return 0

    def entry_kind(self, path):
        normalized = normalize_path(path, allow_root=False)
        try:
            items, requested_path = self._propfind(normalized, depth=0, allow_root=False)
        except WebDavError as exc:
            if exc.status in (404, 410):
                return None
            raise
        if not items:
            return None
        base_path = self._match_self_path(items, requested_path)
        item = next(
            (row for row in items if (row["path"].rstrip("/") or "/") == base_path),
            items[0],
        )
        return "dir" if item["is_dir"] else "file"

    def mkdir(self, path):
        normalized = normalize_path(path)
        if normalized == "/":
            return
        self._ensure_directory(normalized)

    def _ensure_directory(self, virtual_dir, cancel=None, force=False):
        normalized = normalize_path(virtual_dir)
        if normalized == "/":
            return
        if not force and self._is_known_dir(normalized):
            return

        current = ""
        for part in normalized.strip("/").split("/"):
            current = current + "/" + part
            if not force and self._is_known_dir(current):
                continue
            check_cancel(cancel)
            url = self._url(current, allow_root=False, trailing_slash=True)
            try:
                response = self._request("MKCOL", url, ok=(201, 200, 204), cancel=cancel)
                response.close()
                self._mark_dir(current)
            except WebDavError as exc:
                if exc.status == 405:
                    kind = self.entry_kind(current)
                    if kind == "dir":
                        self._mark_dir(current)
                        continue
                    if kind == "file":
                        raise NotADirectoryError(current) from None
                    raise
                if exc.status == 409 and not force:
                    # A cached ancestor may have been deleted externally.
                    self._forget_dir("/")
                    self._ensure_directory(normalized, cancel=cancel, force=True)
                    return
                if exc.status in (301, 403):
                    kind = self.entry_kind(current)
                    if kind == "dir":
                        self._mark_dir(current)
                        continue
                    if kind == "file":
                        raise NotADirectoryError(current) from None
                raise

    def delete(self, path):
        normalized = normalize_path(path, allow_root=False)
        self._forget_dir(normalized)
        url = self._url(normalized, allow_root=False)
        try:
            response = self._request("DELETE", url, ok=(200, 202, 204, 207))
        except WebDavError as exc:
            if exc.status in (404, 410):
                raise FileNotFoundError(path) from None
            if exc.status in (405, 409) and self.entry_kind(normalized) == "dir":
                self._delete_directory_fallback(normalized)
                return
            raise

        try:
            if response.status_code == 207:
                items = _parse_multistatus(response.content)
                for item in items:
                    for code in item["statuses"]:
                        if code not in (404, 410) and not (200 <= code < 300):
                            raise WebDavError(code, "multi-status delete failure")
        finally:
            response.close()

    def _delete_directory_fallback(self, normalized):
        url = self._url(normalized, allow_root=False, trailing_slash=True)
        try:
            response = self._request("DELETE", url, ok=(200, 202, 204))
            response.close()
            return
        except WebDavError as exc:
            if exc.status in (404, 410):
                return
            if exc.status not in (405, 409):
                raise
        # Recursive delete for servers that refuse non-empty collection DELETE.
        try:
            for child in self.list(normalized):
                self.delete(posixpath.join(normalized, child["name"]))
            response = self._request("DELETE", url, ok=(200, 202, 204, 404))
            response.close()
        finally:
            # list() re-marks the directory in _known_dirs; always clear after deletion.
            self._forget_dir(normalized)

    def download(self, path, target, progress=None, cancel=None):
        normalized = normalize_path(path, allow_root=False)
        url = self._url(normalized, allow_root=False)
        done, size, etag, failures = 0, None, None, 0

        while True:
            headers = {"Accept-Encoding": "identity"}
            if size is not None:
                headers["Range"] = "bytes={}-".format(done)
                if etag:
                    headers["If-Match"] = etag
            try:
                response = self._request(
                    "GET",
                    url,
                    headers=headers,
                    stream=True,
                    ok=(200, 206),
                    cancel=cancel,
                    allow_cross_origin_redirect=True,
                )
            except WebDavError as exc:
                if exc.status in (404, 410) and size is None:
                    if self.entry_kind(normalized) == "dir":
                        raise IsADirectoryError(path) from None
                    raise FileNotFoundError(path) from None
                if exc.status == 405 and size is None:
                    if self.entry_kind(normalized) == "dir":
                        raise IsADirectoryError(path) from None
                raise

            with response:
                # Some WebDAV servers redirect GET /dir -> /dir/ and serve HTML.
                final_url = getattr(response, "_webdav_final_url", url)
                if size is None and final_url == url + "/":
                    if self.entry_kind(normalized) == "dir":
                        raise IsADirectoryError(path)
                if size is None:
                    raw_length = response.headers.get("Content-Length")
                    if raw_length is not None:
                        try:
                            parsed_length = int(str(raw_length).strip())
                        except ValueError:
                            raise IOError(t("webdav_size_mismatch", _lang())) from None
                        if parsed_length < 0:
                            raise IOError(t("webdav_size_mismatch", _lang()))
                        size = parsed_length
                    etag = response.headers.get("ETag")
                elif response.status_code != 206:
                    raise IOError(t("webdav_size_mismatch", _lang()))

                last_reported = -1
                try:
                    for chunk in _iter_raw_chunks(response, MIB):
                        check_cancel(cancel)
                        if not chunk:
                            continue
                        target.write(chunk)
                        done += len(chunk)
                        if size is not None and done > size:
                            raise IOError(t("webdav_size_mismatch", _lang()))
                        if progress and size is not None:
                            if last_reported < 0 or done - last_reported >= PROGRESS_STEP or done == size:
                                last_reported = done
                                progress(done / size if size else 1.0)
                except (requests.RequestException, Urllib3HTTPError):
                    failures += 1
                    if failures > RETRIES or size is None or done >= size:
                        raise
                    self._pause(failures, cancel)
                    continue
            break

        if size is not None and done != size:
            raise IOError(t("webdav_size_mismatch", _lang()))
        if progress:
            progress(1.0)

    def read_range(self, path, offset, length, cancel=None):
        check_cancel(cancel)
        if length <= 0:
            return b""
        normalized = normalize_path(path, allow_root=False)
        url = self._url(normalized, allow_root=False)
        headers = {
            "Range": "bytes={}-{}".format(offset, offset + length - 1),
            "Accept-Encoding": "identity",
        }
        try:
            response = self._request(
                "GET",
                url,
                headers=headers,
                stream=True,
                ok=(206, 200),
                cancel=cancel,
                allow_cross_origin_redirect=True,
            )
        except WebDavError as exc:
            if exc.status in (404, 410):
                if self.entry_kind(normalized) == "dir":
                    raise IsADirectoryError(path) from None
                raise FileNotFoundError(path) from None
            raise

        with response:
            buffer = bytearray()
            chunk_size = min(MIB, max(65536, length))
            if response.status_code == 206:
                for chunk in _iter_raw_chunks(response, chunk_size):
                    check_cancel(cancel)
                    if not chunk:
                        continue
                    buffer.extend(chunk)
                    if len(buffer) > length:
                        raise IOError(t("webdav_size_mismatch", _lang()))
            else:
                # Server ignored Range and returned 200; skip offset then slice length.
                skip = offset
                for chunk in _iter_raw_chunks(response, chunk_size):
                    check_cancel(cancel)
                    if not chunk:
                        continue
                    if skip >= len(chunk):
                        skip -= len(chunk)
                        continue
                    if skip > 0:
                        chunk = chunk[skip:]
                        skip = 0
                    need = length - len(buffer)
                    buffer.extend(chunk[:need])
                    if len(buffer) >= length:
                        break
        data = bytes(buffer)
        check_cancel(cancel)
        if len(data) != length:
            raise IOError(t("webdav_size_mismatch", _lang()))
        return data

    def upload(self, path, source, size=None, progress=None, cancel=None):
        normalized = normalize_path(path, allow_root=False)
        parent = posixpath.dirname(normalized) or "/"
        if parent != "/":
            self._ensure_directory(parent, cancel=cancel)

        content_type = mimetypes.guess_type(posixpath.basename(normalized))[0] or "application/octet-stream"
        url = self._url(normalized, allow_root=False)

        if size is None:
            self._upload_unknown_size(normalized, url, source, content_type, progress, cancel)
            return None

        expected = int(size)
        if expected < 0:
            raise IOError(t("webdav_size_mismatch", _lang()))

        if expected == 0:
            check_cancel(cancel)
            if source.read(1):
                raise IOError(t("webdav_size_mismatch", _lang()))
            check_cancel(cancel)
            self._put(
                normalized,
                url,
                body=b"",
                headers={"Content-Type": content_type, "Content-Length": "0"},
                cancel=cancel,
                retryable=True,
            )
            if progress:
                progress(1.0)
            return None

        self._prepare_streaming_auth(cancel=cancel)
        stream_body = _UploadStream(source, expected, progress=progress, cancel=cancel)
        self._put(
            normalized,
            url,
            body=stream_body,
            headers={"Content-Type": content_type, "Content-Length": str(expected)},
            cancel=cancel,
            retryable=False,
        )
        if not stream_body.eof_verified or stream_body.done != expected:
            raise IOError(t("webdav_size_mismatch", _lang()))
        if progress:
            progress(1.0)
        return None

    def _upload_unknown_size(self, normalized, url, source, content_type, progress, cancel):
        """Buffer an unknown-length stream into a bounded spooled file so PUT
        always carries an exact Content-Length header."""
        with tempfile.SpooledTemporaryFile(max_size=SPOOLED_LIMIT) as spool:
            total = 0
            while True:
                check_cancel(cancel)
                chunk = source.read(MIB)
                if not chunk:
                    break
                spool.write(chunk)
                total += len(chunk)
            check_cancel(cancel)
            if total == 0:
                self._put(
                    normalized,
                    url,
                    body=b"",
                    headers={"Content-Type": content_type, "Content-Length": "0"},
                    cancel=cancel,
                    retryable=True,
                )
            else:
                spool.seek(0)
                self._prepare_streaming_auth(cancel=cancel)
                stream_body = _UploadStream(spool, total, progress=progress, cancel=cancel)
                self._put(
                    normalized,
                    url,
                    body=stream_body,
                    headers={"Content-Type": content_type, "Content-Length": str(total)},
                    cancel=cancel,
                    retryable=False,
                )
                if not stream_body.eof_verified or stream_body.done != total:
                    raise IOError(t("webdav_size_mismatch", _lang()))
        if progress:
            progress(1.0)

    def _put(self, normalized, url, body, headers, cancel, retryable):
        try:
            response = self._request(
                "PUT",
                url,
                headers=headers,
                body=body,
                ok=(200, 201, 204),
                cancel=cancel,
                retryable=retryable,
            )
            response.close()
        except WebDavError as exc:
            if exc.status in (405, 409, 403):
                if self.entry_kind(normalized) == "dir":
                    raise IsADirectoryError(normalized) from None
            if exc.status in (404, 409):
                parent = posixpath.dirname(normalized) or "/"
                if parent != "/":
                    self._forget_dir(parent)
                    if retryable:
                        self._ensure_directory(parent, cancel=cancel, force=True)
                        response = self._request(
                            "PUT",
                            url,
                            headers=headers,
                            body=body,
                            ok=(200, 201, 204),
                            cancel=cancel,
                            retryable=True,
                        )
                        response.close()
                        return
            raise

    def copy(self, source_path, destination_path, size=None, progress=None, cancel=None, metadata=None):
        """Server-side WebDAV COPY with streaming fallback on proxy/server limits."""
        check_cancel(cancel)
        src = normalize_path(source_path, allow_root=False)
        dst = normalize_path(destination_path, allow_root=False)
        if src == dst:
            if progress:
                progress(1.0)
            return None
        dst_parent = posixpath.dirname(dst) or "/"
        if dst_parent != "/":
            self._ensure_directory(dst_parent, cancel=cancel)

        src_url = self._url(src, allow_root=False)
        dst_url = self._url(dst, allow_root=False)
        headers = {
            "Destination": dst_url,
            "Overwrite": "T",
            "Depth": "0",
        }
        try:
            response = self._request("COPY", src_url, headers=headers, ok=(200, 201, 204), cancel=cancel)
            response.close()
        except WebDavError as exc:
            if exc.status in (404, 410):
                raise FileNotFoundError(source_path) from None
            if exc.status == 409 and dst_parent != "/":
                self._forget_dir(dst_parent)
                self._ensure_directory(dst_parent, cancel=cancel, force=True)
                try:
                    response = self._request("COPY", src_url, headers=headers, ok=(200, 201, 204), cancel=cancel)
                    response.close()
                except WebDavError as retry_exc:
                    if retry_exc.status in (404, 410):
                        raise FileNotFoundError(source_path) from None
                    if retry_exc.status in COPY_FALLBACK_STATUS:
                        return super().copy(
                            source_path,
                            destination_path,
                            size=size,
                            progress=progress,
                            cancel=cancel,
                            metadata=metadata,
                        )
                    raise
            elif exc.status in COPY_FALLBACK_STATUS:
                return super().copy(
                    source_path,
                    destination_path,
                    size=size,
                    progress=progress,
                    cancel=cancel,
                    metadata=metadata,
                )
            else:
                raise
        if progress:
            progress(1.0)
        return None
