import hashlib
import json
import re


_HASH_LENGTHS = {'md5': 32, 'sha1': 40, 'sha256': 64, 'sha512': 128}
_HEX_RE = re.compile('[0-9a-fA-F]+')
_FINGERPRINT_ENCODE = json.JSONEncoder(
    ensure_ascii=True,
    sort_keys=True,
    separators=(",", ":"),
    default=str,
).encode


def contentHashes(metadata):
    """Normalize explicitly labelled backend whole-file hashes; opaque version markers are not digests."""
    raw = metadata.get('contentHashes')
    if not raw:
        return {}
    valid = {}
    for key, value in raw.items():
        algorithm = str(key).lower().replace('-', '')
        length = _HASH_LENGTHS.get(algorithm)
        if length and isinstance(value, str) and len(value) == length and _HEX_RE.fullmatch(value):
            valid[algorithm] = value.lower()
    return valid


def contentHashesDiffer(source, target):
    sourceHashes = source.get('contentHashes', {})
    targetHashes = target.get('contentHashes', {})
    return any(sourceHashes[key] != targetHashes[key] for key in sourceHashes.keys() & targetHashes.keys())


def fileFingerprint(namespace, *components):
    """Build an opaque, deterministic version marker from backend metadata."""
    if not any(component not in (None, "", {}, []) for component in components):
        return None
    payload = _FINGERPRINT_ENCODE([str(namespace), *components]).encode("utf-8")
    return "{}:sha256:{}".format(
        namespace, hashlib.sha256(payload).hexdigest()
    )
