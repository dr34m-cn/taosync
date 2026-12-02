"""Unit and integration tests for S3-compatible object storage mounts."""

import datetime
import gzip
import hashlib
import http.server
import io
import json
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.sax.saxutils import escape

import requests

from common import config, sqlBase, sqlInit
from mapper import storageMapper
from service.engine import engineService
from service.storage import mountConfig, storageService
from service.storage.drivers import s3 as s3_mod
from service.storage.drivers.base import TransferCancelled, stream_transfer
from service.storage.drivers.crypt import CryptDriver
from service.storage.drivers.local import LocalDriver
from service.storage.drivers.s3 import (
    EMPTY_SHA256,
    PROVIDERS,
    S3Driver,
    S3Error,
    endpoint_identity,
    resolve_endpoint,
    sign_v4,
)
from service.storage.factory import SECRET_FIELDS, createDriver, getDriverTypes
from service.storage.pathIdentity import alias_path, mount_paths_overlap


class _FakeResponse:
    def __init__(self, status_code=200, content=b"", headers=None, method="GET",
                 fail_after_bytes=None):
        self.status_code = status_code
        self.content = content if isinstance(content, bytes) else content.encode("utf-8")
        self.headers = dict(headers or {})
        self.request = Mock(method=method)
        self._fail_after = fail_after_bytes
        self.closed = False

    def iter_content(self, chunk_size=1024):
        sent = 0
        pos = 0
        while pos < len(self.content):
            step = min(chunk_size, len(self.content) - pos)
            if self._fail_after is not None and sent + step > self._fail_after:
                if self._fail_after > sent:
                    piece = self.content[pos:pos + (self._fail_after - sent)]
                    yield piece
                raise requests.ConnectionError("simulated drop")
            yield self.content[pos:pos + step]
            pos += step
            sent += step

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class MemoryS3:
    """In-memory S3 protocol peer exercising S3Driver HTTP & XML parsing."""

    def __init__(self, bucket="bucket", path_style=True, page_size=1000,
                 batch_delete_error=None, upload_part_copy_error=None):
        self.bucket = bucket
        self.path_style = path_style
        self.page_size = page_size
        self.batch_delete_error = batch_delete_error
        self.upload_part_copy_error = upload_part_copy_error
        self.objects = {}  # key -> bytes
        self.uploads = {}  # upload_id -> {"key": key, "parts": {num: (etag, bytes)}}
        self.aborted = []
        self.requests = []
        self.drop_once = None
        self._upload_seq = 0

    @staticmethod
    def _etag(data):
        return '"{}"'.format(hashlib.md5(data).hexdigest())

    def _split_target(self, url):
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        path = parsed.path
        if self.path_style:
            parts = path.lstrip("/").split("/", 1)
            bucket = unquote(parts[0]) if parts else ""
            key = unquote(parts[1]) if len(parts) > 1 else ""
        else:
            bucket = host.split(".", 1)[0]
            key = unquote(path.lstrip("/"))
        query = {k: v[0] if v else "" for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
        return bucket, key, query

    def request(self, method, url, data=None, headers=None, stream=False, timeout=None, allow_redirects=False):
        body = data or b""
        headers = dict(headers or {})
        self.requests.append((method, url, headers, body))
        bucket, key, query = self._split_target(url)
        if bucket != self.bucket:
            return self._xml_error(404, "NoSuchBucket", "bucket not found", method)

        if method == "GET" and query.get("list-type") == "2":
            return self._list_v2(query)

        if method == "POST" and "delete" in query:
            if self.batch_delete_error is not None:
                status, code = self.batch_delete_error
                return self._xml_error(status, code, "unsupported batch delete", method)
            root = ET.fromstring(body)
            for obj in root.findall("Object"):
                target_key = obj.findtext("Key")
                self.objects.pop(target_key, None)
            return _FakeResponse(200, b"<DeleteResult/>", method=method)

        if method == "POST" and "uploads" in query:
            self._upload_seq += 1
            upload_id = f"up-{self._upload_seq}"
            self.uploads[upload_id] = {"key": key, "parts": {}}
            xml = f"<InitiateMultipartUploadResult><UploadId>{upload_id}</UploadId></InitiateMultipartUploadResult>"
            return _FakeResponse(200, xml, method=method)

        if method == "POST" and "uploadId" in query:
            upload_id = query["uploadId"]
            upload = self.uploads.pop(upload_id, None)
            if upload is None:
                return self._xml_error(404, "NoSuchUpload", "missing upload", method)
            root = ET.fromstring(body)
            assembled = bytearray()
            for part in root.findall("Part"):
                num = int(part.findtext("PartNumber"))
                etag = part.findtext("ETag")
                stored_etag, part_bytes = upload["parts"][num]
                assert etag == stored_etag
                assembled.extend(part_bytes)
            self.objects[upload["key"]] = bytes(assembled)
            return _FakeResponse(200, "<CompleteMultipartUploadResult/>", method=method)

        if method == "DELETE" and "uploadId" in query:
            upload_id = query["uploadId"]
            self.uploads.pop(upload_id, None)
            self.aborted.append((key, upload_id))
            return _FakeResponse(204, b"", method=method)

        if method == "PUT" and "uploadId" in query and "partNumber" in query:
            upload_id = query["uploadId"]
            part_num = int(query["partNumber"])
            if "x-amz-copy-source" in headers:
                if self.upload_part_copy_error is not None:
                    status, code = self.upload_part_copy_error
                    return self._xml_error(status, code, "UploadPartCopy not supported", method)
                src_bucket, src_key = unquote(headers["x-amz-copy-source"].lstrip("/")).split("/", 1)
                assert src_bucket == self.bucket
                src = self.objects[src_key]
                rng = headers["x-amz-copy-source-range"].split("=", 1)[1]
                start, end = (int(x) for x in rng.split("-", 1))
                chunk = src[start:end + 1]
                etag = self._etag(chunk)
                self.uploads[upload_id]["parts"][part_num] = (etag, chunk)
                return _FakeResponse(200, f"<CopyPartResult><ETag>{etag}</ETag></CopyPartResult>", method=method)
            etag = self._etag(body)
            self.uploads[upload_id]["parts"][part_num] = (etag, body)
            return _FakeResponse(200, b"", headers={"ETag": etag}, method=method)

        if method == "PUT" and "x-amz-copy-source" in headers:
            src_bucket, src_key = unquote(headers["x-amz-copy-source"].lstrip("/")).split("/", 1)
            if src_bucket != self.bucket or src_key not in self.objects:
                return self._xml_error(404, "NoSuchKey", "missing copy source", method)
            self.objects[key] = self.objects[src_key]
            return _FakeResponse(200, f"<CopyObjectResult><ETag>{self._etag(self.objects[key])}</ETag></CopyObjectResult>", method=method)

        if method == "PUT":
            self.objects[key] = body
            return _FakeResponse(200, b"", headers={"ETag": self._etag(body)}, method=method)

        if method == "HEAD":
            if key not in self.objects:
                return _FakeResponse(404, b"", method=method)
            payload = self.objects[key]
            return _FakeResponse(200, b"", headers={
                "Content-Length": str(len(payload)),
                "ETag": self._etag(payload),
                "Last-Modified": "Mon, 30 Nov 2026 08:00:00 GMT",
            }, method=method)

        if method == "GET":
            if key not in self.objects:
                return self._xml_error(404, "NoSuchKey", "not found", method)
            payload = self.objects[key]
            etag = self._etag(payload)
            if "if-match" in headers and headers["if-match"] != etag:
                return self._xml_error(412, "PreconditionFailed", "etag changed", method)
            if "range" in headers:
                spec = headers["range"].split("=", 1)[1]
                start_str, end_str = spec.split("-", 1)
                start = int(start_str)
                end = int(end_str) if end_str else len(payload) - 1
                sliced = payload[start:end + 1]
                return _FakeResponse(206, sliced, headers={
                    "Content-Length": str(len(sliced)),
                    "ETag": etag,
                }, method=method)
            fail_after = self.drop_once
            self.drop_once = None
            return _FakeResponse(200, payload, headers={
                "Content-Length": str(len(payload)),
                "ETag": etag,
            }, method=method, fail_after_bytes=fail_after)

        if method == "DELETE":
            self.objects.pop(key, None)
            return _FakeResponse(204, b"", method=method)

        return self._xml_error(405, "MethodNotAllowed", "unexpected request", method)

    def _list_v2(self, query):
        prefix = query.get("prefix", "")
        delimiter = query.get("delimiter", "")
        max_keys = min(int(query.get("max-keys", "1000")), self.page_size)
        offset = int(query.get("continuation-token", "0") or 0)
        url_encode = query.get("encoding-type", "").lower() == "url"

        def enc(value):
            return quote(value, safe="/-_.~") if url_encode else value

        entries = []
        seen_prefixes = set()
        for key in sorted(self.objects):
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix):]
            if delimiter and delimiter in rest:
                common = prefix + rest.split(delimiter, 1)[0] + delimiter
                if common not in seen_prefixes:
                    seen_prefixes.add(common)
                    entries.append(("prefix", common))
            else:
                entries.append(("object", key))

        page = entries[offset:offset + max_keys]
        truncated = offset + max_keys < len(entries)
        parts = ["<ListBucketResult>"]
        if url_encode:
            parts.append("<EncodingType>url</EncodingType>")
        parts.append(f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>")
        if truncated:
            parts.append(f"<NextContinuationToken>{offset + max_keys}</NextContinuationToken>")
        for kind, value in page:
            if kind == "object":
                payload = self.objects[value]
                parts.append(
                    f"<Contents><Key>{escape(enc(value))}</Key><Size>{len(payload)}</Size>"
                    f"<ETag>{escape(self._etag(payload))}</ETag>"
                    f"<LastModified>2026-11-30T08:00:00.000Z</LastModified></Contents>"
                )
            else:
                parts.append(f"<CommonPrefixes><Prefix>{escape(enc(value))}</Prefix></CommonPrefixes>")
        parts.append("</ListBucketResult>")
        return _FakeResponse(200, "".join(parts), method="GET")

    @staticmethod
    def _xml_error(status, code, message, method):
        return _FakeResponse(
            status,
            f"<Error><Code>{escape(code)}</Code><Message>{escape(message)}</Message></Error>",
            method=method,
        )


def _s3_config(**overrides):
    base = {
        "provider": "minio",
        "endpoint": "https://s3.example.test",
        "region": "us-east-1",
        "bucket": "bucket",
        "access_key_id": "AKIAEXAMPLE",
        "secret_access_key": "SECRETEXAMPLE",
        "root_path": "/",
        "force_path_style": True,
    }
    base.update(overrides)
    return base


class S3DriverUnitTests(unittest.TestCase):
    def test_sign_v4_formats_canonical_headers_and_scope(self):
        now = datetime.datetime(2026, 11, 30, 12, 0, 0, tzinfo=datetime.timezone.utc)
        signed = sign_v4(
            "GET",
            "bucket.oss-cn-hangzhou.aliyuncs.com",
            "/",
            [("prefix", "a b/"), ("list-type", "2")],
            {"X-Custom": "  one   two "},
            EMPTY_SHA256,
            "AK123",
            "SK456",
            "cn-hangzhou",
            now=now,
        )
        self.assertEqual(signed["x-amz-date"], "20261130T120000Z")
        self.assertEqual(signed["x-amz-content-sha256"], EMPTY_SHA256)
        self.assertEqual(signed["x-custom"], "one two")
        self.assertIn(
            "AWS4-HMAC-SHA256 Credential=AK123/20261130/cn-hangzhou/s3/aws4_request, "
            "SignedHeaders=host;x-amz-content-sha256;x-amz-date;x-custom, Signature=",
            signed["authorization"],
        )

    def test_sign_v4_sends_accept_encoding_without_signing_it(self):
        now = datetime.datetime(2026, 11, 30, 12, 0, 0, tzinfo=datetime.timezone.utc)
        signed = sign_v4(
            "GET",
            "bucket.oss-cn-hangzhou.aliyuncs.com",
            "/bundle.js",
            [],
            {"Accept-Encoding": "identity", "Range": "bytes=0-15"},
            EMPTY_SHA256,
            "AK123",
            "SK456",
            "cn-hangzhou",
            now=now,
        )
        self.assertEqual(signed["accept-encoding"], "identity")
        self.assertEqual(signed["range"], "bytes=0-15")
        self.assertIn(
            "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, Signature=",
            signed["authorization"],
        )
        self.assertNotIn("accept-encoding", signed["authorization"])

    def test_all_supported_providers_defaults_and_validation(self):
        expected_providers = {
            "oss", "cos", "obs", "bos", "qiniu",
            "aws", "gcp", "oci", "ibm",
            "r2", "b2", "minio", "other",
        }
        self.assertEqual(set(PROVIDERS), expected_providers)
        self.assertNotIn("upyun", PROVIDERS)

        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                cfg = {
                    "provider": provider,
                    "endpoint": "" if provider in ("aws", "gcp") else f"https://s3.{provider}.example",
                    "region": "" if provider in ("gcp", "r2") else "ap-northeast-1",
                    "bucket": "demo-bucket",
                    "access_key_id": "AK",
                    "secret_access_key": "SK",
                }
                driver = S3Driver(cfg)
                self.assertEqual(driver.provider, provider)
                if provider in ("gcp", "oci", "r2", "minio", "other"):
                    self.assertTrue(driver.path_style)
                else:
                    self.assertFalse(driver.path_style)
                if provider == "aws":
                    self.assertEqual(driver.netloc, "s3.ap-northeast-1.amazonaws.com")
                    self.assertEqual(driver.config["endpoint"], "")
                elif provider == "gcp":
                    self.assertEqual(driver.netloc, "storage.googleapis.com")
                    self.assertEqual(driver.region, "auto")
                elif provider == "r2":
                    self.assertEqual(driver.region, "auto")

    def test_invalid_configs_return_localized_errors(self):
        fake_secret = "fe" + "a" * 62  # 64-char hex secret key (exceeds 63-char DNS label limit)
        bad_cases = [
            ({"provider": "upyun"}, "s3_provider_invalid"),
            ({"region": "bad region!"}, "s3_region_invalid"),
            ({"endpoint": "https://user:pass@s3.example.com"}, "s3_endpoint_invalid"),
            ({"endpoint": "https://s3.example.com/with/path"}, "s3_endpoint_invalid"),
            ({"provider": "r2", "endpoint": fake_secret}, "s3_endpoint_invalid"),
            ({"provider": "r2", "endpoint": f"https://{fake_secret}"}, "s3_endpoint_invalid"),
            ({"provider": "r2", "endpoint": f"https://{fake_secret}.r2.cloudflarestorage.com"}, "s3_endpoint_invalid"),
            ({"provider": "r2", "endpoint": "https://AKIAEXAMPLE12345"}, "s3_endpoint_invalid"),
            ({"provider": "oss", "endpoint": "oss-cn-hangzhou.aliyuncs.com"}, "s3_endpoint_invalid"),
            ({"provider": "oss", "endpoint": ""}, "s3_endpoint_required"),
            ({"bucket": "bad/bucket"}, "s3_bucket_invalid"),
            ({"provider": "oss", "endpoint": "https://oss-cn-hangzhou.aliyuncs.com", "bucket": fake_secret, "force_path_style": False}, "s3_bucket_invalid"),
            ({"access_key_id": ""}, "s3_credentials_required"),
            ({"secret_access_key": ""}, "s3_credentials_required"),
            ({"root_path": "/a/../b"}, "s3_root_invalid"),
        ]
        for lang in ("zh_CN", "en"):
            with patch("service.storage.drivers.s3.get_context_lang", return_value=lang):
                for overrides, key in bad_cases:
                    with self.subTest(lang=lang, overrides=overrides):
                        with self.assertRaises(ValueError) as caught:
                            S3Driver(_s3_config(**overrides))
                        self.assertNotIn(key, str(caught.exception))
                        self.assertNotIn(fake_secret, str(caught.exception))

        # Local Docker / LAN / IPv4 / IPv6 endpoints remain valid for MinIO and Other
        for endpoint in ("http://minio:9000", "http://192.168.1.10:9000", "http://[::1]:9000"):
            self.assertEqual(resolve_endpoint({"provider": "minio", "endpoint": endpoint}), endpoint)
        self.assertEqual(
            resolve_endpoint({"provider": "r2", "endpoint": f"https://{'a' * 32}.r2.cloudflarestorage.com/"}),
            f"https://{'a' * 32}.r2.cloudflarestorage.com",
        )

    def test_location_parse_error_in_request_returns_friendly_redacted_error(self):
        from urllib3.exceptions import LocationParseError

        driver = S3Driver(_s3_config())
        with patch.object(driver._session(), "request", side_effect=LocationParseError("secret-host, label empty or too long")):
            with self.assertRaises(ValueError) as caught:
                driver.probe()
        self.assertNotIn("secret-host", str(caught.exception))
        self.assertNotIn("s3_endpoint_invalid", str(caught.exception))

    def test_huawei_obs_uses_unsigned_payload_signature_mode(self):
        peer = MemoryS3(bucket="obs-bucket", path_style=False)
        driver = S3Driver(_s3_config(
            provider="obs",
            endpoint="https://obs.cn-north-4.myhuaweicloud.com",
            region="cn-north-4",
            bucket="obs-bucket",
            force_path_style=False,
        ))
        with patch.object(driver._session(), "request", side_effect=peer.request):
            driver.upload("/hello.txt", io.BytesIO(b"obs-payload"), size=11)
            driver.probe()
        self.assertTrue(peer.requests)
        for _, _, headers, _ in peer.requests:
            self.assertEqual(headers["x-amz-content-sha256"], "UNSIGNED-PAYLOAD")

    def test_crud_list_pagination_multipart_range_resume_and_delete(self):
        peer = MemoryS3(bucket="bucket", path_style=True, page_size=2)
        driver = S3Driver(_s3_config(root_path="/base"))
        with patch.object(driver._session(), "request", side_effect=peer.request):
            # Empty mount root lists cleanly and probe succeeds
            self.assertEqual(driver.list("/"), [])
            probe = driver.probe()
            self.assertEqual(probe["rootPath"], "/base")

            # Mkdir & file upload (single-part + zero-byte + multipart)
            driver.mkdir("/dir")
            driver.upload("/dir/empty.txt", io.BytesIO(b""), size=0)
            driver.upload("/dir/a+b c.txt", io.BytesIO(b"hello world"), size=11)
            driver.upload("/dir/z.txt", io.BytesIO(b"z"), size=1)

            with patch.object(S3Driver, "_part_size", staticmethod(lambda _size: 1024)):
                big = hashlib.shake_256(b"s3-big").digest(3500)
                marks = []
                driver.upload("/dir/big.bin", io.BytesIO(big), size=len(big), progress=marks.append)
                self.assertEqual(marks[-1], 1.0)
                self.assertTrue(any(0 < p < 1 for p in marks))

            # Paginated listing with details + URL decoding
            listing = driver.list("/dir", details=True)
            names = [item["name"] for item in listing]
            self.assertEqual(names, ["a+b c.txt", "big.bin", "empty.txt", "z.txt"])
            big_item = next(item for item in listing if item["name"] == "big.bin")
            self.assertEqual(big_item["size"], len(big))
            self.assertTrue(big_item["fingerprint"].startswith("s3:sha256:"))

            # read_range + download with mid-stream disconnect resume
            self.assertEqual(driver.read_range("/dir/big.bin", 100, 250), big[100:350])
            peer.drop_once = 1200
            out = io.BytesIO()
            with patch.object(S3Driver, "_pause"):
                driver.download("/dir/big.bin", out)
            self.assertEqual(out.getvalue(), big)

            # Metadata & entry kinds
            self.assertEqual(driver.entry_kind("/dir"), "dir")
            self.assertEqual(driver.entry_kind("/dir/z.txt"), "file")
            self.assertIsNone(driver.entry_kind("/missing"))
            with self.assertRaises(IsADirectoryError):
                driver.file_metadata("/dir")
            with self.assertRaises(NotADirectoryError):
                driver.list("/dir/z.txt")

            # Recursive directory delete across multiple batches without continuation tokens
            with patch.object(s3_mod, "DELETE_BATCH", 2):
                driver.delete("/dir")
            self.assertEqual(driver.list("/"), [])
            with self.assertRaises(FileNotFoundError):
                driver.delete("/dir")

        driver.close()

    def test_truncated_listing_without_token_raises_error(self):
        driver = S3Driver(_s3_config())
        bad_xml = b"<ListBucketResult><IsTruncated>true</IsTruncated></ListBucketResult>"
        with patch.object(driver._session(), "request", return_value=_FakeResponse(200, bad_xml)):
            with self.assertRaises(S3Error):
                driver.list("/")

    def test_batch_delete_falls_back_to_single_delete_when_not_implemented(self):
        peer = MemoryS3(bucket="bucket", path_style=True, batch_delete_error=(400, "NotImplemented"))
        driver = S3Driver(_s3_config())
        with patch.object(driver._session(), "request", side_effect=peer.request):
            driver.upload("/folder/a.txt", io.BytesIO(b"a"), size=1)
            driver.upload("/folder/b.txt", io.BytesIO(b"b"), size=1)
            driver.delete("/folder")
            self.assertEqual(driver.list("/"), [])

    def test_copy_handles_self_copy_gcp_single_copy_and_upload_part_copy_fallback(self):
        # 1. GCP uses single CopyObject above MAX_SINGLE_COPY without UploadPartCopy
        gcp_peer = MemoryS3(bucket="gcs-bucket", path_style=True, upload_part_copy_error=(400, "NotImplemented"))
        gcp = S3Driver(_s3_config(provider="gcp", endpoint="", region="auto", bucket="gcs-bucket"))
        with patch.object(gcp._session(), "request", side_effect=gcp_peer.request), \
                patch.object(s3_mod, "MAX_SINGLE_COPY", 10):
            gcp.upload("/src.bin", io.BytesIO(b"0123456789abcdef"), size=16)
            gcp.copy("/src.bin", "/src.bin")  # self-copy no-op
            gcp.copy("/src.bin", "/dst.bin", size=16)
            self.assertEqual(gcp_peer.objects["dst.bin"], b"0123456789abcdef")

        # 2. Other provider lacking UploadPartCopy falls back cleanly to stream_transfer
        peer = MemoryS3(bucket="bucket", path_style=True, upload_part_copy_error=(501, "NotImplemented"))
        driver = S3Driver(_s3_config())
        with patch("service.storage.drivers.s3.requests.Session.request", side_effect=peer.request), \
                patch.object(s3_mod, "MAX_SINGLE_COPY", 10), \
                patch.object(s3_mod, "MIN_COPY_PART", 8):
            driver.upload("/src.bin", io.BytesIO(b"0123456789abcdef"), size=16)
            driver.copy("/src.bin", "/dst.bin", size=16)
            self.assertEqual(peer.objects["dst.bin"], b"0123456789abcdef")

    def test_multipart_upload_aborts_on_size_mismatch_or_cancel(self):
        peer = MemoryS3(bucket="bucket", path_style=True)
        driver = S3Driver(_s3_config())
        with patch("service.storage.drivers.s3.requests.Session.request", side_effect=peer.request), \
                patch.object(S3Driver, "_part_size", staticmethod(lambda _size: 1024)):
            with self.assertRaises(IOError):
                driver.upload("/broken.bin", io.BytesIO(b"x" * 1500), size=2048)
            self.assertNotIn("broken.bin", peer.objects)
            self.assertEqual(len(peer.aborted), 1)

            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(TransferCancelled):
                driver.upload("/cancelled.bin", io.BytesIO(b"x" * 2048), size=2048, cancel=cancel)
            self.assertNotIn("cancelled.bin", peer.objects)

    def test_stream_transfer_between_local_s3_and_crypt(self):
        payload = hashlib.shake_256(b"s3-matrix").digest(128 * 1024 + 37)
        peer = MemoryS3(bucket="bucket", path_style=True)
        s3 = S3Driver(_s3_config())
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch("service.storage.drivers.s3.requests.Session.request", side_effect=peer.request), \
                patch.object(S3Driver, "_part_size", staticmethod(lambda _size: 32 * 1024)):
            root = Path(temp_dir)
            (root / "source.bin").write_bytes(payload)
            local = LocalDriver({"root_path": root})
            crypt = CryptDriver(s3, "/vault", "synthetic s3 crypt key", True)
            s3.mkdir("/vault")

            stream_transfer(local, "/source.bin", s3, "/plain.bin", len(payload))
            stream_transfer(s3, "/plain.bin", crypt, "/secret.bin", len(payload))
            stream_transfer(crypt, "/secret.bin", local, "/restored.bin", len(payload))
            self.assertEqual((root / "restored.bin").read_bytes(), payload)

    def test_shared_session_reused_across_threads_without_leaking_or_storing_cookies(self):
        driver = S3Driver(_s3_config())
        seen_ids = []
        seen_lock = threading.Lock()
        barrier = threading.Barrier(12)

        def worker():
            barrier.wait()
            session = driver._session()
            with seen_lock:
                seen_ids.append(id(session))

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(seen_ids), 12)
        self.assertEqual(len(set(seen_ids)), 1)
        session = driver._session()
        self.assertGreaterEqual(session.get_adapter("https://")._pool_maxsize, 100)
        self.assertEqual(session.cookies.get_policy().allowed_domains(), ())

        with patch.object(session, "close", wraps=session.close) as close_mock:
            driver.close()
        close_mock.assert_called_once()
        self.assertIsNone(driver._http_session)

    def test_download_and_read_range_preserve_raw_bytes_with_gzip_content_encoding(self):
        raw_gzip = gzip.compress(b"taosync-compressed-object-" * 200)
        etag = '"{}"'.format(hashlib.md5(raw_gzip).hexdigest())
        seen_accept_encoding = []
        seen_auth_headers = []

        class GzipS3Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen_accept_encoding.append(self.headers.get("Accept-Encoding"))
                seen_auth_headers.append(self.headers.get("Authorization", ""))
                range_hdr = self.headers.get("Range")
                if range_hdr:
                    spec = range_hdr.split("=", 1)[1]
                    start_s, end_s = spec.split("-", 1)
                    start = int(start_s)
                    end = int(end_s) if end_s else len(raw_gzip) - 1
                    chunk = raw_gzip[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(raw_gzip)}")
                    self.send_header("ETag", etag)
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(raw_gzip)))
                self.send_header("ETag", etag)
                self.send_header("Set-Cookie", "sid=ignored; Path=/")
                self.end_headers()
                self.wfile.write(raw_gzip)

            def log_message(self, *_args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), GzipS3Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        driver = S3Driver(_s3_config(endpoint=f"http://127.0.0.1:{port}"))
        try:
            out = io.BytesIO()
            driver.download("/bundle.js", out)
            self.assertEqual(out.getvalue(), raw_gzip)
            self.assertEqual(driver.read_range("/bundle.js", 5, 20), raw_gzip[5:25])
            self.assertEqual(seen_accept_encoding, ["identity", "identity"])
            self.assertEqual(len(seen_auth_headers), 2)
            for auth in seen_auth_headers:
                self.assertIn("SignedHeaders=", auth)
                self.assertNotIn("accept-encoding", auth)
            self.assertEqual(len(driver._session().cookies), 0)
        finally:
            driver.close()
            server.shutdown()
            server.server_close()

    def test_complete_upload_nosuchupload_requires_retry_and_matching_multipart_etag(self):
        driver = S3Driver(_s3_config())
        part1 = b"a" * 1024
        part2 = b"b" * 512
        etag1 = '"{}"'.format(hashlib.md5(part1).hexdigest())
        etag2 = '"{}"'.format(hashlib.md5(part2).hexdigest())
        parts = [(1, etag1), (2, etag2)]
        expected_etag = '"{}-2"'.format(
            hashlib.md5(bytes.fromhex(etag1.strip('"')) + bytes.fromhex(etag2.strip('"'))).hexdigest()
        )
        old_etag = '"{}"'.format(hashlib.md5(b"x" * 1536).hexdigest())

        def nosuch_resp():
            return _FakeResponse(404, "<Error><Code>NoSuchUpload</Code><Message>expired</Message></Error>", method="POST")

        def head_resp(etag, size=1536):
            return _FakeResponse(200, b"", headers={"Content-Length": str(size), "ETag": etag}, method="HEAD")

        # 1. First-attempt NoSuchUpload must fail even if an existing same-size object is present.
        with patch.object(driver._session(), "request", side_effect=[nosuch_resp(), head_resp(expected_etag)]):
            with self.assertRaises(S3Error) as caught:
                driver._complete_upload("obj.bin", "up-1", parts, 1536, cancel=None)
            self.assertEqual(caught.exception.code, "NoSuchUpload")

        # 2. Retried NoSuchUpload with an unrelated pre-existing same-size object (ETag mismatch) must fail.
        with patch.object(S3Driver, "_pause"), patch.object(
            driver._session(), "request",
            side_effect=[_FakeResponse(502, b"", method="POST"), nosuch_resp(), head_resp(old_etag)],
        ):
            with self.assertRaises(S3Error) as caught:
                driver._complete_upload("obj.bin", "up-2", parts, 1536, cancel=None)
            self.assertEqual(caught.exception.code, "NoSuchUpload")

        # 3. Retried NoSuchUpload whose HEAD matches both size and multipart ETag confirms commit.
        with patch.object(S3Driver, "_pause"), patch.object(
            driver._session(), "request",
            side_effect=[_FakeResponse(502, b"", method="POST"), nosuch_resp(), head_resp(expected_etag)],
        ):
            driver._complete_upload("obj.bin", "up-3", parts, 1536, cancel=None)

        driver.close()


