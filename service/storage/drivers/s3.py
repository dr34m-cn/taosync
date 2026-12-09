"""S3-compatible object storage driver.

One SigV4 implementation serves Alibaba Cloud OSS, Tencent Cloud COS, Huawei
Cloud OBS, Baidu Cloud BOS, Qiniu Kodo, Amazon S3, Google Cloud Storage, Oracle
Cloud Object Storage, IBM Cloud Object Storage, Cloudflare R2, Backblaze B2,
MinIO and other S3-compatible services. Directories are key prefixes; empty
directories are kept as zero-byte ``name/`` marker objects. Objects are
published atomically by PutObject or CompleteMultipartUpload, so no staging
names are needed.
"""

import base64
import datetime
import email.utils
import hashlib
import hmac
from http.cookiejar import DefaultCookiePolicy
import ipaddress
import math
import mimetypes
import posixpath
import re
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote_plus, urlsplit
from xml.sax.saxutils import escape

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import HTTPError as Urllib3HTTPError, LocationParseError

from common.LNG import get_context_lang
from common.fileFingerprint import fileFingerprint
from common.locales import t

from .base import StorageDriver, check_cancel, normalize_path


PROVIDERS = (
    "oss",
    "cos",
    "obs",
    "bos",
    "qiniu",
    "aws",
    "gcp",
    "oci",
    "ibm",
    "r2",
    "b2",
    "minio",
    "other",
)
# Services that default to path-style (endpoint/bucket) URLs:
# - oci: .compat.objectstorage. endpoints require path-style addressing.
# - gcp: storage.googleapis.com supports both; path-style avoids TLS wildcard
#   mismatches for bucket names containing dots.
PATH_STYLE_PROVIDERS = ("gcp", "oci", "r2", "minio", "other")
AUTO_REGION_PROVIDERS = ("gcp", "r2")
SINGLE_LABEL_PROVIDERS = ("minio", "other")
# Huawei Cloud OBS V4 signature only supports UNSIGNED-PAYLOAD and streaming
# chunked payload modes.
UNSIGNED_PAYLOAD_PROVIDERS = ("obs",)
GCP_ENDPOINT = "https://storage.googleapis.com"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
MIB = 1024 * 1024
MIN_PART_SIZE = 8 * MIB
UNKNOWN_SIZE_PART = 64 * MIB
MAX_PARTS = 10000
MAX_SINGLE_COPY = 5 * 1024 ** 3
MAX_GCP_SINGLE_COPY = 5 * 1024 ** 4
MIN_COPY_PART = 512 * MIB
DELETE_BATCH = 1000
RETRY_STATUS = frozenset((500, 502, 503, 504))
UNSIGNED_HEADERS = frozenset(("accept-encoding",))
RETRIES = 3
TIMEOUT = (15, 120)
POOL_CONNECTIONS = 16
POOL_MAXSIZE = 100
_REGION = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_MD5_HEX = re.compile(r"^[0-9a-fA-F]{32}$")


def _lang():
    return get_context_lang()


def _has_control(value):
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def _is_valid_host(host, allow_single_label=False):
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
    labels = ascii_host.split(".")
    if len(labels) == 1 and not allow_single_label:
        return False
    return all(_DNS_LABEL.match(label) for label in labels)


def _default_region(provider):
    return "auto" if provider in AUTO_REGION_PROVIDERS else "us-east-1"


