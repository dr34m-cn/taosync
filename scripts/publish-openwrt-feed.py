"""Generate and publish OpenWrt opkg package feeds from built release bundles to Cloudflare R2.

Publishes per-channel, per-architecture opkg repositories under:
  <base_prefix>/openwrt/<stable|dev>/<arch>/
    - Packages
    - Packages.gz
    - Packages.sig  (when OPENWRT_USIGN_KEY is provided)
    - taosync_<ver>_all.ipk
    - taosync-abi-<arch>_1_<opkg-architecture>.ipk
    - luci-app-taosync_<ver>_all.ipk
    - luci-i18n-taosync-zh-cn_<ver>_all.ipk

When OPENWRT_USIGN_KEY is provided, also publishes the matching OpenWrt usign
public key at <base_prefix>/openwrt/taosync.pub and
<base_prefix>/openwrt/keys/<keyid>.
"""
import argparse
import base64
import gzip
import hashlib
import io
import os
from pathlib import Path
import re
import secrets
import shutil
import struct
import sys
import tarfile
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import importlib.util


def _load_publish_r2():
    spec = importlib.util.spec_from_file_location('publish_r2', Path(__file__).resolve().with_name('publish-r2.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_PUBLISH_R2 = _load_publish_r2()
BASE_PREFIX = _PUBLISH_R2.BASE_PREFIX
FEED_SUBPREFIX = 'openwrt'
FIXED_MTIME = 1700000000
OPENWRT_BUNDLE_RE = re.compile(r'^taoSync-(.+)-openwrt-([A-Za-z0-9-]+)\.tar\.gz$')
VERSIONED_IPK_RE = re.compile(r'^(?:taosync|luci-app-taosync|luci-i18n-taosync-zh-cn)_([^_]+)_all\.ipk$')
CORE_IPK_RE = re.compile(r'^taosync_([^_]+)_all\.ipk$')
DEFAULT_KEEP_VERSIONS = 2
USIGN_ALG = b'Ed'
USIGN_KDF = b'BK'


def parse_opkg_version(ver_str: str):
    """Parse an opkg version (v0.5.5, v0.5.5~7, or legacy 0.5.5~dev.build7-1)."""
    text = str(ver_str or '').strip()
    if not text:
        return None
    upstream = text.rsplit('-', 1)[0] if '-' in text else text
    match = re.fullmatch(r'[vV]?(\d+(?:\.\d+)*)(?:~(.+))?', upstream)
    if not match:
        return None
    core = tuple(int(part) for part in match.group(1).split('.'))
    pre = match.group(2)
    if pre is None:
        return core, True, 0
    num_match = re.search(r'(\d+)$', pre)
    return core, False, int(num_match.group(1)) if num_match else -1


def compare_opkg_versions(left: str, right: str):
    """Compare two opkg versions; returns -1, 0, 1 or None if unparseable."""
    parsed_l = parse_opkg_version(left)
    parsed_r = parse_opkg_version(right)
    if parsed_l is None or parsed_r is None:
        return None
    core_l, stable_l, build_l = parsed_l
    core_r, stable_r, build_r = parsed_r
    width = max(len(core_l), len(core_r))
    padded_l = core_l + (0,) * (width - len(core_l))
    padded_r = core_r + (0,) * (width - len(core_r))
    if padded_l != padded_r:
        return 1 if padded_l > padded_r else -1
    if stable_l != stable_r:
        return 1 if stable_l else -1
    if stable_l:
        return 0
    if build_l != build_r:
        return 1 if build_l > build_r else -1
    return 0


def _opkg_sort_key(ver_str: str):
    parsed = parse_opkg_version(ver_str)
    if parsed is None:
        return (0, (), 0, -1, str(ver_str))
    core, is_stable, build_num = parsed
    padded = core + (0,) * max(0, 6 - len(core))
    return (1, padded, 1 if is_stable else 0, build_num, str(ver_str))


def select_pruned_feed_files(existing_names, current_ipk_files, current_index_files, *, keep_versions=DEFAULT_KEEP_VERSIONS):
    """Choose obsolete filenames under one arch prefix to prune after uploading.

    Always keeps current IPKs (including taosync-abi-*), current index files, and
    the newest `keep_versions` distinct package versions' IPKs so clients reading
    a short-lived CDN-cached `Packages.gz` or stale local opkg list avoid 404s.
    """
    keep = set(current_ipk_files) | set(current_index_files)
    keep_limit = max(1, int(keep_versions))

    current_versions = set()
    for name in current_ipk_files:
        m = VERSIONED_IPK_RE.fullmatch(name)
        if m:
            current_versions.add(m.group(1))

    version_files = {}
    for name in existing_names:
        m = VERSIONED_IPK_RE.fullmatch(name)
        if m:
            version_files.setdefault(m.group(1), []).append(name)

    all_versions = set(version_files.keys()) | current_versions
    ordered_versions = sorted(all_versions, key=_opkg_sort_key, reverse=True)
    kept_versions = set(current_versions)
    for ver in ordered_versions:
        if len(kept_versions) >= keep_limit:
            break
        kept_versions.add(ver)

    for ver in kept_versions:
        keep.update(version_files.get(ver, ()))

    return [name for name in sorted(existing_names) if name not in keep]


def feed_channel(version: str) -> str:
    return _PUBLISH_R2.classify_version(version)


def feed_root_prefix(base_prefix: str = BASE_PREFIX) -> str:
    return f'{base_prefix.strip("/")}/{FEED_SUBPREFIX}/'


def feed_arch_prefix(version: str, arch: str, base_prefix: str = BASE_PREFIX) -> str:
    channel = feed_channel(version)
    if not re.fullmatch(r'[A-Za-z0-9-]+', arch or ''):
        raise ValueError(f'Invalid OpenWrt architecture: {arch!r}')
    return f'{feed_root_prefix(base_prefix)}{channel}/{arch}/'


def extract_ipk_control(ipk_path: Path) -> str:
    """Read the control file text from an OpenWrt .ipk archive."""
    with tarfile.open(ipk_path, mode='r:gz') as outer:
        ctrl_tar_member = None
        for name in ('./control.tar.gz', 'control.tar.gz'):
            try:
                ctrl_tar_member = outer.extractfile(name)
                if ctrl_tar_member is not None:
                    break
            except KeyError:
                continue
        if ctrl_tar_member is None:
            raise ValueError(f'Missing control.tar.gz inside {ipk_path}')
        ctrl_tar_bytes = ctrl_tar_member.read()

    with tarfile.open(fileobj=io.BytesIO(ctrl_tar_bytes), mode='r:gz') as ctrl_tar:
        ctrl_member = None
        for name in ('./control', 'control'):
            try:
                ctrl_member = ctrl_tar.extractfile(name)
                if ctrl_member is not None:
                    break
            except KeyError:
                continue
        if ctrl_member is None:
            raise ValueError(f'Missing control file inside {ipk_path}')
        return ctrl_member.read().decode('utf-8').replace('\r\n', '\n')


def format_package_stanza(ipk_path: Path) -> tuple[str, str]:
    """Build one opkg Packages index stanza and return (package_name, stanza_text)."""
    ipk_path = Path(ipk_path)
    raw = ipk_path.read_bytes()
    size = len(raw)
    sha256 = hashlib.sha256(raw).hexdigest()
    control_text = extract_ipk_control(ipk_path)

    pre_desc = []
    desc_lines = []
    in_desc = False
    pkg_name = ''
    for line in control_text.splitlines():
        if not line.strip() and not in_desc:
            continue
        if line.startswith('Package:'):
            pkg_name = line.split(':', 1)[1].strip()
        if line.startswith('Description:'):
            in_desc = True
            desc_lines.append(line)
            continue
        if in_desc:
            desc_lines.append(line)
            continue
        if line.startswith(('Filename:', 'Size:', 'SHA256sum:', 'MD5Sum:')):
            continue
        pre_desc.append(line)

    if not pkg_name:
        raise ValueError(f'Missing Package header in {ipk_path}')

    stanza_lines = list(pre_desc)
    stanza_lines.append(f'Filename: {ipk_path.name}')
    stanza_lines.append(f'Size: {size}')
    stanza_lines.append(f'SHA256sum: {sha256}')
    stanza_lines.extend(desc_lines)
    return pkg_name, '\n'.join(stanza_lines)


def _gzip_deterministic(data: bytes, *, mtime: int = FIXED_MTIME) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=buf, mtime=mtime) as gz:
        gz.write(data)
    return buf.getvalue()


def _ed25519_classes():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    from cryptography.hazmat.primitives import serialization

    return Ed25519PrivateKey, Ed25519PublicKey, serialization


def generate_usign_keypair(comment: str = 'TaoSync OpenWrt opkg feed key') -> dict[str, str]:
    """Generate an OpenWrt usign-compatible Ed25519 keypair."""
    Ed25519PrivateKey, _Ed25519PublicKey, serialization = _ed25519_classes()
    priv = Ed25519PrivateKey.generate()
    seed = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    fingerprint = secrets.token_bytes(8)
    keyid = fingerprint.hex()
    seckey64 = seed + pub
    salt = secrets.token_bytes(16)
    checksum = hashlib.sha512(seckey64).digest()[:8]
    sec_blob = USIGN_ALG + USIGN_KDF + struct.pack('>I', 0) + salt + checksum + fingerprint + seckey64
    pub_blob = USIGN_ALG + fingerprint + pub
    return {
        'keyid': keyid,
        'secret_key': f'untrusted comment: {comment} secret ({keyid})\n{base64.b64encode(sec_blob).decode("ascii")}\n',
        'public_key': f'untrusted comment: {comment} ({keyid})\n{base64.b64encode(pub_blob).decode("ascii")}\n',
    }


def load_usign_signing_key(raw_secret: str):
    """Parse an OpenWrt usign secret key or 64-hex Ed25519 seed.

    Returns (private_key, public_bytes, fingerprint_bytes, public_key_text).
    """
    Ed25519PrivateKey, _Ed25519PublicKey, serialization = _ed25519_classes()
    text = (raw_secret or '').strip()
    if not text:
        raise ValueError('Empty usign secret key')

    fingerprint = None
    seed = None
    expected_pub = None

    if re.fullmatch(r'[0-9a-fA-F]{64}', text):
        seed = bytes.fromhex(text)
    else:
        payload_lines = [
            line.strip() for line in text.splitlines()
            if line.strip() and not line.strip().startswith('untrusted comment:')
        ]
        if len(payload_lines) != 1:
            raise ValueError('Invalid usign secret key format')
        blob = base64.b64decode(payload_lines[0].rstrip('.'))
        if len(blob) == 104:
            pkalg = blob[0:2]
            kdfrounds = struct.unpack('>I', blob[4:8])[0]
            if pkalg != USIGN_ALG:
                raise ValueError(f'Unsupported usign algorithm: {pkalg!r}')
            if kdfrounds != 0:
                raise ValueError('Password-protected usign secret keys are not supported')
            checksum = blob[24:32]
            fingerprint = blob[32:40]
            seckey64 = blob[40:104]
            if checksum != hashlib.sha512(seckey64).digest()[:8]:
                raise ValueError('Invalid usign secret key checksum')
            seed = seckey64[:32]
            expected_pub = seckey64[32:64]
        elif len(blob) == 32:
            seed = blob
        else:
            raise ValueError(f'Unsupported usign secret key payload length: {len(blob)}')

    priv = Ed25519PrivateKey.from_private_bytes(seed)
    pub = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    if expected_pub is not None and expected_pub != pub:
        raise ValueError('usign secret key public component mismatch')
    if fingerprint is None:
        fingerprint = hashlib.sha256(pub).digest()[:8]
    keyid = fingerprint.hex()
    pub_blob = USIGN_ALG + fingerprint + pub
    pub_text = f'untrusted comment: TaoSync OpenWrt opkg public key ({keyid})\n{base64.b64encode(pub_blob).decode("ascii")}\n'
    return priv, pub, fingerprint, pub_text


def sign_packages_usign(packages_bytes: bytes, raw_secret: str) -> tuple[str, str, str]:
    """Sign uncompressed Packages bytes in OpenWrt usign format.

    Returns (keyid, public_key_text, signature_text).
    """
    priv, pub, fingerprint, pub_text = load_usign_signing_key(raw_secret)
    signature = priv.sign(packages_bytes)
    # Self-verify immediately so corrupt signatures can never be published.
    priv.public_key().verify(signature, packages_bytes)
    keyid = fingerprint.hex()
    sig_blob = USIGN_ALG + fingerprint + signature
    sig_text = f'untrusted comment: signed by TaoSync OpenWrt key {keyid}\n{base64.b64encode(sig_blob).decode("ascii")}\n'
    return keyid, pub_text, sig_text


def discover_openwrt_bundles(dist_dir: Path, version: str) -> dict[str, Path]:
    """Locate taoSync-<VERSION>-openwrt-<ARCH>.tar.gz archives under dist_dir."""
    dist_path = Path(dist_dir)
    if not dist_path.is_dir():
        raise FileNotFoundError(f'Missing dist directory: {dist_path}')
    found = {}
    prefix = f'taoSync-{version}-openwrt-'
    for entry in sorted(dist_path.iterdir()):
        if not entry.is_file() or not entry.name.startswith(prefix) or not entry.name.endswith('.tar.gz'):
            continue
        match = OPENWRT_BUNDLE_RE.fullmatch(entry.name)
        if not match or match.group(1) != version:
            continue
        arch = match.group(2)
        found[arch] = entry
    return found


def build_arch_feed_dir(bundle_path: Path, output_dir: Path, *, usign_secret: str | None = None) -> dict:
    """Extract IPKs from one OpenWrt release bundle and build Packages / Packages.gz (+ optional Packages.sig)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    ipk_files = []
    with tarfile.open(bundle_path, mode='r:gz') as tf:
        for member in tf.getmembers():
            if not member.isfile() or not member.name.endswith('.ipk'):
                continue
            base = Path(member.name).name
            if base != member.name.lstrip('./') or '..' in Path(member.name).parts:
                raise ValueError(f'Unsafe IPK path inside bundle {bundle_path}: {member.name!r}')
            extracted = tf.extractfile(member)
            if extracted is None:
                continue
            target = output_dir / base
            target.write_bytes(extracted.read())
            ipk_files.append(target)

    if not ipk_files:
        raise ValueError(f'No .ipk files found inside {bundle_path}')

    stanzas = [format_package_stanza(path) for path in ipk_files]
    stanzas.sort(key=lambda item: item[0])
    packages_text = '\n\n'.join(text for _name, text in stanzas) + '\n\n'
    packages_bytes = packages_text.encode('utf-8')
    (output_dir / 'Packages').write_bytes(packages_bytes)
    (output_dir / 'Packages.gz').write_bytes(_gzip_deterministic(packages_bytes))

    result = {
        'ipk_files': sorted(path.name for path in ipk_files),
        'index_files': ['Packages', 'Packages.gz'],
        'signed': False,
        'keyid': None,
        'public_key': None,
    }
    if usign_secret and usign_secret.strip():
        keyid, pub_text, sig_text = sign_packages_usign(packages_bytes, usign_secret)
        (output_dir / 'Packages.sig').write_text(sig_text, encoding='utf-8')
        result['index_files'].append('Packages.sig')
        result['signed'] = True
        result['keyid'] = keyid
        result['public_key'] = pub_text
    return result


def publish_openwrt_feed_to_r2(
    dist_dir,
    version,
    *,
    endpoint,
    bucket,
    access_key_id,
    secret_access_key,
    base_prefix=BASE_PREFIX,
    usign_secret=None,
    keep_versions=DEFAULT_KEEP_VERSIONS,
    allow_downgrade=False,
):
    """Build per-arch OpenWrt opkg feeds from dist_dir bundles and sync them to Cloudflare R2."""
    channel = feed_channel(version)
    bundles = discover_openwrt_bundles(Path(dist_dir), version)
    if not bundles:
        raise ValueError(f'No OpenWrt .tar.gz bundles found for {version} in {dist_dir}')

    endpoint = endpoint.strip().rstrip('/')
    bucket = bucket.strip().strip('/')
    if not endpoint.startswith('https://') or not bucket:
        raise ValueError('R2_ENDPOINT (https://...) and R2_BUCKET are required')
    if not access_key_id or not secret_access_key:
        raise ValueError('R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are required')

    env = _PUBLISH_R2._aws_env(access_key_id, secret_access_key)
    stage_root = Path(tempfile.mkdtemp(prefix='taosync-opkg-feed-'))
    published_prefixes = []
    public_key_info = None
    try:
        # Stage all architectures locally and inspect live remote objects first so we can
        # refuse downgrades before mutating any index and upload the signing public key
        # before any Packages.sig referencing it goes live.
        staged = []
        for arch, bundle_path in sorted(bundles.items()):
            arch_dir = stage_root / channel / arch
            meta = build_arch_feed_dir(bundle_path, arch_dir, usign_secret=usign_secret)
            if meta['signed']:
                public_key_info = (meta['keyid'], meta['public_key'])

            prefix = feed_arch_prefix(version, arch, base_prefix=base_prefix)
            existing = _PUBLISH_R2.list_objects(bucket, endpoint, prefix, env)
            existing_names = []
            for item in existing:
                key = item.get('Key') if isinstance(item, dict) else None
                if not isinstance(key, str) or not key.startswith(prefix):
                    continue
                rel = key[len(prefix):]
                if rel and '/' not in rel:
                    existing_names.append(rel)

            target_pkg_ver = next(
                (m.group(1) for name in meta['ipk_files'] if (m := CORE_IPK_RE.fullmatch(name))),
                None,
            )
            if not allow_downgrade and target_pkg_ver:
                newer = []
                for rel in existing_names:
                    m = CORE_IPK_RE.fullmatch(rel)
                    if not m:
                        continue
                    cmp = compare_opkg_versions(m.group(1), target_pkg_ver)
                    if cmp is not None and cmp > 0:
                        newer.append(m.group(1))
                if newer:
                    highest = sorted(newer, key=_opkg_sort_key, reverse=True)[0]
                    raise ValueError(
                        f'Refusing to downgrade OpenWrt feed {prefix} from {highest} to {target_pkg_ver}'
                    )

            staged.append((arch, arch_dir, meta, prefix, existing_names))

        # Pass 0: publish public signing key before any Packages.sig referencing it.
        if public_key_info is not None:
            keyid, pub_text = public_key_info
            pub_file = stage_root / 'taosync.pub'
            pub_file.write_text(pub_text, encoding='utf-8')
            root_prefix = feed_root_prefix(base_prefix)
            for target_key in (f'{root_prefix}taosync.pub', f'{root_prefix}keys/{keyid}'):
                _PUBLISH_R2._run_aws([
                    's3', 'cp', str(pub_file), f's3://{bucket}/{target_key}',
                    '--endpoint-url', endpoint,
                    '--content-type', 'text/plain; charset=utf-8',
                    '--cache-control', 'public, max-age=3600',
                    '--no-progress',
                ], env)

        index_content_types = {
            'Packages': 'text/plain; charset=utf-8',
            'Packages.gz': 'application/gzip',
            'Packages.sig': 'text/plain; charset=utf-8',
        }
        for arch, arch_dir, meta, prefix, existing_names in staged:
            destination = f's3://{bucket}/{prefix}'
            print(f'Uploading OpenWrt opkg feed ({arch}) -> {destination}')

            # Pass 1: upload immutable versioned .ipk files before updating index metadata.
            _PUBLISH_R2._run_aws([
                's3', 'sync', str(arch_dir), destination,
                '--endpoint-url', endpoint,
                '--exclude', '*',
                '--include', '*.ipk',
                '--cache-control', 'public, max-age=86400',
                '--no-progress',
            ], env)

            # Pass 2: upload Packages / Packages.gz (/ Packages.sig) unconditionally with short CDN TTL.
            for index_name in meta['index_files']:
                _PUBLISH_R2._run_aws([
                    's3', 'cp', str(arch_dir / index_name), f'{destination}{index_name}',
                    '--endpoint-url', endpoint,
                    '--content-type', index_content_types[index_name],
                    '--cache-control', 'public, max-age=60',
                    '--no-progress',
                ], env)

            # Pass 3: prune older .ipk versions beyond keep_versions (and stale Packages.sig when unsigned).
            to_prune = select_pruned_feed_files(
                existing_names,
                meta['ipk_files'],
                meta['index_files'],
                keep_versions=keep_versions,
            )
            for rel in to_prune:
                print(f'Pruning obsolete opkg feed file: s3://{bucket}/{prefix}{rel}')
                _PUBLISH_R2._run_aws([
                    's3', 'rm', f's3://{bucket}/{prefix}{rel}',
                    '--endpoint-url', endpoint,
                ], env)

            published_prefixes.append(prefix)
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)

    return published_prefixes


def main(argv=None):
    parser = argparse.ArgumentParser(description='Generate and publish OpenWrt opkg feed to Cloudflare R2.')
    parser.add_argument('dist_dir', nargs='?', help='Directory containing taoSync-<VERSION>-openwrt-<ARCH>.tar.gz files')
    parser.add_argument('version', nargs='?', help='TaoSync release version tag (e.g. v0.5.5)')
    parser.add_argument('--generate-usign-key', action='store_true', help='Generate a new OpenWrt usign Ed25519 keypair and exit')
    parser.add_argument('--local-output', help='Build the opkg feed locally into this directory instead of uploading to R2')
    parser.add_argument('--keep-versions', type=int, default=DEFAULT_KEEP_VERSIONS, help='Number of recent .ipk versions to keep per arch (default: 2)')
    parser.add_argument('--allow-downgrade', action='store_true', help='Allow publishing an older version over a newer live feed')
    args = parser.parse_args(argv)

    if args.generate_usign_key:
        pair = generate_usign_keypair()
        print(f'Key ID: {pair["keyid"]}')
        print('=== Public Key (taosync.pub) ===')
        print(pair['public_key'], end='')
        print('=== Secret Key (store in GitHub Secret OPENWRT_USIGN_KEY) ===')
        print(pair['secret_key'], end='')
        return 0

    if not args.dist_dir or not args.version:
        parser.error('dist_dir and version are required unless --generate-usign-key is used')

    usign_secret = os.environ.get('OPENWRT_USIGN_KEY', '').strip() or None
    if args.local_output:
        channel = feed_channel(args.version)
        bundles = discover_openwrt_bundles(Path(args.dist_dir), args.version)
        if not bundles:
            raise SystemExit(f'No OpenWrt bundles found for {args.version} in {args.dist_dir}')
        out_root = Path(args.local_output)
        pub_written = False
        for arch, bundle_path in sorted(bundles.items()):
            meta = build_arch_feed_dir(bundle_path, out_root / channel / arch, usign_secret=usign_secret)
            if meta['signed'] and not pub_written:
                (out_root / 'taosync.pub').write_text(meta['public_key'], encoding='utf-8')
                (out_root / 'keys').mkdir(parents=True, exist_ok=True)
                (out_root / 'keys' / meta['keyid']).write_text(meta['public_key'], encoding='utf-8')
                pub_written = True
            print(f'Built local opkg feed: {out_root / channel / arch} ({len(meta["ipk_files"])} packages)')
        return 0

    publish_openwrt_feed_to_r2(
        args.dist_dir,
        args.version,
        endpoint=os.environ.get('R2_ENDPOINT', ''),
        bucket=os.environ.get('R2_BUCKET', ''),
        access_key_id=os.environ.get('R2_ACCESS_KEY_ID', ''),
        secret_access_key=os.environ.get('R2_SECRET_ACCESS_KEY', ''),
        usign_secret=usign_secret,
        keep_versions=args.keep_versions,
        allow_downgrade=args.allow_downgrade,
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
