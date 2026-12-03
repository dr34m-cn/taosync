# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from PyInstaller.utils.hooks import collect_all


charset_datas, charset_binaries, charset_hiddenimports = collect_all('charset_normalizer')
build_target = Path('build-target.txt')
target_name = build_target.read_text(encoding='utf-8').strip() if build_target.is_file() else ''
is_openwrt = target_name.startswith('openwrt-')
tzdata_datas, tzdata_hiddenimports = [], []
if target_name.startswith('linux-StaticX-') or is_openwrt:
    tzdata_datas, _, tzdata_hiddenimports = collect_all('tzdata')


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=charset_binaries,
    datas=[
        ('web/dist/', 'front'),
        ('locales/', 'locales'),
    ] + ([('build-target.txt', '.')] if build_target.is_file() else [])
      + ([('version.txt', '.')] if Path('version.txt').is_file() else [])
      + charset_datas + tzdata_datas,
    hiddenimports=charset_hiddenimports + ['anyio._backends._asyncio'] + tzdata_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

if is_openwrt:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name='taoSync',
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=True,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=['logo.ico'],
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name='taoSync',
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name='taoSync',
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=True,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=['logo.ico'],
    )
