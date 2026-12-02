# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from PyInstaller.utils.hooks import collect_all


charset_datas, charset_binaries, charset_hiddenimports = collect_all('charset_normalizer')
build_target = Path('build-target.txt')


a = Analysis(
    ['main_windows_desktop.py'],
    pathex=[],
    binaries=charset_binaries,
    datas=[
        ('web/dist/', 'front'),
        ('locales/', 'locales'),
        ('logo.ico', '.'),
        ('logo.png', '.'),
    ] + ([('build-target.txt', '.')] if build_target.is_file() else [])
      + ([('version.txt', '.')] if Path('version.txt').is_file() else [])
      + charset_datas,
    hiddenimports=charset_hiddenimports + ['anyio._backends._asyncio'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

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
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['logo.ico'],
)
