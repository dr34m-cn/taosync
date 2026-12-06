"""Build OpenWrt IPK packages (taosync, luci-app-taosync, luci-i18n-taosync-zh-cn) and release bundle.

Produces standard OpenWrt opkg .ipk archives (POSIX tar.gz containing
./debian-binary, ./control.tar.gz, and ./data.tar.gz) and compiles Gettext .po
translations into LuCI binary .lmo catalogs matching OpenWrt's po2lmo.c.
"""
import argparse
import gzip
import io
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apiServer.trust_manifest import LABEL

MASK32 = 0xFFFFFFFF
FIXED_MTIME = 1700000000

ARCH_UNAME_PATTERNS = {
    'amd64': ('x86_64',),
    'arm64': ('aarch64', 'arm64'),
    'arm-v7': ('armv7*',),
    '386': ('i386', 'i486', 'i586', 'i686'),
    'arm-v6': ('armv6*',),
}

# opkg matches package architecture names exactly, including the CPU variant.
# Covers official OpenWrt 24.10 targets plus common 21.02-23.05 / derivative variants.
OPKG_ARCHITECTURES = {
    'amd64': ('x86_64',),
    '386': ('i386_pentium', 'i386_pentium-mmx', 'i386_pentium4', 'i386_geode'),
    'arm64': (
        'aarch64_generic', 'aarch64_armv8-a', 'aarch64_cortex-a53',
        'aarch64_cortex-a55', 'aarch64_cortex-a72', 'aarch64_cortex-a76',
    ),
    'arm-v6': ('arm_arm1176jzf-s_vfp',),
    'arm-v7': (
        'arm_cortex-a5_vfpv4', 'arm_cortex-a7', 'arm_cortex-a7_neon',
        'arm_cortex-a7_neon-vfpv4', 'arm_cortex-a7_vfpv4', 'arm_cortex-a8_vfpv3',
        'arm_cortex-a9', 'arm_cortex-a9_neon', 'arm_cortex-a9_vfpv3',
        'arm_cortex-a9_vfpv3-d16', 'arm_cortex-a15_neon-vfpv4',
    ),
}


def sfh_hash(data: bytes) -> int:
    """Paul Hsieh's SuperFastHash matching OpenWrt LuCI lmo.c / po2lmo.c."""
    length = len(data)
    if length <= 0:
        return 0
    h = length & MASK32
    rem = length & 3
    chunks = length >> 2
    idx = 0
    for _ in range(chunks):
        h = (h + (data[idx] | (data[idx + 1] << 8))) & MASK32
        tmp = ((((data[idx + 2] | (data[idx + 3] << 8)) << 11) & MASK32) ^ h) & MASK32
        h = (((h << 16) & MASK32) ^ tmp) & MASK32
        idx += 4
        h = (h + (h >> 11)) & MASK32

    if rem == 3:
        h = (h + (data[idx] | (data[idx + 1] << 8))) & MASK32
        h = (h ^ ((h << 16) & MASK32)) & MASK32
        signed_b = data[idx + 2] - 256 if data[idx + 2] >= 128 else data[idx + 2]
        h = (h ^ ((signed_b << 18) & MASK32)) & MASK32
        h = (h + (h >> 11)) & MASK32
    elif rem == 2:
        h = (h + (data[idx] | (data[idx + 1] << 8))) & MASK32
        h = (h ^ ((h << 11) & MASK32)) & MASK32
        h = (h + (h >> 17)) & MASK32
    elif rem == 1:
        signed_b = data[idx] - 256 if data[idx] >= 128 else data[idx]
        h = (h + signed_b) & MASK32
        h = (h ^ ((h << 10) & MASK32)) & MASK32
        h = (h + (h >> 1)) & MASK32

    h = (h ^ ((h << 3) & MASK32)) & MASK32
    h = (h + (h >> 5)) & MASK32
    h = (h ^ ((h << 4) & MASK32)) & MASK32
    h = (h + (h >> 17)) & MASK32
    h = (h ^ ((h << 25) & MASK32)) & MASK32
    h = (h + (h >> 6)) & MASK32
    return h