def resolve_endpoint(config):
    """Return the normalized ``scheme://host[:port]`` endpoint, '' when missing.

    Raises ValueError for malformed endpoints. Amazon S3 may omit the endpoint
    and derive it from the region; Google Cloud Storage defaults to its global
    XML API endpoint. Explicit endpoints must be valid ``http://`` or
    ``https://`` URLs with a valid hostname or IP address.
    """
    provider = str(config.get("provider") or "other").strip().lower()
    raw = str(config.get("endpoint") or "").strip()
    if not raw:
        if provider == "aws":
            region = str(config.get("region") or "").strip() or _default_region(provider)
            return "https://s3.{}.amazonaws.com".format(region.lower())
        if provider == "gcp":
            return GCP_ENDPOINT
        return ""
    if _has_control(raw) or any(char.isspace() for char in raw) or "\\" in raw:
        raise ValueError("invalid endpoint")
    if "://" not in raw:
        raise ValueError("invalid endpoint")
    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    port = parsed.port  # ValueError for an invalid port
    if (scheme not in ("http", "https") or not host or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment
            or parsed.path.strip("/")
            or not _is_valid_host(host, allow_single_label=provider in SINGLE_LABEL_PROVIDERS)):
        raise ValueError("invalid endpoint")
    if ":" in host:
        host = "[{}]".format(host)
    if port is not None and port != (443 if scheme == "https" else 80):
        host = "{}:{}".format(host, port)
    return "{}://{}".format(scheme, host)


def endpoint_identity(config):
    """Best-effort endpoint identity that never raises (used for comparisons)."""
    try:
        return resolve_endpoint(config)
    except ValueError:
        return str(config.get("endpoint") or "").strip().casefold()


def normalize_root(value):
    root = str(value or "").replace("\\", "/")
    return "/" + "/".join(part for part in root.split("/") if part)


def _uri(value, safe="/"):
    return quote(value, safe=safe + "-_.~")


def canonical_query(query):
    pairs = sorted((_uri(str(key), ""), _uri(str(value), "")) for key, value in query)
    return "&".join("{}={}".format(key, value) for key, value in pairs)


