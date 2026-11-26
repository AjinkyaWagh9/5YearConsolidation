# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for Consolidation Screener.

Build (on a Windows PC):
    pyinstaller --noconfirm consolidation.spec

Produces a genuine one-folder, windowed application in dist\\Consolidation\\,
containing:
  - Consolidation.exe (Main PySide6 GUI Screener)
  - KiteLogin.exe     (Daily Kite Connect Authentication CLI)
  - _internal\\       (Shared Python & Qt runtime libraries)
"""

import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files

# Resolve project root whether run from project root or subfolder
#   ROOT_DIR = repo/Consolidation                 (data, build scripts)
#   REPO_DIR = repo                               (finance_suite package, launchers)
_spec_dir = Path(globals().get("SPECPATH", os.getcwd())).resolve()
ROOT_DIR = _spec_dir
REPO_DIR = ROOT_DIR.parent
LAUNCHERS = REPO_DIR / "launchers"
if not (REPO_DIR / "finance_suite" / "consolidation").is_dir():
    raise SystemExit(f"finance_suite package not found under {REPO_DIR}")

datas, binaries, hiddenimports = [], [], []

# Collect packages that ship runtime data files / compiled binaries
for pkg in ("kiteconnect", "certifi", "sounddevice", "pyarrow", "matplotlib"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

# Bundle pre-populated database if available so user has instant data
db_candidates = [
    ROOT_DIR / "data" / "consolidation.db",
    ROOT_DIR / "consolidation.db",
]
for db_file in db_candidates:
    if db_file.exists():
        datas.append((str(db_file), "data"))
        datas.append((str(db_file), "."))
        break

# Bundle official NSE equities list
for json_cand in (ROOT_DIR / "data" / "nse_equities.json", ROOT_DIR / "nse_equities.json"):
    if json_cand.exists():
        datas.append((str(json_cand), "data"))
        datas.append((str(json_cand), "."))
        break

# Project internal modules hiddenimports
hiddenimports += [
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "pandas",
    "numpy",
    "sqlite3",
    "kiteconnect",
    "pyarrow",
    "certifi",
    "sounddevice",
    "matplotlib",
    "matplotlib.backends.backend_qtagg",
    "matplotlib.backends.backend_qt",
    "matplotlib.figure",
    "matplotlib.ticker",
    "matplotlib.colors",
    "matplotlib.patches",
    "finance_suite.consolidation.config",
    "finance_suite.consolidation.db",
    "finance_suite.consolidation.engine",
    "finance_suite.consolidation.ticker",
    "finance_suite.consolidation.cache_builder",
    "finance_suite.consolidation.chart_panel",
    "finance_suite.consolidation.ui_main",
    "finance_suite.consolidation.main",
    "finance_suite.consolidation.kite_login",
    "finance_suite.core.kite_auth",
    "finance_suite.core.kite_secrets",
    "finance_suite.core.ratelimit",
    "finance_suite.core.tickhub",
]

# Optional icon candidate
_icon = None
for candidate in (ROOT_DIR / "icon.ico", ROOT_DIR / "data" / "icon.ico"):
    if candidate.exists():
        _icon = str(candidate)
        break

block_cipher = None

# =============================================================================
# 1. Main Screener Application (Windowed GUI)
# =============================================================================
a_main = Analysis(
    [str(LAUNCHERS / "run_consolidation.py")],
    pathex=[str(REPO_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "IPython", "jupyter"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz_main = PYZ(a_main.pure, a_main.zipped_data, cipher=block_cipher)

exe_main = EXE(
    pyz_main,
    a_main.scripts,
    [],
    exclude_binaries=True,
    name="Consolidation",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # Windowed GUI application
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon,
)

# =============================================================================
# 2. Kite Connect Auth Helper (Console CLI)
# =============================================================================
a_login = Analysis(
    [str(LAUNCHERS / "run_consolidation_login.py")],
    pathex=[str(REPO_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "IPython", "jupyter"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz_login = PYZ(a_login.pure, a_login.zipped_data, cipher=block_cipher)

exe_login = EXE(
    pyz_login,
    a_login.scripts,
    [],
    exclude_binaries=True,
    name="KiteLogin",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,  # Console application for interactive terminal login
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon,
)

# =============================================================================
# 3. Collect into a Single Output Folder
# =============================================================================
coll = COLLECT(
    exe_main,
    a_main.binaries,
    a_main.datas,
    exe_login,
    a_login.binaries,
    a_login.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="Consolidation",
)