def _unescape_po(raw: str) -> str:
    out = []
    i = 0
    n = len(raw)
    escapes = {
        'n': '\n',
        'r': '\r',
        't': '\t',
        '"': '"',
        '\\': '\\',
    }
    while i < n:
        ch = raw[i]
        if ch == '\\' and i + 1 < n:
            nxt = raw[i + 1]
            out.append(escapes.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


def _extract_po_quoted(text: str) -> str:
    text = text.strip()
    if len(text) < 2 or not text.startswith('"') or not text.endswith('"'):
        raise ValueError(f'Invalid quoted PO string: {text!r}')
    return _unescape_po(text[1:-1])


def parse_po(text: str) -> list[tuple[str, str]]:
    """Parse a Gettext .po catalog into (key, translation) pairs."""
    entries = []
    msgctxt = None
    msgid = None
    msgstr = None
    section = None
    fuzzy = False

    def flush():
        nonlocal msgctxt, msgid, msgstr, section, fuzzy
        if not fuzzy and msgid and msgstr:
            key = f'{msgctxt}\x04{msgid}' if msgctxt else msgid
            entries.append((key, msgstr))
        msgctxt = None
        msgid = None
        msgstr = None
        section = None
        fuzzy = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            flush()
            continue
        if line.startswith('#,'):
            flags = {item.strip() for item in line[2:].split(',')}
            if 'fuzzy' in flags:
                fuzzy = True
            continue
        if line.startswith('#'):
            continue
        if line.startswith('msgctxt '):
            if msgid is not None or msgstr is not None:
                flush()
            msgctxt = _extract_po_quoted(line[8:])
            section = 'msgctxt'
        elif line.startswith('msgid '):
            if msgstr is not None:
                flush()
            msgid = _extract_po_quoted(line[6:])
            section = 'msgid'
        elif line.startswith('msgstr '):
            msgstr = _extract_po_quoted(line[7:])
            section = 'msgstr'
        elif line.startswith('"') and section is not None:
            chunk = _extract_po_quoted(line)
            if section == 'msgctxt':
                msgctxt = (msgctxt or '') + chunk
            elif section == 'msgid':
                msgid = (msgid or '') + chunk
            elif section == 'msgstr':
                msgstr = (msgstr or '') + chunk
    flush()
    return entries


def compile_po_to_lmo(text: str) -> bytes:
    """Compile Gettext .po text to an OpenWrt LuCI binary .lmo catalog."""
    payload = bytearray()
    index = []
    seen_keys = set()
    for key_text, val_text in parse_po(text):
        key_bytes = key_text.encode('utf-8')
        val_bytes = val_text.encode('utf-8')
        if not key_bytes or not val_bytes:
            continue
        key_id = sfh_hash(key_bytes)
        val_id = sfh_hash(val_bytes)
        if key_id == val_id or key_id in seen_keys:
            continue
        seen_keys.add(key_id)
        offset = len(payload)
        length = len(val_bytes)
        payload.extend(val_bytes)
        pad = (4 - (length % 4)) % 4
        if pad:
            payload.extend(b'\x00' * pad)
        index.append((key_id, val_id, offset, length))

    idx_offset = len(payload)
    index.sort(key=lambda item: item[0])
    out = bytearray(payload)
    for key_id, val_id, offset, length in index:
        out.extend(struct.pack('>IIII', key_id, val_id, offset, length))
    out.extend(struct.pack('>I', idx_offset))
    return bytes(out)


def decode_lmo(raw: bytes) -> dict[int, bytes]:
    """Decode an OpenWrt LuCI binary .lmo catalog into {key_id: value_bytes}."""
    if len(raw) < 4:
        raise ValueError('LMO payload too small')
    (idx_offset,) = struct.unpack('>I', raw[-4:])
    if idx_offset > len(raw) - 4 or (len(raw) - 4 - idx_offset) % 16 != 0:
        raise ValueError('Corrupt LMO index offset')
    result = {}
    pos = idx_offset
    end = len(raw) - 4
    while pos < end:
        key_id, _val_id, offset, length = struct.unpack('>IIII', raw[pos:pos + 16])
        if offset + length > idx_offset:
            raise ValueError('Corrupt LMO entry bounds')
        result[key_id] = raw[offset:offset + length]
        pos += 16
    return result


VERSION_CORE_RE = re.compile(r'^[vV]?(\d+(?:\.\d+)*)(?:-(.+))?$')
BUILD_NUMBER_RE = re.compile(r'(?:^|[-_.])build(\d+)$', re.IGNORECASE)
TRAILING_DIGITS_RE = re.compile(r'(\d+)$')


def format_opkg_version(version: str) -> str:
    """Format a TaoSync version tag as `vA.B.C` (stable) or `vA.B.C~N` (pre-release/DEV).

    `N` is the numeric build index after `build` (or trailing digits for legacy
    pre-release tags). Using `~N` ensures opkg sorts all pre-releases strictly by
    `(core, build)` below the matching stable version (e.g. `v0.5.5~6` < `v0.5.5~7`
    < `v0.5.5~10` < `v0.5.5`), avoiding `dev-test` sorting above `dev`.
    """
    if not isinstance(version, str) or not LABEL.fullmatch(version):
        raise ValueError(f'Invalid version tag: {version!r}')
    match = VERSION_CORE_RE.fullmatch(version.strip())
    if not match:
        raise ValueError(f'Unsupported opkg version derived from {version!r}')
    core = '.'.join(str(int(part)) for part in match.group(1).split('.'))
    suffix = match.group(2)
    if suffix is None:
        return f'v{core}'
    build_match = BUILD_NUMBER_RE.search(suffix) or TRAILING_DIGITS_RE.search(suffix)
    if not build_match:
        raise ValueError(f'Pre-release version tag missing numeric build number: {version!r}')
    return f'v{core}~{int(build_match.group(1))}'


def _normalize_lf(content: bytes) -> bytes:
    return content.replace(b'\r\n', b'\n')


def _build_tar_gz(entries: list[dict], *, mtime: int = FIXED_MTIME) -> bytes:
    """Create a deterministic gzipped POSIX tar archive with root:root ownership."""
    buf = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=buf, mtime=mtime) as gz:
        with tarfile.open(fileobj=gz, mode='w', format=tarfile.GNU_FORMAT) as tf:
            created_dirs = set()

            def ensure_dir(rel_dir: str):
                rel_dir = rel_dir.strip('/')
                if not rel_dir:
                    return
                parts = rel_dir.split('/')
                cur = ''
                for part in parts:
                    cur = f'{cur}/{part}' if cur else part
                    if cur in created_dirs:
                        continue
                    created_dirs.add(cur)
                    dinfo = tarfile.TarInfo(name=f'./{cur}/')
                    dinfo.type = tarfile.DIRTYPE
                    dinfo.mode = 0o755
                    dinfo.uid = 0
                    dinfo.gid = 0
                    dinfo.uname = 'root'
                    dinfo.gname = 'root'
                    dinfo.mtime = mtime
                    tf.addfile(dinfo)

            for entry in sorted(entries, key=lambda item: item['path']):
                rel = entry['path'].lstrip('./').lstrip('/')
                if '/' in rel:
                    ensure_dir(rel.rsplit('/', 1)[0])
                info = tarfile.TarInfo(name=f'./{rel}')
                info.uid = 0
                info.gid = 0
                info.uname = 'root'
                info.gname = 'root'
                info.mtime = mtime
                kind = entry.get('type', 'file')
                if kind == 'symlink':
                    info.type = tarfile.SYMTYPE
                    info.linkname = entry['linkname']
                    info.mode = 0o777
                    info.size = 0
                    tf.addfile(info)
                elif kind == 'dir':
                    if rel not in created_dirs:
                        created_dirs.add(rel)
                        info.name = f'./{rel}/'
                        info.type = tarfile.DIRTYPE
                        info.mode = entry.get('mode', 0o755)
                        info.size = 0
                        tf.addfile(info)
                else:
                    data = entry['data']
                    info.type = tarfile.REGTYPE
                    info.mode = entry.get('mode', 0o644)
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def build_ipk(
    output_path: Path,
    *,
    control_fields: dict[str, str],
    data_entries: list[dict],
    conffiles: tuple[str, ...] = (),
    scripts: dict[str, str] | None = None,
) -> Path:
    """Write a single OpenWrt opkg .ipk package."""
    data_tar = _build_tar_gz(data_entries)
    installed_bytes = sum(len(item.get('data', b'')) for item in data_entries if item.get('type', 'file') == 'file')
    fields = dict(control_fields)
    fields.setdefault('Installed-Size', str(installed_bytes))

    control_lines = [f'{key}: {val}' for key, val in fields.items() if val is not None and val != '']
    control_text = '\n'.join(control_lines) + '\n'
    control_entries = [
        {'path': 'control', 'data': control_text.encode('utf-8'), 'mode': 0o644},
    ]
    if conffiles:
        conf_text = '\n'.join(conffiles) + '\n'
        control_entries.append({'path': 'conffiles', 'data': conf_text.encode('utf-8'), 'mode': 0o644})
    for name, body in sorted((scripts or {}).items()):
        control_entries.append({
            'path': name,
            'data': _normalize_lf(body.encode('utf-8')),
            'mode': 0o755,
        })
    control_tar = _build_tar_gz(control_entries)

    outer_entries = [
        {'path': 'debian-binary', 'data': b'2.0\n', 'mode': 0o644},
        {'path': 'control.tar.gz', 'data': control_tar, 'mode': 0o644},
        {'path': 'data.tar.gz', 'data': data_tar, 'mode': 0o644},
    ]
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(_build_tar_gz(outer_entries))
    return output_path


