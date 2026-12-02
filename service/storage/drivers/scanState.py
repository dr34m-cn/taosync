import posixpath
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar


scanning_child = ContextVar('scanning_child', default=False)
_MAX_RESOLVED_ITEMS = 512
_MAX_DOWNLOAD_URLS = 256


class ScanState:
    """Raw cloud directory identities owned by one synchronization run."""

    def __init__(self):
        self.lock = threading.RLock()
        self.directories = {}
        self.observed = {}
        self.resolved_items = OrderedDict()
        self.download_urls = OrderedDict()
        self.child_folders = {}
        self.revision = 0

    def get(self, path):
        with self.lock:
            value = self.directories.get(path)
            if value is None:
                return None
            return dict(value[0]), [dict(item) for group in value[1].values() for item in group]

    def lookup(self, path, name):
        with self.lock:
            value = self.directories.get(path)
            if value is None:
                return None
            return dict(value[0]), [dict(item) for item in value[1].get(name, [])]

    def get_observed(self, path):
        with self.lock:
            value = self.observed.get(path)
            if value is None:
                return None
            return dict(value[0]), value

    def promote_observed(self, path, parent, expected_entry):
        with self.lock:
            current = self.observed.get(path)
            if current is not expected_entry:
                return False
            self.observed.pop(path)
            self.directories[path] = (dict(parent), current[1])
            return True

    def lookup_source(self, path):
        parent_path, name = posixpath.split(path)
        parent_path = parent_path or '/'
        with self.lock:
            listing = self.directories.get(parent_path) or self.observed.get(parent_path)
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
            return self.child_folders.get(parent, {}).pop(name, None)

    def record(self, path, parent, entries, revision=None, *, path_resolved=True):
        with self.lock:
            # A listing started before a write must not erase that write.
            if revision is None or revision == self.revision:
                by_name = {}
                for item in entries:
                    by_name.setdefault(item['name'], []).append(dict(item))
                self.child_folders[path] = {
                    name: group[0] for name, group in by_name.items()
                    if len(group) == 1 and group[0].get('type') == 'folder' and group[0].get('file_id')
                }
                for key in list(self.resolved_items):
                    if (posixpath.dirname(key) or '/') == path:
                        del self.resolved_items[key]
                # An ID observed in a parent listing may still work after an external move.
                # It is a traversal hint, not proof of the destination path for uploads.
                if path_resolved:
                    self.observed.pop(path, None)
                    self.directories[path] = (dict(parent), by_name)
                else:
                    self.directories.pop(path, None)
                    self.observed[path] = (dict(parent), by_name)

    def put(self, path, item):
        with self.lock:
            parent_path, name = posixpath.split(path)
            parent_path = parent_path or '/'
            self.child_folders.get(parent_path, {}).pop(name, None)
            entry_item = dict(item, name=name)
            new_id = entry_item.get('file_id')
            for cache in (self.directories, self.observed):
                value = cache.get(parent_path)
                if value is not None:
                    for old in value[1].get(name, ()):
                        old_id = old.get('file_id')
                        if old_id and old_id != new_id:
                            self.download_urls.pop(old_id, None)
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
                        _, by_name = cache.pop(key)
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
                    for removed in value[1].pop(name, ()):
                        if removed.get('file_id'):
                            self.download_urls.pop(removed['file_id'], None)
            self.invalidate(path)
