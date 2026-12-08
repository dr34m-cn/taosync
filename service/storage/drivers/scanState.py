import posixpath
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar


scanning_child = ContextVar('scanning_child', default=False)
_MAX_RESOLVED_ITEMS = 512
_MAX_DOWNLOAD_URLS = 256
_MAX_DIRECTORIES = 1024
_MAX_OBSERVED = 1024
_MAX_CHILD_FOLDERS = 1024
_MAX_DIRECTORY_ITEMS = 16384


def _entry_count(listing):
    return sum(len(group) for group in listing[1].values())


class ScanState:
    """Raw cloud directory identities owned by one synchronization run."""

    def __init__(self):
        self.lock = threading.RLock()
        self.directories = OrderedDict()
        self.observed = OrderedDict()
        self.resolved_items = OrderedDict()
        self.download_urls = OrderedDict()
        self.child_folders = OrderedDict()
        self._item_count = 0
        self.revision = 0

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
            return dict(value[0]), [dict(item) for group in value[1].values() for item in group]

    def lookup(self, path, name):
        with self.lock:
            value = self.directories.get(path)
            if value is None:
                return None
            self.directories.move_to_end(path)
            return dict(value[0]), [dict(item) for item in value[1].get(name, [])]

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
            promoted = (dict(parent), current[1])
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
                matches = listing[1].get(name)
                if matches:
                    newest = sorted(matches, key=lambda item: item.get('updated_at') or '')[-1]
                    return dict(newest)
            resolved = self.resolved_items.get(path)
            if resolved is not None:
                self.resolved_items.move_to_end(path)
                return dict(resolved)
            return None

    def remember_source(self, path, item, revision=None):
        with self.lock:
            if revision is None or revision == self.revision:
                self.resolved_items[path] = dict(item)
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
            return folder

    def record(self, path, parent, entries, revision=None, *, path_resolved=True):
        with self.lock:
            # A listing started before a write must not erase that write.
            if revision is None or revision == self.revision:
                by_name = {}
                for item in entries:
                    by_name.setdefault(item['name'], []).append(dict(item))
                folders = {
                    name: group[0] for name, group in by_name.items()
                    if len(group) == 1 and group[0].get('type') == 'folder' and group[0].get('file_id')
                }
                if folders:
                    self.child_folders[path] = folders
                    self.child_folders.move_to_end(path)
                    while len(self.child_folders) > _MAX_CHILD_FOLDERS:
                        self.child_folders.popitem(last=False)
                else:
                    self.child_folders.pop(path, None)
                for key in list(self.resolved_items):
                    if (posixpath.dirname(key) or '/') == path:
                        del self.resolved_items[key]
                # An ID observed in a parent listing may still work after an external move.
                # It is a traversal hint, not proof of the destination path for uploads.
                self._drop_listing(self.directories, path)
                self._drop_listing(self.observed, path)
                target = self.directories if path_resolved else self.observed
                entry = (dict(parent), by_name)
                target[path] = entry
                target.move_to_end(path)
                self._item_count += _entry_count(entry)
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
            entry_item = dict(item, name=name)
            new_id = entry_item.get('file_id')
            for cache in (self.directories, self.observed):
                value = cache.get(parent_path)
                if value is not None:
                    old_group = value[1].get(name, ())
                    for old in old_group:
                        old_id = old.get('file_id')
                        if old_id and old_id != new_id:
                            self.download_urls.pop(old_id, None)
                    self._item_count = max(0, self._item_count - len(old_group)) + 1
                    value[1][name] = [dict(entry_item)]
            removed = self.resolved_items.pop(path, None)
            if removed and removed.get('file_id') and removed.get('file_id') != new_id:
                self.download_urls.pop(removed['file_id'], None)
            self.revision += 1

    def invalidate(self, path):
        with self.lock:
            self.take_child_folder(path)
            prefix = path.rstrip('/') + '/'
            for cache in (self.directories, self.observed):
                for key in list(cache):
                    if key == path or key.startswith(prefix):
                        _, by_name = self._drop_listing(cache, key)
                        for group in by_name.values():
                            for item in group:
                                if item.get('file_id'):
                                    self.download_urls.pop(item['file_id'], None)
            for key in list(self.child_folders):
                if key == path or key.startswith(prefix):
                    del self.child_folders[key]
            for key in list(self.resolved_items):
                if key == path or key.startswith(prefix):
                    removed = self.resolved_items.pop(key)
                    if removed.get('file_id'):
                        self.download_urls.pop(removed['file_id'], None)
            self.revision += 1
            return self.revision

    def remove(self, path):
        with self.lock:
            parent_path, name = posixpath.split(path)
            parent_path = parent_path or '/'
            for cache in (self.directories, self.observed):
                value = cache.get(parent_path)
                if value is not None:
                    removed_group = value[1].pop(name, ())
                    self._item_count = max(0, self._item_count - len(removed_group))
                    for removed in removed_group:
                        if removed.get('file_id'):
                            self.download_urls.pop(removed['file_id'], None)
            self.invalidate(path)
