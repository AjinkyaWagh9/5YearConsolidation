# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for 5YearHigh Pro.

Build (on a Windows machine):
    pyinstaller --noconfirm 5yearhigh.spec

Produces a genuine one-folder, windowed (no console) app in dist\\5YearHigh\\,
containing 5YearHigh.exe, the KiteLogin.exe helper, and a shared _internal\\
payload. See BUILD_WINDOWS.md for the full workflow.
"""

import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files

# Resolve project root and scripts directories whether run from root or 'Build files'
_spec_dir = Path(globals().get("SPECPATH", os.getcwd())).resolve()
if (_spec_dir / "Scripts").is_dir():
    ROOT_DIR = _spec_dir
elif (_spec_dir.parent / "Scripts").is_dir():
    ROOT_DIR = _spec_dir.parent
else:
    ROOT_DIR = _spec_dir

SCRIPTS_DIR = ROOT_DIR / "Scripts"

datas, binaries, hiddenimports = [], [], []

# Packages that ship data files / compiled libs PyInstaller can miss.
for pkg in ("kiteconnect", "curl_cffi", "yfinance", "certifi", "plyer", "tvDatafeed", "websocket", "sounddevice", "openpyxl"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        # Package not installed in the build env — skip; the import error
        # (if it matters) will surface at runtime.
        pass

# matplotlib data (fonts, mpl-data) — backends are pulled in via PySide6/Qt.
datas += collect_data_files("matplotlib")

# UI assets (check root, spec dir, and scripts dir)
for asset_name in ("up_arrow.svg", "down_arrow.svg"):
    for cand in (ROOT_DIR / asset_name, _spec_dir / asset_name, SCRIPTS_DIR / asset_name):
        if cand.exists():
            datas.append((str(cand), "."))
            break

hiddenimports += [
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "openpyxl",
    "pandas",
    "websocket",
    "tvDatafeed",
    "httpx",
    "httpx._transports.default",
    "httpcore",
    "h2",
    "certifi",
    "tenacity",
    "sounddevice",
    "_sounddevice_data",
    "winsound",
    "matplotlib.backends.backend_qtagg",
    "matplotlib.backends.backend_qt",
    "news_fetcher",
    "bonus_tracker",
    "chart_panel",
    "engine",
    "positions",
    "db",
    "stocks",
    "ticker",
    "targets",
    "alerts",
    "config",
    "cache",
    "cache_builder",
    "plyer.platforms.win.notification",
    "validate",
    "volume_spike",
    "notes",
]

# Prevent UPX from corrupting critical Qt6 and VC++ runtime libraries
_upx_exclude = [
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "msvcp140.dll",
    "qwindows.dll",
    "Qt6Core.dll",
    "Qt6Gui.dll",
    "Qt6Widgets.dll",
    "Qt6Svg.dll",
    "Qt6SvgWidgets.dll",
]

# Optional icon: drop an "icon.ico" next to this spec or in root to brand the exe + window.
_icon = None
for candidate in (ROOT_DIR / "icon.ico", _spec_dir / "icon.ico", SCRIPTS_DIR / "icon.ico"):
    if candidate.exists():
        _icon = str(candidate)
        break

block_cipher = None

a = Analysis(
    [str(SCRIPTS_DIR / "main.py")],
    pathex=[str(SCRIPTS_DIR), str(ROOT_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# One-FOLDER build: EXE gets only the scripts/bootloader (exclude_binaries=True);
# the binaries + data are gathered by COLLECT below into dist\5YearHigh\.
# (Passing a.binaries/a.datas into EXE instead would silently produce a
# one-FILE build — a single fat .exe that unpacks to a temp _MEI dir on every
# launch, which is slower, trips antivirus, and can race on cleanup at exit.)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="5YearHigh",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=_upx_exclude,
    console=False,          # windowed app — no terminal window
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon,
)

a_login = Analysis(
    [str(SCRIPTS_DIR / "kite_login.py")],
    pathex=[str(SCRIPTS_DIR), str(ROOT_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter"],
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
    upx_exclude=_upx_exclude,
    console=True,           # console app — daily CLI login
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon,
)

# Gather both executables and all shared binaries/data into ONE clean folder:
#   dist\5YearHigh\
#     ├── 5YearHigh.exe        (double-click this)
#     ├── KiteLogin.exe         (daily login helper)
#     └── _internal\            (Qt, matplotlib, etc. — leave it alone)
# The two apps share _internal, so there is no duplicated Qt payload and no
# stray top-level folders. build_app.bat drops create_shortcut.bat in here too
# and zips the whole folder.
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    exe_login,
    a_login.binaries,
    a_login.datas,
    strip=False,
    upx=True,
    upx_exclude=_upx_exclude,
    name="5YearHigh",
)