def _collect_tree_entries(source_dir: Path, target_prefix: str) -> list[dict]:
    entries = []
    source_dir = Path(source_dir)
    if not source_dir.is_dir():
        raise FileNotFoundError(f'Missing directory: {source_dir}')
    for root, dirs, files in os.walk(source_dir):
        dirs.sort()
        files.sort()
        root_path = Path(root)
        rel_root = root_path.relative_to(source_dir)
        for name in dirs:
            full = root_path / name
            if full.is_symlink():
                rel = (rel_root / name).as_posix()
                entries.append({
                    'path': f'{target_prefix.rstrip("/")}/{rel}',
                    'type': 'symlink',
                    'linkname': os.readlink(full),
                })
        for name in files:
            full = root_path / name
            rel = (rel_root / name).as_posix()
            target = f'{target_prefix.rstrip("/")}/{rel}'
            if full.is_symlink():
                entries.append({
                    'path': target,
                    'type': 'symlink',
                    'linkname': os.readlink(full),
                })
            else:
                st = full.stat()
                mode = 0o755 if (st.st_mode & stat.S_IXUSR) or name == 'taoSync' or name.startswith('ld-musl-') else 0o644
                entries.append({
                    'path': target,
                    'type': 'file',
                    'data': full.read_bytes(),
                    'mode': mode,
                })
    return entries