class S3StorageIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "sysConfig", {
            "db": {"dbname": str(temp / "s3.db")},
            "server": {"password": "fixture", "passwdStr": "synthetic s3 install secret"},
        }))
        self.enterContext(patch.multiple(engineService, clientList={}, engineLocks={}, copyLimiters={}))
        sqlInit.init_sql()
        self.engine = sqlBase.fetch_first_val("select id from alist_list where systemKey='taosync'")

    def test_factory_and_secret_fields_include_s3(self):
        self.assertIn("s3", getDriverTypes())
        self.assertEqual(SECRET_FIELDS["s3"], {"secret_access_key"})
        driver = createDriver("s3", _s3_config())
        self.assertIsInstance(driver, S3Driver)

    def test_mount_secret_masking_reuse_and_identity_guard(self):
        mount_id = storageService.addMount({
            "engineId": self.engine,
            "name": "oss-backup",
            "driverType": "s3",
            "config": _s3_config(
                provider="oss",
                endpoint="https://oss-cn-hangzhou.aliyuncs.com",
                region="cn-hangzhou",
                bucket="my-bucket",
                force_path_style=False,
            ),
        })
        listed = storageService.getMountList(self.engine)[0]
        self.assertEqual(listed["config"]["secret_access_key"], "")
        self.assertTrue(listed["secretState"]["secret_access_key"])

        # Same credential identity (updating root_path) reuses stored secret
        storageService.updateMount({
            "id": mount_id,
            "config": {**listed["config"], "root_path": "/photos", "secret_access_key": ""},
        })
        saved = storageMapper.getMountById(mount_id)["config"]
        self.assertEqual(saved["root_path"], "/photos")
        self.assertEqual(saved["secret_access_key"], "SECRETEXAMPLE")

        # Changing endpoint, provider, or access_key_id without secret must fail closed
        for changed in (
            {"endpoint": "https://evil.example.test"},
            {"access_key_id": "OTHERKEY"},
            {"provider": "cos"},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                storageService.updateMount({
                    "id": mount_id,
                    "config": {**listed["config"], **changed, "secret_access_key": ""},
                })

    def test_s3_probe_and_remote_folder_picker_and_crypt_target_guard(self):
        peer = MemoryS3(bucket="my-bucket", path_style=True)
        mount_id = storageService.addMount({
            "engineId": self.engine,
            "name": "s3-data",
            "driverType": "s3",
            "config": _s3_config(bucket="my-bucket", root_path="/archive"),
        })

        with patch("service.storage.drivers.s3.requests.Session.request", side_effect=peer.request):
            result = storageService.testS3({
                "engineId": self.engine,
                "mountId": mount_id,
                "config": _s3_config(bucket="my-bucket", root_path="/archive", secret_access_key=""),
            })
            self.assertEqual(result["endpoint"], "https://s3.example.test")

            created = storageService.remoteFolder({
                "engineId": self.engine,
                "mountId": mount_id,
                "driverType": "s3",
                "path": "/",
                "name": "vault",
                "config": _s3_config(bucket="my-bucket", root_path="/", secret_access_key=""),
            }, create=True)
            self.assertEqual(created, {"directory": {"name": "vault", "path": "/vault"}})

            listed = storageService.remoteFolder({
                "engineId": self.engine,
                "mountId": mount_id,
                "driverType": "s3",
                "path": "/",
                "config": _s3_config(bucket="my-bucket", root_path="/", secret_access_key=""),
            })
            self.assertEqual(listed, {"directories": [{"name": "vault", "path": "/vault"}]})

            # Crypt mount backed by S3 blocks relocating bucket/endpoint/root_path but allows key rotation
            storageService.addMount({
                "engineId": self.engine,
                "name": "s3-crypt",
                "driverType": "crypt",
                "config": {
                    "target_mount_id": mount_id,
                    "target_path": "/",
                    "encryption_key": "synthetic key",
                    "encrypt_dir_names": False,
                },
            })

        for move in (
            {"bucket": "other-bucket"},
            {"root_path": "/other"},
            {"endpoint": "https://other.example.test"},
        ):
            with self.subTest(move=move), self.assertRaisesRegex(ValueError, "referenced"):
                storageService.updateMount({
                    "id": mount_id,
                    "config": _s3_config(**{"bucket": "my-bucket", "root_path": "/archive", **move}),
                })

        # Rotating credentials on the same bucket/endpoint/root_path is allowed
        storageService.updateMount({
            "id": mount_id,
            "config": _s3_config(
                bucket="my-bucket",
                root_path="/archive",
                access_key_id="NEWKEY",
                secret_access_key="NEWSECRET",
            ),
        })
        self.assertEqual(storageMapper.getMountById(mount_id)["config"]["access_key_id"], "NEWKEY")

    def test_s3_path_overlap_and_alias_mapping(self):
        mounts = [
            {"id": 1, "name": "A", "driverType": "s3", "config": {
                "provider": "aws", "region": "us-east-1", "endpoint": "",
                "bucket": "photos", "root_path": "/2026",
            }},
            {"id": 2, "name": "B", "driverType": "s3", "config": {
                "provider": "aws", "region": "us-east-1",
                "endpoint": "https://s3.us-east-1.amazonaws.com/",
                "bucket": "photos", "root_path": "/2026/summer",
            }},
            {"id": 3, "name": "C", "driverType": "s3", "config": {
                "provider": "aws", "region": "us-east-1", "endpoint": "",
                "bucket": "other", "root_path": "/2026",
            }},
        ]
        self.assertTrue(mount_paths_overlap(mounts, "/A/summer/trip", "/B/trip"))
        self.assertFalse(mount_paths_overlap(mounts, "/A/Summer/trip", "/B/trip"))
        self.assertFalse(mount_paths_overlap(mounts, "/A/summer/trip", "/C/summer/trip"))
        self.assertEqual(alias_path(mounts[0], "/summer/trip/a.jpg", mounts[1]), "/trip/a.jpg")
        self.assertEqual(alias_path(mounts[1], "/trip/a.jpg", mounts[0]), "/summer/trip/a.jpg")
        self.assertIsNone(alias_path(mounts[0], "/summer/trip/a.jpg", mounts[2]))


if __name__ == "__main__":
    unittest.main()
