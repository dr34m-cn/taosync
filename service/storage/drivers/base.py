import contextvars
import os
import posixpath
import threading
import uuid


RAPID_UPLOAD = 'rapid_upload'  # Optional upload/copy result for a confirmed cloud-side hit.


class TransferCancelled(Exception):
    """Raised by a driver when an in-flight transfer is cancelled."""


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise TransferCancelled("transfer cancelled")


def transfer_temp_name(suffix=".part"):
    """Keep staging and backup names independent of the destination name length."""
    return f".taosync-{uuid.uuid4().hex}{suffix}"


class _CombinedCancel:
    def __init__(self, external, internal):
        self.external = external
        self.internal = internal

    def is_set(self):
        return self.internal.is_set() or (self.external is not None and self.external.is_set())


def normalize_path(path, allow_root=True):
    """Normalize a virtual or driver-relative POSIX path safely."""
    if path is None:
        raise ValueError("path is required")
    path = str(path).replace("\\", "/")
    if not path.startswith("/"):
        path = "/" + path
    parts = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError("path traversal is not allowed")
        parts.append(part)
    result = "/" + "/".join(parts)
    if result == "/" and not allow_root:
        raise ValueError("root path is not allowed")
    return result


def child_path(directory, name):
    directory = normalize_path(directory)
    if (not name or "/" in str(name) or "\\" in str(name) or str(name) in (".", "..")
            or any(ord(char) < 32 for char in str(name))):
        raise ValueError("invalid file name")
    return normalize_path(posixpath.join(directory, str(name)))


class StorageDriver:
    """Driver contract for physical storage and virtual mounts.

    Implement list/mkdir/delete plus sequential download-to-writer and
    upload-from-reader. Read bounded chunks until EOF (short reads are valid),
    propagate cancellation, and only publish a complete destination. Cross-
    driver copies then work through stream_transfer without pairwise adapters.
    """

    driver_type = "base"
    supports_random_read = False
    allow_rapid_upload = True
    prefer_rapid_upload = False
    requires_verified_eof = False

    def list(self, path, details=False):
        raise NotImplementedError

    def list_filtered(self, path, include, details=False):
        """List matching entries. Drivers may filter before fetching metadata."""
        return [entry for entry in self.list(path, details=details) if include(entry['name'], entry['is_dir'])]

    def mkdir(self, path):
        raise NotImplementedError

    def delete(self, path):
        raise NotImplementedError

    def download(self, path, target, progress=None, cancel=None):
        raise NotImplementedError

    def upload(self, path, source, size=None, progress=None, cancel=None):
        raise NotImplementedError

    def file_metadata(self, path):
        parent, name = posixpath.split(normalize_path(path, allow_root=False))
        for entry in self.list(parent or "/", details=True):
            if entry["name"] == name and not entry["is_dir"]:
                return dict(entry)
        raise FileNotFoundError(path)

    def entry_kind(self, path):
        """Probe one component, distinguishing a missing path from a failed query."""
        try:
            if type(self).file_metadata is not StorageDriver.file_metadata:
                self.file_metadata(path)
                return 'file'
            parent, name = posixpath.split(normalize_path(path, allow_root=False))
            for row in self.list_filtered(parent, lambda child, _: child == name):
                return 'dir' if row['is_dir'] else 'file'
        except IsADirectoryError:
            return 'dir'
        except FileNotFoundError:
            pass
        return None

    def move(self, source_path, destination_path, size=None, progress=None, cancel=None):
        raise NotImplementedError

    def rename(self, path, name, cancel=None):
        raise NotImplementedError

    def copy(self, source_path, destination_path, size=None, progress=None, cancel=None, metadata=None):
        """Portable copy fallback used when a backend has no native copy API."""
        return stream_transfer(self, source_path, self, destination_path, size, progress, cancel, metadata)