def _arch_preinst_script(arch: str) -> str:
    patterns = ARCH_UNAME_PATTERNS.get(arch)
    if not patterns:
        raise ValueError(f'Unsupported OpenWrt architecture: {arch!r}')
    case_expr = '|'.join(patterns)
    return (
        '#!/bin/sh\n'
        '[ -n "${IPKG_INSTROOT}" ] && exit 0\n'
        'arch="$(uname -m 2>/dev/null || true)"\n'
        f'case "$arch" in\n'
        f'\t{case_expr}) exit 0 ;;\n'
        '\t*)\n'
        f'\t\techo "TaoSync package mismatch: built for openwrt-{arch} (expected {case_expr}), current device is ${{arch:-unknown}}" >&2\n'
        '\t\texit 1\n'
        '\t\t;;\n'
        'esac\n'
    )


def _taosync_postinst_script() -> str:
    return (
        '#!/bin/sh\n'
        '[ -n "${IPKG_INSTROOT}" ] && exit 0\n'
        'if [ -x /etc/init.d/taosync ]; then\n'
        '\t/etc/init.d/taosync enable 2>/dev/null || true\n'
        '\tif [ "$(uci -q get taosync.main.enabled 2>/dev/null)" = "1" ]; then\n'
        '\t\t/etc/init.d/taosync restart 2>/dev/null || true\n'
        '\telse\n'
        '\t\t/etc/init.d/taosync start 2>/dev/null || true\n'
        '\tfi\n'
        'fi\n'
        'exit 0\n'
    )


def _taosync_prerm_script() -> str:
    return (
        '#!/bin/sh\n'
        '[ -n "${IPKG_INSTROOT}" ] && exit 0\n'
        'if [ -x /etc/init.d/taosync ]; then\n'
        '\t/etc/init.d/taosync stop 2>/dev/null || true\n'
        '\tif [ "${1:-}" != "upgrade" ]; then\n'
        '\t\t/etc/init.d/taosync disable 2>/dev/null || true\n'
        '\tfi\n'
        'fi\n'
        'exit 0\n'
    )


def _luci_cache_script(*, reload_rpcd: bool = False) -> str:
    lines = [
        '#!/bin/sh',
        '[ -n "${IPKG_INSTROOT}" ] && exit 0',
        'rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache/',
    ]
    if reload_rpcd:
        lines.append('[ -f /usr/libexec/rpcd/luci.taosync ] && chmod 755 /usr/libexec/rpcd/luci.taosync 2>/dev/null || true')
        lines.append('/etc/init.d/rpcd reload 2>/dev/null || true')
    lines.append('exit 0')
    return '\n'.join(lines) + '\n'