def _hmac(key, message):
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def sign_v4(method, host, canonical_uri, query, headers, payload_hash,
            access_key, secret_key, region, now=None):
    """Return request headers carrying an AWS Signature Version 4.

    ``canonical_uri`` must already be URI-encoded. Every supplied header (except
    hop-by-hop/proxy-mutable headers in ``UNSIGNED_HEADERS`` such as
    ``accept-encoding``) is signed together with host, x-amz-date and
    x-amz-content-sha256.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date = amz_date[:8]
    signed = {str(key).lower(): " ".join(str(value).strip().split()) for key, value in headers.items()}
    signed.update({"host": host, "x-amz-date": amz_date, "x-amz-content-sha256": payload_hash})
    names = sorted(name for name in signed if name not in UNSIGNED_HEADERS)
    canonical_headers = "".join("{}:{}\n".format(name, signed[name]) for name in names)
    signed_headers = ";".join(names)
    request = "\n".join((method, canonical_uri, canonical_query(query), canonical_headers,
                         signed_headers, payload_hash))
    scope = "{}/{}/s3/aws4_request".format(date, region)
    string_to_sign = "\n".join(("AWS4-HMAC-SHA256", amz_date, scope,
                                hashlib.sha256(request.encode("utf-8")).hexdigest()))
    key = _hmac(("AWS4" + secret_key).encode("utf-8"), date)
    for part in (region, "s3", "aws4_request"):
        key = _hmac(key, part)
    signature = hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    signed["authorization"] = "AWS4-HMAC-SHA256 Credential={}/{}, SignedHeaders={}, Signature={}".format(
        access_key, scope, signed_headers, signature)
    return signed


def _xml(content):
    if not content:
        raise ValueError("empty XML document")
    lowered = content[:4096].lower() if isinstance(content, bytes) else content[:4096].lower().encode()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise ValueError("XML declarations are not accepted")
    root = ET.fromstring(content)
    for element in root.iter():
        if isinstance(element.tag, str) and "}" in element.tag:
            element.tag = element.tag.split("}", 1)[1]
    return root


def _text(element, name, default=""):
    found = element.find(name)
    return found.text or default if found is not None else default


def _timestamp(value):
    """Parse ISO-8601 (listings) or RFC 1123 (headers) into whole epoch seconds."""
    if not value:
        return None
    try:
        if "," in value:
            parsed = email.utils.parsedate_to_datetime(value)
        else:
            parsed = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
        return int(parsed.timestamp())
    except (TypeError, ValueError, IndexError):
        return None


def _valid_name(name):
    return bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name \
        and not _has_control(name)


class S3Error(RuntimeError):
    def __init__(self, status, code="", message="", region="", attempts=1):
        self.status = status
        self.code = code
        self.region = region
        self.attempts = attempts
        detail = " ".join(part for part in (code, message) if part) or "-"
        text = t("s3_request_failed", _lang()).format(status=status, detail=detail)
        if region:
            text += " " + t("s3_region_hint", _lang()).format(region=region)
        super().__init__(text)


def _multipart_etag(parts):
    """Compute standard S3 multipart ETag (``md5(concat(part_md5s))-N``), or None if non-MD5."""
    if not parts:
        return None
    raw = bytearray()
    for _, etag in parts:
        cleaned = str(etag or "").strip().strip('"')
        if not _MD5_HEX.fullmatch(cleaned):
            return None
        raw.extend(bytes.fromhex(cleaned))
    return "{}-{}".format(hashlib.md5(bytes(raw)).hexdigest(), len(parts))


def _iter_raw_chunks(response, chunk_size):
    """Yield raw object bytes without transparently decompressing Content-Encoding."""
    raw = getattr(response, "raw", None)
    if raw is not None and callable(getattr(raw, "stream", None)):
        return raw.stream(chunk_size, decode_content=False)
    return response.iter_content(chunk_size)


def _read_exact(source, size, cancel):
    buffer = bytearray()
    while len(buffer) < size:
        check_cancel(cancel)
        chunk = source.read(size - len(buffer))
        if not chunk:
            break
        buffer.extend(chunk)
    return bytes(buffer)


class S3Driver(StorageDriver):
    driver_type = "s3"
    supports_random_read = True

    def __init__(self, config):
        lang = _lang()
        provider = str(config.get("provider") or "other").strip().lower()
        if provider not in PROVIDERS:
            raise ValueError(t("s3_provider_invalid", lang))
        region = str(config.get("region") or "").strip() or _default_region(provider)
        if not _REGION.match(region):
            raise ValueError(t("s3_region_invalid", lang))
        try:
            endpoint = resolve_endpoint({**config, "provider": provider, "region": region})
        except ValueError:
            raise ValueError(t("s3_endpoint_invalid", lang)) from None
        if not endpoint:
            raise ValueError(t("s3_endpoint_required", lang))
        bucket = str(config.get("bucket") or "").strip()
        if (not bucket or len(bucket) > 255 or _has_control(bucket)
                or any(char.isspace() or char in "/\\?#" for char in bucket)):
            raise ValueError(t("s3_bucket_invalid", lang))
        access_key = str(config.get("access_key_id") or "").strip()
        secret_key = str(config.get("secret_access_key") or "")
        if not access_key or not secret_key or _has_control(access_key) or _has_control(secret_key):
            raise ValueError(t("s3_credentials_required", lang))
        raw_root = str(config.get("root_path") or "")
        if _has_control(raw_root) or any(part in (".", "..") for part in raw_root.replace("\\", "/").split("/")):
            raise ValueError(t("s3_root_invalid", lang))
        root = normalize_root(raw_root)
        path_style = config.get("force_path_style")
        path_style = provider in PATH_STYLE_PROVIDERS if path_style is None else bool(path_style)
        if not path_style and len(bucket) > 63:
            raise ValueError(t("s3_bucket_invalid", lang))

        self.provider = provider
        self.region = region
        self.bucket = bucket
        self.access_key = access_key
        self.secret_key = secret_key
        self.prefix = root.strip("/")
        self.path_style = path_style
        self.scheme, self.netloc = endpoint.split("://", 1)
        self.config = {
            "provider": provider,
            "endpoint": "" if provider == "aws" and not str(config.get("endpoint") or "").strip() else endpoint,
            "region": region,
            "bucket": bucket,
            "access_key_id": access_key,
            "secret_access_key": secret_key,
            "root_path": root,
            "force_path_style": path_style,
        }
        self._http_session = None
        self._session_lock = threading.Lock()

    # -- HTTP --------------------------------------------------------------

    def _session(self):
        session = self._http_session
        if session is not None:
            return session
        with self._session_lock:
            if self._http_session is None:
                session = requests.Session()
                # S3 requests are stateless; disabling cookies keeps the shared
                # Session free of cross-thread mutable cookie-jar writes.
                session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
                session.mount("http://", HTTPAdapter(pool_connections=POOL_CONNECTIONS, pool_maxsize=POOL_MAXSIZE))
                session.mount("https://", HTTPAdapter(pool_connections=POOL_CONNECTIONS, pool_maxsize=POOL_MAXSIZE))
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

    def _address(self, key):
        bucket = _uri(self.bucket, "")
        if self.path_style:
            host = self.netloc
            path = "/" + bucket + ("/" + _uri(key) if key is not None else "")
        else:
            host = bucket + "." + self.netloc
            path = "/" + (_uri(key) if key is not None else "")
        return host, path

    @staticmethod
    def _pause(attempt, cancel):
        deadline = time.monotonic() + min(8.0, 0.5 * 2 ** (attempt - 1))
        while time.monotonic() < deadline:
            check_cancel(cancel)
            time.sleep(0.1)

    def _request(self, method, key=None, query=None, headers=None, body=b"",
                 stream=False, ok=(200,), cancel=None):
        query = list((query or {}).items())
        host, path = self._address(key)
        if self.provider in UNSIGNED_PAYLOAD_PROVIDERS:
            payload_hash = "UNSIGNED-PAYLOAD"
        else:
            payload_hash = hashlib.sha256(body).hexdigest() if body else EMPTY_SHA256
        url = "{}://{}{}".format(self.scheme, host, path)
        if query:
            url += "?" + canonical_query(query)
        attempt = 0
        while True:
            check_cancel(cancel)
            signed = sign_v4(method, host, path, query, headers or {}, payload_hash,
                             self.access_key, self.secret_key, self.region)
            try:
                response = self._session().request(
                    method, url, data=body or None, headers=signed, stream=stream,
                    timeout=TIMEOUT, allow_redirects=False)
            except (LocationParseError, requests.exceptions.InvalidURL):
                raise ValueError(t("s3_endpoint_invalid", _lang())) from None
            except requests.RequestException:
                if attempt >= RETRIES:
                    raise
                attempt += 1
                self._pause(attempt, cancel)
                continue
            if response.status_code in ok:
                try:
                    response._s3_attempts = attempt + 1
                except Exception:
                    pass
                return response
            if response.status_code in RETRY_STATUS and attempt < RETRIES:
                response.close()
                attempt += 1
                self._pause(attempt, cancel)
                continue
            raise self._error(response, attempts=attempt + 1)

    def _error(self, response, attempts=1):
        code = message = ""
        try:
            if response.request.method != "HEAD":
                root = _xml(response.content[:65536])
                code, message = _text(root, "Code"), _text(root, "Message")
        except Exception:
            pass
        region = response.headers.get("x-amz-bucket-region", "")
        if region == self.region:
            region = ""
        response.close()
        return S3Error(response.status_code, code, message, region, attempts=attempts)

    @staticmethod
    def _raise_body_error(response):
        """CopyObject/CompleteMultipartUpload may report failure inside an HTTP 200."""
        if not response.content.strip():
            return None
        root = _xml(response.content)
        if root.tag == "Error":
            raise S3Error(
                response.status_code,
                _text(root, "Code"),
                _text(root, "Message"),
                attempts=getattr(response, "_s3_attempts", 1),
            )
        return root

    # -- paths -------------------------------------------------------------

    def _key(self, path, allow_root=True):
        path = normalize_path(path, allow_root=allow_root)
        if _has_control(path):
            raise ValueError(t("s3_root_invalid", _lang()))
        return "/".join(part for part in (self.prefix, path.strip("/")) if part)

    def _dir_prefix(self, path):
        key = self._key(path)
        return key + "/" if key else ""

    def _pages(self, prefix, delimiter=True, max_keys=1000):
        token = None
        while True:
            query = {"list-type": "2", "prefix": prefix, "encoding-type": "url", "max-keys": str(max_keys)}
            if delimiter:
                query["delimiter"] = "/"
            if token:
                query["continuation-token"] = token
            root = _xml(self._request("GET", None, query).content)
            decode = unquote_plus if _text(root, "EncodingType").lower() == "url" else (lambda value: value)
            contents = [(decode(_text(item, "Key")), int(_text(item, "Size", "0") or 0),
                         _text(item, "ETag").strip('"'), _text(item, "LastModified"))
                        for item in root.findall("Contents")]
            prefixes = [decode(_text(item, "Prefix")) for item in root.findall("CommonPrefixes")]
            yield contents, prefixes
            is_truncated = _text(root, "IsTruncated").lower() == "true"
            next_token = _text(root, "NextContinuationToken")
            if not is_truncated:
                return
            if not next_token or next_token == token:
                raise S3Error(200, "IncompleteListing", "truncated listing missing NextContinuationToken")
            token = next_token

    def probe(self):
        """Verify credentials, endpoint, region and bucket read access."""
        for _ in self._pages(self._dir_prefix("/"), max_keys=1):
            break
        return {
            "rootPath": self.config["root_path"],
            "endpoint": "{}://{}".format(self.scheme, self.netloc),
        }

    def _prefix_exists(self, prefix):
        for contents, prefixes in self._pages(prefix, delimiter=False, max_keys=1):
            return bool(contents or prefixes)
        return False

    def _head(self, key):
        try:
            return self._request("HEAD", key)
        except S3Error as exc:
            if exc.status == 404:
                return None
            raise

    @staticmethod
    def _fingerprint(etag, modified):
        return fileFingerprint("s3", etag or None, modified)

    # -- driver contract ---------------------------------------------------

    def list(self, path, details=False):
        prefix = self._dir_prefix(path)
        files, directories, found = {}, set(), False
        for contents, prefixes in self._pages(prefix):
            for key, size, etag, modified in contents:
                found = True
                name = key[len(prefix):] if key.startswith(prefix) else ""
                if not _valid_name(name):
                    continue  # the directory marker itself or an unaddressable key
                entry = {"name": name, "is_dir": False, "size": size}
                if details:
                    stamp = _timestamp(modified)
                    entry["modified_at"] = stamp
                    entry["fingerprint"] = self._fingerprint(etag, stamp)
                files[name] = entry
            for item in prefixes:
                found = True
                name = item[len(prefix):].rstrip("/") if item.startswith(prefix) else ""
                if _valid_name(name):
                    directories.add(name)
        if not found and normalize_path(path) != "/":
            if self._head(self._key(path)) is not None:
                raise NotADirectoryError(path)
            raise FileNotFoundError(path)
        result = [{"name": name, "is_dir": True, "size": None} for name in directories]
        result.extend(files.values())
        result.sort(key=lambda item: (not item["is_dir"], item["name"].casefold()))
        return result

    def file_metadata(self, path):
        key = self._key(path, allow_root=False)
        response = self._head(key)
        if response is None:
            if self._prefix_exists(key + "/"):
                raise IsADirectoryError(path)
            raise FileNotFoundError(path)
        stamp = _timestamp(response.headers.get("Last-Modified"))
        return {
            "name": posixpath.basename(key),
            "is_dir": False,
            "size": int(response.headers.get("Content-Length") or 0),
            "modified_at": stamp,
            "fingerprint": self._fingerprint(response.headers.get("ETag", "").strip('"'), stamp),
        }

    def entry_kind(self, path):
        key = self._key(path, allow_root=False)
        if self._head(key) is not None:
            return "file"
        return "dir" if self._prefix_exists(key + "/") else None

    def mkdir(self, path):
        if normalize_path(path) == "/":
            return
        kind = self.entry_kind(path)
        if kind == "dir":
            return
        if kind == "file":
            raise NotADirectoryError(path)
        self._request("PUT", self._key(path) + "/")

    def delete(self, path):
        key = self._key(path, allow_root=False)
        if self._head(key) is not None:
            self._request("DELETE", key, ok=(200, 204))
            return
        deleted = False
        previous = None
        while True:
            keys = []
            for contents, _ in self._pages(key + "/", delimiter=False, max_keys=DELETE_BATCH):
                keys = [item[0] for item in contents]
                break
            if not keys:
                break
            batch_set = frozenset(keys)
            if batch_set == previous:
                raise S3Error(200, "DeleteIncomplete", "objects remained after deletion")
            self._delete_keys(keys)
            previous = batch_set
            deleted = True
        if not deleted:
            raise FileNotFoundError(path)

    def _delete_keys(self, keys):
        # XML 1.0 cannot carry control characters; delete those keys one by one.
        single = [key for key in keys if _has_control(key)]
        batch = [key for key in keys if not _has_control(key)]
        for start in range(0, len(batch), DELETE_BATCH):
            chunk = batch[start:start + DELETE_BATCH]
            if getattr(self, "_batch_delete_unsupported", False):
                single.extend(chunk)
                continue
            body = ('<?xml version="1.0" encoding="UTF-8"?><Delete><Quiet>true</Quiet>'
                    + "".join("<Object><Key>{}</Key></Object>".format(escape(key)) for key in chunk)
                    + "</Delete>").encode("utf-8")
            headers = {"content-md5": base64.b64encode(hashlib.md5(body).digest()).decode("ascii"),
                       "content-type": "application/xml"}
            try:
                response = self._request("POST", None, {"delete": ""}, headers, body)
            except S3Error as exc:
                if exc.status in (405, 501) or exc.code == "NotImplemented":
                    self._batch_delete_unsupported = True
                    single.extend(chunk)
                    continue
                raise
            root = self._raise_body_error(response)
            for error in root.findall("Error") if root is not None else ():
                if _text(error, "Code") != "NoSuchKey":
                    raise S3Error(200, _text(error, "Code"), "{}: {}".format(
                        _text(error, "Key"), _text(error, "Message")))
        for key in single:
            self._request("DELETE", key, ok=(200, 204))

    def download(self, path, target, progress=None, cancel=None):
        key = self._key(path, allow_root=False)
        done, size, etag, failures = 0, None, None, 0
        while True:
            headers = {"accept-encoding": "identity"}
            if size is not None:
                headers["range"] = "bytes={}-".format(done)
                if etag:
                    headers["if-match"] = etag
            try:
                response = self._request("GET", key, headers=headers, stream=True, ok=(200, 206), cancel=cancel)
            except S3Error as exc:
                if exc.status == 404 and size is None:
                    if self._prefix_exists(key + "/"):
                        raise IsADirectoryError(path) from None
                    raise FileNotFoundError(path) from None
                raise
            with response:
                if size is None:
                    raw_length = response.headers.get("Content-Length")
                    size = int(raw_length) if raw_length is not None else None
                    etag = response.headers.get("ETag")
                elif response.status_code != 206:
                    raise IOError(t("s3_size_mismatch", _lang()))
                try:
                    for chunk in _iter_raw_chunks(response, MIB):
                        check_cancel(cancel)
                        if not chunk:
                            continue
                        target.write(chunk)
                        done += len(chunk)
                        if progress and size is not None:
                            progress(done / size if size else 1.0)
                except (requests.RequestException, Urllib3HTTPError):
                    # Resume an interrupted body from the received offset.
                    failures += 1
                    if failures > RETRIES or size is None or done >= size:
                        raise
                    self._pause(failures, cancel)
                    continue
            break
        if size is not None and done != size:
            raise IOError(t("s3_size_mismatch", _lang()))
        if progress:
            progress(1.0)

    def read_range(self, path, offset, length, cancel=None):
        check_cancel(cancel)
        if length <= 0:
            return b""
        key = self._key(path, allow_root=False)
        headers = {
            "range": "bytes={}-{}".format(offset, offset + length - 1),
            "accept-encoding": "identity",
        }
        with self._request("GET", key, headers=headers, stream=True, ok=(206,), cancel=cancel) as response:
            buffer = bytearray()
            chunk_size = min(MIB, max(65536, length))
            for chunk in _iter_raw_chunks(response, chunk_size):
                check_cancel(cancel)
                if not chunk:
                    continue
                buffer.extend(chunk)
                if len(buffer) > length:
                    raise IOError(t("s3_size_mismatch", _lang()))
        data = bytes(buffer)
        check_cancel(cancel)
        if len(data) != length:
            raise IOError(t("s3_size_mismatch", _lang()))
        return data

    @staticmethod
    def _part_size(size):
        if size is None:
            return UNKNOWN_SIZE_PART
        needed = math.ceil(int(size) / (MAX_PARTS - 1)) if size else 0
        return max(MIN_PART_SIZE, math.ceil(needed / MIB) * MIB)

    def upload(self, path, source, size=None, progress=None, cancel=None):
        key = self._key(path, allow_root=False)
        content_type = mimetypes.guess_type(posixpath.basename(key))[0] or "application/octet-stream"
        part_size = self._part_size(size)
        if size is not None and int(size) <= part_size:
            # Read one byte beyond the declared size to confirm EOF before committing.
            data = _read_exact(source, int(size) + 1, cancel)
            if len(data) != int(size):
                raise IOError(t("s3_size_mismatch", _lang()))
            first = None
        else:
            data = None
            first = _read_exact(source, part_size, cancel)
            if len(first) < part_size:
                if size is not None:
                    raise IOError(t("s3_size_mismatch", _lang()))
                data, first = first, None
        if data is not None:
            check_cancel(cancel)
            self._request("PUT", key, headers={"content-type": content_type}, body=data, cancel=cancel)
            if progress:
                progress(1.0)
            return None
        self._multipart_upload(key, source, first, size, part_size, content_type, progress, cancel)
        return None

    def _create_upload(self, key, headers, cancel):
        response = self._request("POST", key, {"uploads": ""}, headers, cancel=cancel)
        upload_id = _text(_xml(response.content), "UploadId")
        if not upload_id:
            raise S3Error(response.status_code, "InvalidResponse", "missing UploadId")
        return upload_id

    def _complete_upload(self, key, upload_id, parts, expected_size, cancel):
        body = ("<CompleteMultipartUpload>" + "".join(
            "<Part><PartNumber>{}</PartNumber><ETag>{}</ETag></Part>".format(number, escape(etag))
            for number, etag in parts) + "</CompleteMultipartUpload>").encode("utf-8")
        try:
            response = self._request("POST", key, {"uploadId": upload_id},
                                     {"content-type": "application/xml"}, body, cancel=cancel)
            self._raise_body_error(response)
        except S3Error as exc:
            # A retried completion may find the upload already committed. Require
            # both a real retry and an exact multipart ETag + size match so an
            # unrelated pre-existing same-size object can never mask a failure.
            expected_etag = (
                _multipart_etag(parts)
                if exc.code == "NoSuchUpload" and getattr(exc, "attempts", 1) > 1
                else None
            )
            head = self._head(key) if expected_etag else None
            head_etag = head.headers.get("ETag", "").strip().strip('"').lower() if head is not None else ""
            if (head is None
                    or int(head.headers.get("Content-Length") or -1) != expected_size
                    or head_etag != expected_etag):
                raise

    def _abort_upload(self, key, upload_id):
        try:
            self._request("DELETE", key, {"uploadId": upload_id}, ok=(200, 204))
        except Exception:
            pass

    def _multipart_upload(self, key, source, chunk, size, part_size, content_type, progress, cancel):
        upload_id = self._create_upload(key, {"content-type": content_type}, cancel)
        try:
            parts, done, number = [], 0, 1
            while chunk:
                if number > MAX_PARTS:
                    raise IOError(t("s3_too_large", _lang()))
                response = self._request("PUT", key, {"partNumber": str(number), "uploadId": upload_id},
                                         body=chunk, cancel=cancel)
                etag = response.headers.get("ETag")
                if not etag:
                    raise S3Error(response.status_code, "InvalidResponse", "missing part ETag")
                parts.append((number, etag))
                done += len(chunk)
                if size is not None and done > int(size):
                    raise IOError(t("s3_size_mismatch", _lang()))
                if progress and size:
                    progress(min(done / int(size), 0.999))
                number += 1
                chunk = _read_exact(source, part_size, cancel)
            if size is not None and done != int(size):
                raise IOError(t("s3_size_mismatch", _lang()))
            check_cancel(cancel)
            self._complete_upload(key, upload_id, parts, done, cancel)
        except BaseException:
            self._abort_upload(key, upload_id)
            raise
        if progress:
            progress(1.0)

    def copy(self, source_path, destination_path, size=None, progress=None, cancel=None, metadata=None):
        """Server-side copy within the bucket; nothing passes through TaoSync."""
        source = self._key(source_path, allow_root=False)
        destination = self._key(destination_path, allow_root=False)
        if source == destination:
            if progress:
                progress(1.0)
            return None
        if size is None:
            size = self.file_metadata(source_path)["size"]
        copy_source = "/" + _uri(self.bucket, "") + "/" + _uri(source)
        check_cancel(cancel)
        max_single = MAX_GCP_SINGLE_COPY if self.provider == "gcp" else MAX_SINGLE_COPY
        try:
            if int(size) <= max_single:
                response = self._request("PUT", destination, headers={
                    "x-amz-copy-source": copy_source, "x-amz-metadata-directive": "COPY"}, cancel=cancel)
                self._raise_body_error(response)
            else:
                self._multipart_copy(source, destination, copy_source, int(size), progress, cancel)
        except S3Error as exc:
            if exc.status in (405, 501) or exc.code == "NotImplemented":
                return super().copy(source_path, destination_path, size=size, progress=progress,
                                    cancel=cancel, metadata=metadata)
            raise
        if progress:
            progress(1.0)
        return None

    def _multipart_copy(self, source, destination, copy_source, size, progress, cancel):
        part = max(MIN_COPY_PART, math.ceil(size / MAX_PARTS / MIB) * MIB)
        content_type = mimetypes.guess_type(posixpath.basename(destination))[0] or "application/octet-stream"
        upload_id = self._create_upload(destination, {"content-type": content_type}, cancel)
        try:
            parts = []
            for number, offset in enumerate(range(0, size, part), start=1):
                end = min(offset + part, size) - 1
                response = self._request("PUT", destination, {"partNumber": str(number), "uploadId": upload_id},
                                         {"x-amz-copy-source": copy_source,
                                          "x-amz-copy-source-range": "bytes={}-{}".format(offset, end)},
                                         cancel=cancel)
                root = self._raise_body_error(response)
                etag = _text(root, "ETag") if root is not None else ""
                if not etag:
                    raise S3Error(response.status_code, "InvalidResponse", "missing part ETag")
                parts.append((number, etag))
                if progress:
                    progress(min((end + 1) / size, 0.999))
            check_cancel(cancel)
            self._complete_upload(destination, upload_id, parts, size, cancel)
        except BaseException:
            self._abort_upload(destination, upload_id)
            raise
