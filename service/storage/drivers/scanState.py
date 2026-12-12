import posixpath
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar


scanning_child = ContextVar('scanning_child', default=False)
_MAX_RESOLVED_ITEMS = 2048
_MAX_DOWNLOAD_URLS = 1024
_MAX_DIRECTORIES = 4096
_MAX_OBSERVED = 4096
_MAX_CHILD_FOLDERS = 4096
_MAX_DIRECTORY_ITEMS = 65536
_MAX_WRITE_TRACK = 8192
_ITEM_KEYS = (
    'file_id',
    'parent_file_id',
    'name',
    'file_name',
    'type',
    'size',
    'created_at',
    'updated_at',
    'local_created_at',
    'local_modified_at',
    'content_hash',
    'content_hash_name',
    'crc64_hash',
)
_PARENT_KEYS = ('file_id', 'parent_file_id', 'name', 'file_name', 'type', 'updated_at')
_PARENT_KEY_INDICES = tuple((key, _ITEM_KEYS.index(key)) for key in _PARENT_KEYS)
_ABSENT = object()
_IDX_FILE_ID = 0
_IDX_NAME = 2
_IDX_TYPE = 4
_IDX_UPDATED_AT = 7


def compact_item(item):
    """Retain only metadata fields used by AliyunDriveDriver, stripping bulky API blobs."""
    return {key: item[key] for key in _ITEM_KEYS if key in item}


def _pack_item(item, name=None):
    if isinstance(item, tuple):
        if name is None or item[_IDX_NAME] == name:
            return item
        return item[:_IDX_NAME] + (name,) + item[_IDX_NAME + 1:]
    if name is None:
        return tuple(item.get(key, _ABSENT) for key in _ITEM_KEYS)
    return tuple(
        name if index == _IDX_NAME else item.get(key, _ABSENT)
        for index, key in enumerate(_ITEM_KEYS)
    )


def _unpack_item(packed):
    return {
        key: value
        for key, value in zip(_ITEM_KEYS, packed)
        if value is not _ABSENT
    }


def _compact_parent(parent):
    return {key: parent[key] for key in _PARENT_KEYS if key in parent}


def _compact_parent_from_packed(packed):
    return {
        key: packed[index]
        for key, index in _PARENT_KEY_INDICES
        if packed[index] is not _ABSENT
    }


def _packed_updated_at(packed):
    value = packed[_IDX_UPDATED_AT]
    return '' if (value is _ABSENT or not value) else value


def _entry_count(listing):
    return listing[2]


