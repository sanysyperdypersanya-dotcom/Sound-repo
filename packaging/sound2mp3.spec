# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller: один файл Sound2MP3.exe (без консолі) з інтерфейсом і FFmpeg усередині.

Збірка з кореня проєкту:
    .\.venv\Scripts\python.exe -m PyInstaller --noconfirm packaging\sound2mp3.spec
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
ICON = ROOT / "packaging" / "sound2mp3.ico"

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(ROOT / "sound2mp3" / "web"), "sound2mp3/web")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Зайве для застосунку: тести, генератор іконки та важкі модулі аналізу даних.
    excludes=["pytest", "PIL", "numpy", "pandas", "matplotlib", "scipy", "PyQt5", "PyQt6", "PySide2", "PySide6", "gi", "IPython"],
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
    name="Sound2MP3",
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
    icon=str(ICON),
    version=str(ROOT / "packaging" / "version_info.txt"),
)