def build_openwrt_bundle(
    dist_dir: Path,
    version: str,
    arch: str,
    output_path: Path,
    *,
    openwrt_root: Path | None = None,
) -> Path:
    """Package taosync + luci-app-taosync + luci-i18n-taosync-zh-cn IPKs into one .tar.gz bundle."""
    if arch not in ARCH_UNAME_PATTERNS:
        raise ValueError(f'Unsupported OpenWrt arch: {arch!r}')
    pkg_ver = format_opkg_version(version)
    repo_root = Path(__file__).resolve().parents[1]
    owrt = repo_root / 'openwrt' if openwrt_root is None else Path(openwrt_root)
    dist_path = Path(dist_dir)
    if not (dist_path / 'taoSync').is_file():
        raise FileNotFoundError(f'Expected PyInstaller onedir executable at {dist_path / "taoSync"}')
    marker = dist_path / '_internal' / 'build-target.txt'
    if not marker.is_file() or marker.read_text(encoding='utf-8').strip() != f'openwrt-{arch}':
        raise ValueError(f'Runtime target does not match openwrt-{arch}')

    output_path = Path(output_path)
    stage_dir = output_path.parent / f'.openwrt-stage-{arch}'
    stage_dir.mkdir(parents=True, exist_ok=True)

    # 1. Core package: taosync
    taosync_files = owrt / 'taosync' / 'files'
    core_entries = _collect_tree_entries(dist_path, 'usr/lib/taosync')
    core_entries.extend([
        {
            'path': 'usr/bin/taosync',
            'data': _normalize_lf((taosync_files / 'taosync.sh').read_bytes()),
            'mode': 0o755,
        },
        {
            'path': 'etc/config/taosync',
            'data': _normalize_lf((taosync_files / 'taosync.config').read_bytes()),
            'mode': 0o600,
        },
        {
            'path': 'etc/init.d/taosync',
            'data': _normalize_lf((taosync_files / 'taosync.init').read_bytes()),
            'mode': 0o755,
        },
    ])
    core_ipk = build_ipk(
        stage_dir / f'taosync_{pkg_ver}_all.ipk',
        control_fields={
            'Package': 'taosync',
            'Version': pkg_ver,
            'Section': 'utils',
            'Architecture': 'all',
            'Depends': f'taosync-abi-{arch}',
            'License': 'GPL-3.0-only',
            'Maintainer': 'dr34m <https://github.com/dr34m-cn/taosync>',
            'Description': (
                f'TaoSync multi-cloud and local file synchronization service '
                f'(openwrt-{arch} self-contained bundle).'
            ),
        },
        data_entries=core_entries,
        conffiles=('/etc/config/taosync',),
        scripts={
            'preinst': _arch_preinst_script(arch),
            'postinst': _taosync_postinst_script(),
            'prerm': _taosync_prerm_script(),
        },
    )

    # 2. LuCI app package: luci-app-taosync
    luci_dir = owrt / 'luci-app-taosync'
    luci_entries = [
        {
            'path': 'www/luci-static/resources/view/taosync/config.js',
            'data': _normalize_lf(
                (luci_dir / 'htdocs' / 'luci-static' / 'resources' / 'view' / 'taosync' / 'config.js').read_bytes()
            ),
            'mode': 0o644,
        },
        {
            'path': 'www/luci-static/resources/view/taosync/log.js',
            'data': _normalize_lf(
                (luci_dir / 'htdocs' / 'luci-static' / 'resources' / 'view' / 'taosync' / 'log.js').read_bytes()
            ),
            'mode': 0o644,
        },
        {
            'path': 'usr/libexec/rpcd/luci.taosync',
            'data': _normalize_lf(
                (luci_dir / 'root' / 'usr' / 'libexec' / 'rpcd' / 'luci.taosync').read_bytes()
            ),
            'mode': 0o755,
        },
        {
            'path': 'usr/share/luci/menu.d/luci-app-taosync.json',
            'data': _normalize_lf(
                (luci_dir / 'root' / 'usr' / 'share' / 'luci' / 'menu.d' / 'luci-app-taosync.json').read_bytes()
            ),
            'mode': 0o644,
        },
        {
            'path': 'usr/share/rpcd/acl.d/luci-app-taosync.json',
            'data': _normalize_lf(
                (luci_dir / 'root' / 'usr' / 'share' / 'rpcd' / 'acl.d' / 'luci-app-taosync.json').read_bytes()
            ),
            'mode': 0o644,
        },
    ]
    luci_ipk = build_ipk(
        stage_dir / f'luci-app-taosync_{pkg_ver}_all.ipk',
        control_fields={
            'Package': 'luci-app-taosync',
            'Version': pkg_ver,
            'Depends': 'taosync',
            'Section': 'luci',
            'Architecture': 'all',
            'License': 'GPL-3.0-only',
            'Maintainer': 'dr34m <https://github.com/dr34m-cn/taosync>',
            'Description': 'LuCI web interface for configuring and controlling TaoSync.',
        },
        data_entries=luci_entries,
        scripts={
            'postinst': _luci_cache_script(reload_rpcd=True),
            'postrm': _luci_cache_script(reload_rpcd=True),
        },
    )

    # 3. LuCI Simplified Chinese translation package: luci-i18n-taosync-zh-cn
    po_text = (luci_dir / 'po' / 'zh_Hans' / 'taosync.po').read_text(encoding='utf-8')
    lmo_bytes = compile_po_to_lmo(po_text)
    i18n_ipk = build_ipk(
        stage_dir / f'luci-i18n-taosync-zh-cn_{pkg_ver}_all.ipk',
        control_fields={
            'Package': 'luci-i18n-taosync-zh-cn',
            'Version': pkg_ver,
            'Depends': 'luci-app-taosync',
            'Section': 'luci',
            'Architecture': 'all',
            'License': 'GPL-3.0-only',
            'Maintainer': 'dr34m <https://github.com/dr34m-cn/taosync>',
            'Description': 'Simplified Chinese translation for luci-app-taosync.',
        },
        data_entries=[
            {
                'path': 'usr/lib/lua/luci/i18n/taosync.zh-cn.lmo',
                'data': lmo_bytes,
                'mode': 0o644,
            },
        ],
        scripts={
            'postinst': _luci_cache_script(reload_rpcd=False),
            'postrm': _luci_cache_script(reload_rpcd=False),
        },
    )

    # Tiny architecture-specific dependencies keep one copy of the runtime in the archive.
    guards = []
    for cpu in OPKG_ARCHITECTURES[arch]:
        name = f'taosync-abi-{arch}'
        guards.append(build_ipk(
            stage_dir / f'{name}_1_{cpu}.ipk',
            control_fields={'Package': name, 'Version': '1', 'Architecture': cpu,
                            'Description': f'CPU compatibility for the TaoSync {arch} runtime.'},
            data_entries=[],
        ))
    packages = (core_ipk, luci_ipk, i18n_ipk, *guards)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open('wb') as raw_out:
        with gzip.GzipFile(filename='', mode='wb', fileobj=raw_out, mtime=FIXED_MTIME) as gz:
            with tarfile.open(fileobj=gz, mode='w', format=tarfile.GNU_FORMAT) as tf:
                for ipk_file in packages:
                    info = tarfile.TarInfo(name=ipk_file.name)
                    raw = ipk_file.read_bytes()
                    info.size = len(raw)
                    info.mode = 0o644
                    info.uid = 0
                    info.gid = 0
                    info.uname = 'root'
                    info.gname = 'root'
                    info.mtime = FIXED_MTIME
                    tf.addfile(info, io.BytesIO(raw))

    for ipk_file in packages:
        ipk_file.unlink(missing_ok=True)
    try:
        stage_dir.rmdir()
    except OSError:
        pass
    return output_path


def main(argv=None):
    parser = argparse.ArgumentParser(description='Build OpenWrt IPK bundle for TaoSync.')
    parser.add_argument('--dist-dir', required=True, help='Path to PyInstaller onedir dist/taoSync directory')
    parser.add_argument('--version', required=True, help='TaoSync version tag (e.g. v0.5.4)')
    parser.add_argument('--arch', required=True, choices=sorted(ARCH_UNAME_PATTERNS), help='OpenWrt target arch')
    parser.add_argument('--output', required=True, help='Output .tar.gz bundle path')
    args = parser.parse_args(argv)
    result = build_openwrt_bundle(Path(args.dist_dir), args.version, args.arch, Path(args.output))
    print(f'Built OpenWrt bundle: {result} ({result.stat().st_size} bytes)')


if __name__ == '__main__':
    main()