class ScanState:
    """Raw cloud directory identities owned by one synchronization run."""

    def __init__(self):
        self.lock = threading.RLock()
        self.directories = OrderedDict()
        self.observed = OrderedDict()
        self.resolved_items = OrderedDict()
        self.download_urls = OrderedDict()
        self._inflight_urls = {}
        self.child_folders = OrderedDict()
        self._dir_writes = OrderedDict()
        self._invalidations = OrderedDict()
        self._write_floor = 0
        self._item_count = 0
        self.revision = 0

    def _track_mutation(self, table, path, rev):
        table[path] = rev
        table.move_to_end(path)
        while len(table) > _MAX_WRITE_TRACK:
            _, evicted = table.popitem(last=False)
            if evicted > self._write_floor:
                self._write_floor = evicted

    def _is_stale(self, path, revision, *, is_file=False):
        if revision is None:
            return False
        if revision < self._write_floor:
            return True
        dir_path = (posixpath.dirname(path) or '/') if is_file else path
        if self._dir_writes.get(dir_path, 0) > revision:
            return True
        cur = path
        while True:
            if self._invalidations.get(cur, 0) > revision:
                return True
            if cur == '/':
                return False
            cur = posixpath.dirname(cur) or '/'

    def _drop_listing(self, cache, key):
        removed = cache.pop(key, None)
        if removed is not None:
            self._item_count = max(0, self._item_count - _entry_count(removed))
        return removed

    def _trim_listings(self, keep_cache, keep_path):
        for cache, limit in ((self.directories, _MAX_DIRECTORIES), (self.observed, _MAX_OBSERVED)):
            while len(cache) > limit:
                oldest = next(iter(cache))
                if cache is keep_cache and oldest == keep_path and len(cache) == 1:
                    break
                self._drop_listing(cache, oldest)
        while self._item_count > _MAX_DIRECTORY_ITEMS:
            victim = None
            for cache in (self.observed, self.directories):
                for key in cache:
                    if cache is keep_cache and key == keep_path:
                        continue
                    victim = (cache, key)
                    break
                if victim is not None:
                    break
            if victim is None:
                break
            self._drop_listing(victim[0], victim[1])

    def get(self, path):
        with self.lock:
            value = self.directories.get(path)
            if value is None:
                return None
            self.directories.move_to_end(path)
            items = []
            for entry in value[1].values():
                if isinstance(entry, list):
                    for item in entry:
                        items.append(_unpack_item(item))
                else:
                    items.append(_unpack_item(entry))
            return dict(value[0]), items

    def lookup(self, path, name):
        with self.lock:
            value = self.directories.get(path)
            if value is None:
                return None
            self.directories.move_to_end(path)
            entry = value[1].get(name)
            if entry is None:
                return dict(value[0]), []
            if isinstance(entry, list):
                return dict(value[0]), [_unpack_item(item) for item in entry]
            return dict(value[0]), [_unpack_item(entry)]

    def get_observed(self, path):
        with self.lock:
            value = self.observed.get(path)
            if value is None:
                return None
            self.observed.move_to_end(path)
            return dict(value[0]), value

    def promote_observed(self, path, parent, expected_entry):
        with self.lock:
            current = self.observed.get(path)
            if current is not expected_entry:
                return False
            self._drop_listing(self.observed, path)
            self._drop_listing(self.directories, path)
            promoted = [_compact_parent(parent), current[1], current[2]]
            self.directories[path] = promoted
            self.directories.move_to_end(path)
            self._item_count += _entry_count(promoted)
            self._trim_listings(self.directories, path)
            return True

    def lookup_source(self, path):
        parent_path, name = posixpath.split(path)
        parent_path = parent_path or '/'
        with self.lock:
            listing = self.directories.get(parent_path)
            if listing is not None:
                self.directories.move_to_end(parent_path)
            else:
                listing = self.observed.get(parent_path)
                if listing is not None:
                    self.observed.move_to_end(parent_path)
            if listing is not None:
                matched = listing[1].get(name)
                if matched is not None:
                    if isinstance(matched, list):
                        newest = sorted(matched, key=_packed_updated_at)[-1]
                        return _unpack_item(newest)
                    return _unpack_item(matched)
            resolved = self.resolved_items.get(path)
            if resolved is not None:
                self.resolved_items.move_to_end(path)
                return _unpack_item(resolved)
            return None

    def remember_source(self, path, item, revision=None):
        with self.lock:
            if not self._is_stale(path, revision, is_file=True):
                self.resolved_items[path] = _pack_item(item)
                self.resolved_items.move_to_end(path)
                while len(self.resolved_items) > _MAX_RESOLVED_ITEMS:
                    self.resolved_items.popitem(last=False)

    def get_download_url(self, file_id):
        with self.lock:
            cached = self.download_urls.get(file_id)
            if cached is None:
                return None
            url, expires_at = cached
            if time.monotonic() >= expires_at:
                self.download_urls.pop(file_id, None)
                return None
            self.download_urls.move_to_end(file_id)
            return url

    def begin_download_url(self, file_id, *, use_url_cache=True):
        """Atomically return a cached URL, join an in-flight fetch, or claim fetch ownership."""
        with self.lock:
            if use_url_cache:
                cached = self.download_urls.get(file_id)
                if cached is not None:
                    url, expires_at = cached
                    if time.monotonic() < expires_at:
                        self.download_urls.move_to_end(file_id)
                        return url, None, False
                    self.download_urls.pop(file_id, None)
            existing = self._inflight_urls.get(file_id)
            if existing is not None:
                return None, existing, False
            event = threading.Event()
            self._inflight_urls[file_id] = event
            return None, event, True

    def end_download_url(self, file_id, event):
        with self.lock:
            if self._inflight_urls.get(file_id) is event:
                self._inflight_urls.pop(file_id, None)
            event.set()

    def remember_download_url(self, file_id, url, ttl=600):
        with self.lock:
            self.download_urls[file_id] = (url, time.monotonic() + ttl)
            self.download_urls.move_to_end(file_id)
            while len(self.download_urls) > _MAX_DOWNLOAD_URLS:
                self.download_urls.popitem(last=False)

    def forget_download_url(self, file_id):
        with self.lock:
            self.download_urls.pop(file_id, None)

    def take_child_folder(self, path):
        parent, name = posixpath.split(path)
        with self.lock:
            children = self.child_folders.get(parent)
            if not children:
                return None
            folder = children.pop(name, None)
            if not children:
                self.child_folders.pop(parent, None)
            else:
                self.child_folders.move_to_end(parent)
            return folder

    def record(self, path, parent, entries, revision=None, *, path_resolved=True):
        with self.lock:
            # A listing started before a write to this directory (or an ancestor
            # invalidation) must not erase that write, while writes to unrelated
            # directories must not discard this listing.
            if not self._is_stale(path, revision):
                by_name = {}
                for item in entries:
                    name = item['name']
                    packed = _pack_item(item)
                    existing = by_name.get(name)
                    if existing is None:
                        by_name[name] = packed
                    elif isinstance(existing, list):
                        existing.append(packed)
                    else:
                        by_name[name] = [existing, packed]
                folders = {}
                for name, entry in by_name.items():
                    if not isinstance(entry, list) and entry[_IDX_TYPE] == 'folder':
                        fid = entry[_IDX_FILE_ID]
                        if fid is not _ABSENT and fid:
                            folders[name] = _compact_parent_from_packed(entry)
                if folders:
                    self.child_folders[path] = folders
                    self.child_folders.move_to_end(path)
                    while len(self.child_folders) > _MAX_CHILD_FOLDERS:
                        self.child_folders.popitem(last=False)
                else:
                    self.child_folders.pop(path, None)
                if self.resolved_items:
                    for key in list(self.resolved_items):
                        if (posixpath.dirname(key) or '/') == path:
                            del self.resolved_items[key]
                # An ID observed in a parent listing may still work after an external move.
                # It is a traversal hint, not proof of the destination path for uploads.
                self._drop_listing(self.directories, path)
                self._drop_listing(self.observed, path)
                target = self.directories if path_resolved else self.observed
                count = len(entries)
                entry = [_compact_parent(parent), by_name, count]
                target[path] = entry
                target.move_to_end(path)
                self._item_count += count
                self._trim_listings(target, path)

    def put(self, path, item):
        with self.lock:
            parent_path, name = posixpath.split(path)
            parent_path = parent_path or '/'
            children = self.child_folders.get(parent_path)
            if children is not None:
                children.pop(name, None)
                if not children:
                    self.child_folders.pop(parent_path, None)
            packed = _pack_item(item, name=name)
            new_id = packed[_IDX_FILE_ID]
            if new_id is _ABSENT:
                new_id = None
            touched_cache = None
            for cache in (self.directories, self.observed):
                value = cache.get(parent_path)
                if value is not None:
                    old = value[1].get(name)
                    if old is None:
                        old_len = 0
                    elif isinstance(old, list):
                        old_len = len(old)
                        for old_item in old:
                            old_id = old_item[_IDX_FILE_ID]
                            if old_id is not _ABSENT and old_id and old_id != new_id:
                                self.download_urls.pop(old_id, None)
                    else:
                        old_len = 1
                        old_id = old[_IDX_FILE_ID]
                        if old_id is not _ABSENT and old_id and old_id != new_id:
                            self.download_urls.pop(old_id, None)
                    delta = 1 - old_len
                    value[1][name] = packed
                    value[2] = max(0, value[2] + delta)
                    self._item_count = max(0, self._item_count + delta)
                    cache.move_to_end(parent_path)
                    touched_cache = cache
            if touched_cache is not None and self._item_count > _MAX_DIRECTORY_ITEMS:
                self._trim_listings(touched_cache, parent_path)
            removed = self.resolved_items.pop(path, None)
            if removed is not None:
                rem_id = removed[_IDX_FILE_ID]
                if rem_id is not _ABSENT and rem_id and rem_id != new_id:
                    self.download_urls.pop(rem_id, None)
            self.revision += 1
            self._track_mutation(self._dir_writes, parent_path, self.revision)

    def invalidate(self, path):
        with self.lock:
            self.take_child_folder(path)
            prefix = path.rstrip('/') + '/'
            for cache in (self.directories, self.observed):
                for key in list(cache):
                    if key == path or key.startswith(prefix):
                        _, by_name, _ = self._drop_listing(cache, key)
                        if self.download_urls:
                            for entry in by_name.values():
                                if isinstance(entry, list):
                                    for item in entry:
                                        fid = item[_IDX_FILE_ID]
                                        if fid is not _ABSENT and fid:
                                            self.download_urls.pop(fid, None)
                                else:
                                    fid = entry[_IDX_FILE_ID]
                                    if fid is not _ABSENT and fid:
                                        self.download_urls.pop(fid, None)
            for key in list(self.child_folders):
                if key == path or key.startswith(prefix):
                    del self.child_folders[key]
            for key in list(self.resolved_items):
                if key == path or key.startswith(prefix):
                    removed = self.resolved_items.pop(key)
                    fid = removed[_IDX_FILE_ID]
                    if fid is not _ABSENT and fid:
                        self.download_urls.pop(fid, None)
            self.revision += 1
            self._track_mutation(self._invalidations, path, self.revision)
            if path != '/':
                self._track_mutation(self._dir_writes, posixpath.dirname(path) or '/', self.revision)
            return self.revision

    def remove(self, path):
        with self.lock:
            parent_path, name = posixpath.split(path)
            parent_path = parent_path or '/'
            for cache in (self.directories, self.observed):
                value = cache.get(parent_path)
                if value is not None:
                    removed = value[1].pop(name, None)
                    if removed is not None:
                        if isinstance(removed, list):
                            removed_len = len(removed)
                            for item in removed:
                                fid = item[_IDX_FILE_ID]
                                if fid is not _ABSENT and fid:
                                    self.download_urls.pop(fid, None)
                        else:
                            removed_len = 1
                            fid = removed[_IDX_FILE_ID]
                            if fid is not _ABSENT and fid:
                                self.download_urls.pop(fid, None)
                        value[2] = max(0, value[2] - removed_len)
                        self._item_count = max(0, self._item_count - removed_len)
            self.invalidate(path)
