from collections.abc import Mapping


class SnapshotEntry(Mapping):
    """Compact read-only mapping for source snapshot entries.

    Stores a single lowercase SHA-1 digest (the common Aliyun Drive case) as a
    20-byte ``bytes`` object instead of a per-file dict, saving ~260 bytes per
    entry while preserving standard mapping semantics.
    """

    __slots__ = ('path', 'isDir', 'size', 'fingerprint', '_hashes')

    def __init__(self, path, isDir, size, fingerprint=None, contentHashes=None):
        self.path = path
        self.isDir = isDir
        self.size = size
        self.fingerprint = fingerprint
        self._hashes = self._packHashes(contentHashes)

    @staticmethod
    def _packHashes(contentHashes):
        if not contentHashes:
            return None
        if len(contentHashes) == 1:
            sha1 = contentHashes.get('sha1')
            if isinstance(sha1, str) and len(sha1) == 40 and sha1 == sha1.lower():
                try:
                    return bytes.fromhex(sha1)
                except ValueError:
                    pass
        return dict(contentHashes)

    @property
    def contentHashes(self):
        hashes = self._hashes
        if hashes is None:
            return None
        if isinstance(hashes, bytes):
            return {'sha1': hashes.hex()}
        return hashes

    def __getitem__(self, key):
        if key == 'path':
            return self.path
        if key == 'isDir':
            return self.isDir
        if key == 'size':
            return self.size
        if key == 'fingerprint' and self.fingerprint is not None:
            return self.fingerprint
        if key == 'contentHashes' and self._hashes is not None:
            return self.contentHashes
        raise KeyError(key)

    def get(self, key, default=None):
        if key == 'path':
            return self.path
        if key == 'isDir':
            return self.isDir
        if key == 'size':
            return self.size
        if key == 'fingerprint':
            return self.fingerprint if self.fingerprint is not None else default
        if key == 'contentHashes':
            return self.contentHashes if self._hashes is not None else default
        return default

    def __iter__(self):
        yield 'path'
        yield 'isDir'
        yield 'size'
        if self.fingerprint is not None:
            yield 'fingerprint'
        if self._hashes is not None:
            yield 'contentHashes'

    def __len__(self):
        return 3 + (self.fingerprint is not None) + (self._hashes is not None)

    def __eq__(self, other):
        if isinstance(other, SnapshotEntry):
            return (
                self.path == other.path
                and self.isDir == other.isDir
                and self.size == other.size
                and self.fingerprint == other.fingerprint
                and self._hashes == other._hashes
            )
        return super().__eq__(other)