class _SourceReader:
    def __init__(self, driver, path, cancel, errors, metadata):
        self.driver, self.path, self.cancel = driver, path, cancel
        self.errors = errors
        self.metadata = dict(metadata or {})
        self.can_read_range = isinstance(driver, StorageDriver) and driver.supports_random_read is True
        self.allow_rapid_upload = getattr(driver, 'allow_rapid_upload', True)
        self.prefer_rapid_upload = getattr(driver, 'prefer_rapid_upload', False)
        self.remaining = None
        self.pipe = None
        self.producer = None
        self._direct = None

    def _can_stream_directly(self):
        open_stream = getattr(self.driver, 'open_stream', None)
        expected = getattr(type(self.driver), '_direct_stream_download', None)
        return (
            callable(open_stream)
            and isinstance(expected, tuple)
            and len(expected) == 1
            and 'download' not in getattr(self.driver, '__dict__', {})
            and getattr(type(self.driver), 'download', None) is expected[0]
        )

    def read_range(self, offset, length):
        check_cancel(self.cancel)
        return self.driver.read_range(self.path, offset, length, cancel=self.cancel)

    def read(self, size=-1):
        check_cancel(self.cancel)
        if self._direct is None and self.pipe is None:
            if self._can_stream_directly():
                self._direct = self.driver.open_stream(self.path, cancel=self.cancel)
            else:
                read_fd, write_fd = os.pipe()
                self.pipe = os.fdopen(read_fd, "rb", buffering=0)

                def produce():
                    # Publish the error before closing the pipe (waking the EOF reader).
                    with os.fdopen(write_fd, "wb", buffering=0) as target:
                        try:
                            self.driver.download(self.path, target, None, self.cancel)
                        except BaseException as exc:
                            self.errors.append(exc)
                            self.cancel.internal.set()

                ctx = contextvars.copy_context()
                self.producer = threading.Thread(
                    target=ctx.run, args=(produce,), name="taosync-transfer-source", daemon=True
                )
                self.producer.start()
        data = self._direct.read(size) if self._direct is not None else self.pipe.read(size)
        if self.remaining is not None and size != 0:
            self.remaining -= len(data)
            if self.remaining == 0 and (self._direct.read(1) if self._direct is not None else self.pipe.read(1)):
                raise IOError('source exceeded the expected plaintext size')
            if self.errors:
                raise self.errors[0]
            if self.remaining < 0 or (not data and self.remaining):
                raise IOError('source length differs from the expected plaintext size')
        return data

    def close(self):
        if self._direct is not None:
            self._direct.close()
            self._direct = None
        if self.pipe is not None:
            self.pipe.close()


def stream_transfer(source_driver, source_path, destination_driver, destination_path,
                    size, progress=None, cancel=None, metadata=None):
    """Stream a cross-backend transfer through a bounded OS pipe."""
    check_cancel(cancel)
    source_errors = []
    internal_cancel = threading.Event()
    transfer_cancel = _CombinedCancel(cancel, internal_cancel)

    if metadata is None and isinstance(source_driver, StorageDriver):
        metadata = source_driver.file_metadata(source_path)
    source = _SourceReader(source_driver, source_path, transfer_cancel, source_errors, metadata)
    destination_error = None
    try:
        if getattr(source_driver, 'requires_verified_eof', False) is True and size is not None:
            # Some destinations consume exactly Content-Length (even zero) and
            # commit without a final read. Authenticate EOF before that commit.
            source.remaining = size
            if size == 0:
                source.read(1)
        result = destination_driver.upload(destination_path, source, size, progress, transfer_cancel)
    except BaseException as exc:
        destination_error = exc
        internal_cancel.set()
    finally:
        source.close()
        # A backend may be blocked in a socket read and therefore cannot be
        # interrupted by an Event alone. Keep the join bounded.
        if source.producer is not None:
            source.producer.join(timeout=5)
    producer = source.producer
    producer_stuck = producer is not None and producer.is_alive()
    if producer_stuck:
        internal_cancel.set()
        producer.join(timeout=1)
        producer_stuck = producer.is_alive()
        if producer_stuck and destination_error is None:
            if cancel is not None and cancel.is_set():
                raise TransferCancelled("transfer cancelled")
            raise IOError("source transfer did not terminate after destination completed")
    source_error = source_errors[0] if source_errors else None
    # Once the destination driver has returned, its atomic commit is complete.
    # A source-side cancellation observed while it is only closing the pipe
    # must not relabel that committed destination as a failed transfer.
    if destination_error is None and (
        source_error is None or isinstance(source_error, TransferCancelled)
    ):
        if metadata is not None:
            metadata.update(source.metadata)
        return result
    # An external cancellation must win over a destination-side EOF/length
    # error, but a normal destination failure must not be masked by the
    # source observing the internal stop event and raising TransferCancelled.
    external_cancelled = cancel is not None and cancel.is_set()
    if external_cancelled:
        raise TransferCancelled("transfer cancelled")
    if destination_error is not None:
        # If the source failed first, the destination can observe the
        # internal stop event as TransferCancelled. Preserve the source's
        # real error in that case.
        if isinstance(destination_error, TransferCancelled) and source_error is not None \
                and not isinstance(source_error, TransferCancelled):
            raise source_error
        if isinstance(destination_error, TransferCancelled):
            raise TransferCancelled("transfer cancelled")
        raise destination_error
    if source_error is not None:
        if isinstance(source_error, TransferCancelled):
            raise TransferCancelled("transfer cancelled")
        raise source_error
