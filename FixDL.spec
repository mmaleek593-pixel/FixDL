# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for FixDL (produces standalone dist/FixDL.exe on Windows)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

block_cipher = None

project_root = Path(SPECPATH)
icon_file = project_root / "assets" / "icons" / "fixdl.ico"

datas = [
    (str(project_root / "assets"), "assets"),
]
datas += collect_data_files("certifi")

hiddenimports = [
    "certifi",
    "urllib3",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
]

a = Analysis(
    [str(project_root / "main.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="FixDL",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_file) if icon_file.exists() else None,
)
