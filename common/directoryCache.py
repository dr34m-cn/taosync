"""Complete directory listings. Cloud parent IDs reconcile cache edits, never authorize I/O."""

import json
import posixpath
import sqlite3
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar

from common import sqlBase


source_listing = ContextVar('source_listing', default=False)
cloud_listing = ContextVar('cloud_listing', default=None)
SCHEMA = ('create table if not exists storage_directory_cache('
          'mountId integer not null, path text not null, scanned real not null, '
          'strict integer not null, sourceReady integer not null, entries text not null, cloud text, folderId text, '
          'primary key(mountId,path)) without rowid')


def _norm(path):
    return path.rstrip('/') or '/'


class DirectoryCache:
    _MAX_INDEX_PATHS = 8192
    _MAX_INDEX_DIRS = 16384

    def __init__(self, persistent=False):
        self.lock = threading.RLock()
        self.revision = 0
        self._active = []
        self.persistent = persistent
        self._index_db = None
        self._cached_paths = {}
        self._ancestor_counts = {}
        self._known_dirs = {}
        self._known_dir_count = {}
        self._mount_epoch = {}
        if not persistent:
            self.db = sqlite3.connect(':memory:', check_same_thread=False)
            self.db.execute(SCHEMA)

    def _sync_index_db(self):
        if not self.persistent:
            return
        db_name = sqlBase.getConfig()['db']['dbname']
        if self._index_db != db_name:
            self._index_db = db_name
            self._cached_paths.clear()
            self._ancestor_counts.clear()
            self._known_dirs.clear()
            self._known_dir_count.clear()
            self._mount_epoch.clear()

    def _clear_mount_index(self, mid):
        self._cached_paths.pop(mid, None)
        self._ancestor_counts.pop(mid, None)
        self._known_dirs.pop(mid, None)
        self._known_dir_count.pop(mid, None)
        self._mount_epoch.pop(mid, None)

    @staticmethod
    def _strict_ancestors(path):
        ancestors = []
        current = path
        while current != '/':
            current = posixpath.dirname(current) or '/'
            ancestors.append(current)
        return ancestors

    def _ensure_mount_index(self, conn, mid):
        if mid in self._cached_paths:
            return
        rows = conn.execute(
            'select path from storage_directory_cache where mountId=? limit ?',
            (mid, self._MAX_INDEX_PATHS + 1),
        ).fetchall()
        if len(rows) > self._MAX_INDEX_PATHS:
            self._cached_paths[mid] = None
            return
        paths = set()
        anc = {}
        for (p,) in rows:
            paths.add(p)
            for gp in self._strict_ancestors(p):
                anc[gp] = anc.get(gp, 0) + 1
        self._cached_paths[mid] = paths
        self._ancestor_counts[mid] = anc
        self._known_dirs[mid] = {}
        self._known_dir_count[mid] = 0

    def _index_add_path(self, mid, path, entries=None):
        paths = self._cached_paths.get(mid)
        if paths is None:
            return
        if path not in paths:
            if len(paths) >= self._MAX_INDEX_PATHS:
                self._cached_paths[mid] = None
                self._ancestor_counts.pop(mid, None)
                self._known_dirs.pop(mid, None)
                self._known_dir_count.pop(mid, None)
                return
            paths.add(path)
            anc = self._ancestor_counts[mid]
            for gp in self._strict_ancestors(path):
                anc[gp] = anc.get(gp, 0) + 1
        if entries is not None:
            known = self._known_dirs[mid]
            old = known.pop(path, None)
            if old:
                self._known_dir_count[mid] -= len(old)
            if any(item.get('is_dir') for item in entries):
                fold_counts = {}
                for item in entries:
                    cf = item['name'].casefold()
                    fold_counts[cf] = fold_counts.get(cf, 0) + 1
                safe_dirs = {
                    item['name']
                    for item in entries
                    if item.get('is_dir') and fold_counts.get(item['name'].casefold()) == 1
                }
                if safe_dirs and self._known_dir_count[mid] + len(safe_dirs) <= self._MAX_INDEX_DIRS:
                    known[path] = safe_dirs
                    self._known_dir_count[mid] += len(safe_dirs)

    def _index_add_dir(self, mid, parent, name):
        paths = self._cached_paths.get(mid)
        if paths is None or parent not in paths:
            return
        known = self._known_dirs[mid]
        bucket = known.get(parent)
        if bucket is not None and name in bucket:
            return
        if self._known_dir_count[mid] >= self._MAX_INDEX_DIRS:
            return
        if bucket is None:
            bucket = set()
            known[parent] = bucket
        bucket.add(name)
        self._known_dir_count[mid] += 1

    def _index_discard_dir(self, mid, parent, name):
        known = self._known_dirs.get(mid)
        if not known:
            return
        bucket = known.get(parent)
        if bucket and name in bucket:
            bucket.discard(name)
            self._known_dir_count[mid] -= 1
            if not bucket:
                known.pop(parent, None)

    def _index_remove_path(self, mid, path):
        paths = self._cached_paths.get(mid)
        if paths is None or path not in paths:
            return
        paths.discard(path)
        anc = self._ancestor_counts[mid]
        for gp in self._strict_ancestors(path):
            count = anc.get(gp, 0) - 1
            if count <= 0:
                anc.pop(gp, None)
            else:
                anc[gp] = count
        old = self._known_dirs[mid].pop(path, None)
        if old:
            self._known_dir_count[mid] -= len(old)

    def _index_remove_subtree(self, mid, prefix):
        paths = self._cached_paths.get(mid)
        if paths is None:
            return
        if prefix == '/':
            paths.clear()
            self._ancestor_counts[mid].clear()
            self._known_dirs[mid].clear()
            self._known_dir_count[mid] = 0
            return
        base = prefix + '/'
        victims = [p for p in paths if p == prefix or p.startswith(base)]
        for p in victims:
            self._index_remove_path(mid, p)

    @contextmanager
    def scan(self, mount, path):
        if mount.get('cacheDays', 30) == 0:
            yield None
            return
        token = [mount['id'], _norm(path), False]
        with self.lock:
            self._active.append(token)
        try:
            yield token
        finally:
            with self.lock:
                try:
                    self._active.remove(token)
                except ValueError:
                    pass

    def _active_matches(self, mid, path, kind):
        if path == '/':
            return any(token[0] == mid for token in self._active)
        parent, _ = posixpath.split(path)
        prefix = path + '/'
        for token in self._active:
            if token[0] != mid:
                continue
            active_path = token[1]
            if active_path == parent:
                return True
            if kind != 'directory' and (active_path == path or active_path.startswith(prefix)):
                return True
            if kind != 'delete' and parent.startswith(active_path.rstrip('/') + '/'):
                return True
        return False

    def _can_skip_change(self, mid, path, kind):
        paths = self._cached_paths.get(mid)
        if paths is None:
            return False
        if self._active_matches(mid, path, kind):
            return False
        if path == '/':
            return not paths
        parent, name = posixpath.split(path)
        if kind != 'directory' and (path in paths or path in self._ancestor_counts[mid]):
            return False
        if kind == 'unknown':
            return parent not in paths
        known = self._known_dirs[mid]
        if parent in paths:
            if not (kind == 'directory' and name in known.get(parent, ())):
                return False
        if kind != 'delete':
            current = parent
            while current != '/':
                gp, child = posixpath.split(current)
                if gp in paths and child not in known.get(gp, ()):
                    return False
                current = gp
        return True

    def _invalidate_active(self, mid, path, kind):
        if path == '/':
            for token in self._active:
                if token[0] == mid:
                    token[2] = True
            return
        parent, _ = posixpath.split(path)
        prefix = path + '/'
        for token in self._active:
            if token[0] != mid:
                continue
            active_path = token[1]
            if active_path == parent:
                token[2] = True
            elif kind != 'directory' and (active_path == path or active_path.startswith(prefix)):
                token[2] = True
            elif kind != 'delete' and parent.startswith(active_path.rstrip('/') + '/'):
                token[2] = True

    def _run(self, mount, action):
        if mount.get('cacheDays', 30) == 0:
            return None
        def transact(conn):
            mid = mount['id']
            days = mount.get('cacheDays', 30)
            epoch = mount.get('cacheEpoch', 1)
            if self.persistent:
                row = conn.execute('select cacheDays,cacheEpoch from storage_mount where id=?',
                                   (mid,)).fetchone()
                if not row or row[1] != epoch:
                    self._clear_mount_index(mid)
                    return None
                days = row[0]
            if days == 0:
                self._clear_mount_index(mid)
                return None
            if self._mount_epoch.get(mid) != epoch:
                self._clear_mount_index(mid)
                self._mount_epoch[mid] = epoch
            try:
                with conn:
                    return action(conn, days)
            except Exception:
                self._clear_mount_index(mid)
                raise
        with self.lock:
            self._sync_index_db()
            return sqlBase.connect_sql(transact)() if self.persistent else transact(self.db)

    def read(self, mount, path, strict=False, source=False):
        path = _norm(path)
        def action(conn, days):
            mid = mount['id']
            row = conn.execute('select scanned,strict,sourceReady,entries from storage_directory_cache '
                               'where mountId=? and path=?', (mid, path)).fetchone()
            if row is None:
                self._index_remove_path(mid, path)
                return None
            if days > 0 and time.time() - row[0] >= days * 86400:
                conn.execute('delete from storage_directory_cache where mountId=? and path=?', (mid, path))
                self._index_remove_path(mid, path)
                return None
            if (not strict or row[1]) and (not source or row[2]):
                return json.loads(row[3])
        return self._run(mount, action)

    def record(self, mount, path, entries, strict, revision, identity=None):
        if mount.get('cacheDays', 30) == 0:
            return
        path = _norm(path)
        payload = json.dumps(entries, ensure_ascii=False)
        def action(conn, days):
            fresh = self.revision == revision if isinstance(revision, int) else (bool(revision) and not revision[2])
            if fresh:
                mid = mount['id']
                self._ensure_mount_index(conn, mid)
                conn.execute('insert or replace into storage_directory_cache values(?,?,?,?,?,?,?,?)',
                             (mid, path, time.time(), strict, 1, payload,
                              *(identity or (None, None))))
                self._index_add_path(mid, path, entries)
        self._run(mount, action)

    def cloudAliasPath(self, source, path, other):
        """Map different roots on a known shared drive using previously listed folders, without I/O to the drive."""
        path = _norm(path)
        def locate(conn):
            def path_of(mount, folder):
                row = conn.execute('select path from storage_directory_cache where mountId=? and folderId=? limit 1',
                                   (mount['id'], folder)).fetchone()
                return row[0] if row else None

            def relative(parent, child):
                if child == parent or parent.startswith(child.rstrip('/') + '/'):
                    return '/'
                prefix = parent.rstrip('/') + '/'
                return '/' + child[len(prefix):] if child.startswith(prefix) else None

            root = path_of(source, other['config'].get('root_folder_id') or 'root')
            if root is not None:
                return relative(root, path)
            root = path_of(other, source['config'].get('root_folder_id') or 'root')
            if root is not None:
                return posixpath.join(root, path.lstrip('/')).rstrip('/') or '/'
            # Two independently listed subtrees can intersect even if their roots were never scanned.
            at = path
            while at != '/':
                row = conn.execute('select b.path from storage_directory_cache a join storage_directory_cache b '
                                   'on a.cloud=b.cloud and a.folderId=b.folderId where a.mountId=? and a.path=? '
                                   'and b.mountId=? limit 1', (source['id'], at, other['id'])).fetchone()
                if row:
                    return posixpath.join(row[0], path[len(at):].strip('/')).rstrip('/') or '/'
                at = posixpath.dirname(at)
            return '/'  # No reliable mapping: do not return a potentially stale alias.
        with self.lock:
            return sqlBase.connect_sql(locate)() if self.persistent else locate(self.db)

    def cloudMkdir(self, cloud, folderId, name):
        # Match actual listed parent IDs across aliases. Draft picker paths are not authoritative.
        def find_affected(conn):
            if not self.persistent:
                rows = conn.execute('select mountId,path,1 from storage_directory_cache '
                                    'where cloud=? and folderId=?', (cloud, folderId)).fetchall()
                return rows, []
            rows = conn.execute('select c.mountId,c.path,m.cacheEpoch from storage_directory_cache c '
                                'join storage_mount m on c.mountId=m.id where c.cloud=? and c.folderId=?',
                                (cloud, folderId)).fetchall()
            crypt_rows = []
            if rows:
                mount_ids = sorted({mid for mid, _, _ in rows})
                placeholders = ','.join('?' for _ in mount_ids)
                crypt_rows = conn.execute(
                    f"select id,cacheEpoch,config from storage_mount where driverType='crypt' "
                    f"and json_extract(config,'$.target_mount_id') in ({placeholders})",
                    mount_ids,
                ).fetchall()
            return rows, crypt_rows

        with self.lock:
            self.revision += 1
            for token in self._active:
                token[2] = True
            rows, crypt_rows = sqlBase.connect_sql(find_affected)() if self.persistent else find_affected(self.db)
            created_by_mount = {}
            for mid, path, epoch in rows:
                created = _norm(posixpath.join(path, name))
                created_by_mount.setdefault(mid, []).append(created)
                self.change({'id': mid, 'cacheEpoch': epoch}, created, 'directory')
            if crypt_rows:
                from service.storage.pathIdentity import virtual_paths_overlap
                for cid, cepoch, raw_cfg in crypt_rows:
                    try:
                        cfg = json.loads(raw_cfg or '{}')
                    except (TypeError, ValueError):
                        continue
                    base = cfg.get('target_path', '/')
                    if any(virtual_paths_overlap(created, base, case_sensitive=False)
                           for created in created_by_mount.get(cfg.get('target_mount_id'), ())):
                        self.change({'id': cid, 'cacheEpoch': cepoch}, '/', 'unknown')

    def change(self, mount, path, kind, size=None):
        """Patch only an already-listed parent. Never mark a partial listing as complete."""
        if mount.get('cacheDays', 30) == 0:
            return
        path = _norm(path)
        mid = mount['id']
        epoch = mount.get('cacheEpoch', 1)
        with self.lock:
            self._sync_index_db()
            if self._mount_epoch.get(mid) == epoch and self._can_skip_change(mid, path, kind):
                self.revision += 1
                return

        def action(conn, days):
            self._ensure_mount_index(conn, mid)
            self.revision += 1
            self._invalidate_active(mid, path, kind)
            paths = self._cached_paths.get(mid)

            def forget_subtree(prefix):
                if paths is not None and prefix != '/':
                    if prefix not in paths and prefix not in self._ancestor_counts[mid]:
                        return
                if prefix == '/':
                    conn.execute('delete from storage_directory_cache where mountId=?', (mid,))
                else:
                    base = prefix + '/'
                    conn.execute('delete from storage_directory_cache where mountId=? and '
                                 '(path=? or (path>=? and path<?))', (mid, prefix, base, prefix + '0'))
                self._index_remove_subtree(mid, prefix)

            def patch(parent, name, change):
                if paths is not None:
                    if parent not in paths:
                        return
                    if change == 'directory' and name in self._known_dirs[mid].get(parent, ()):
                        return
                row = conn.execute('select entries from storage_directory_cache where mountId=? and path=?',
                                   (mid, parent)).fetchone()
                if row is None:
                    self._index_remove_path(mid, parent)
                    return
                entries = json.loads(row[0])
                if any(item['name'] != name and item['name'].casefold() == name.casefold() for item in entries):
                    # Case-only collisions behave differently across filesystems; re-list cleanly.
                    conn.execute('delete from storage_directory_cache where mountId=? and path=?', (mid, parent))
                    self._index_remove_path(mid, parent)
                    return
                matches = [item for item in entries if item['name'] == name]
                if change == 'directory' and len(matches) == 1 and matches[0]['is_dir']:
                    self._index_add_dir(mid, parent, name)
                    return
                entries = [item for item in entries if item['name'] != name]
                if change != 'delete':
                    folder = change == 'directory'
                    entries.append({'name': name, 'is_dir': folder, 'size': None if folder else size})
                entries.sort(key=lambda item: (not item['is_dir'], item['name'].casefold()))
                conn.execute('update storage_directory_cache set entries=?, '
                             'sourceReady=case when ? then 0 else sourceReady end where mountId=? and path=?',
                             (json.dumps(entries, ensure_ascii=False), change == 'file', mid, parent))
                if change == 'directory':
                    self._index_add_dir(mid, parent, name)
                else:
                    self._index_discard_dir(mid, parent, name)

            if path == '/':
                forget_subtree(path)
                return
            parent, name = posixpath.split(path)
            if kind != 'directory':
                forget_subtree(path)
            if kind == 'unknown':
                if paths is None or parent in paths:
                    conn.execute('delete from storage_directory_cache where mountId=? and path=?', (mid, parent))
                    self._index_remove_path(mid, parent)
                return
            patch(parent, name, kind)
            if kind != 'delete':
                # mkdir and uploads may have created missing ancestors along the way.
                while parent != '/':
                    parent, name = posixpath.split(parent)
                    patch(parent, name, 'directory')
        self._run(mount, action)


storedListings = DirectoryCache(persistent=True)
