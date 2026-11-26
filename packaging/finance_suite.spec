# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for the Finance Suite (5YearHigh Pro + Consolidation).

Build on Windows 10/11 x64 (64-bit Python 3.10+):
    packaging\\build_app.bat            (recommended: venv + deps + build + zip)
    pyinstaller --noconfirm --clean finance_suite.spec   (from packaging\\)

Produces ONE folder, dist\\FinanceSuite\\:
    FinanceSuite.exe    both screeners as tabs (windowed)
    KiteLogin.exe       daily login for both (console); --self-check verifies the install
    _internal\\          shared Python/Qt runtime (one copy for both exes)

One-folder, not one-file: a one-file build of PySide6 + matplotlib + pandas +
pyarrow would unpack ~500 MB to %TEMP% on every launch, start slowly, and is
far more likely to be blocked or quarantined by antivirus.

Not bundled on purpose (they live in %APPDATA% and are built on first use):
5YearHigh's stock_cache.db (~180 MB) and Consolidation's Daily\\*.parquet (~160 MB).
"""

import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

SPEC_DIR = Path(globals().get("SPECPATH", os.getcwd())).resolve()
REPO = SPEC_DIR.parent
PKG = REPO / "finance_suite"
LAUNCHERS = REPO / "launchers"
FYH_HOME = REPO / "5YearHigh"
CON_HOME = REPO / "Consolidation"
if not PKG.is_dir():
    raise SystemExit(f"finance_suite package not found at {PKG}")
# collect_submodules() below imports the package, so the repo must be on the
# path while the spec runs (pathex only applies to the Analysis step). Without
# this it silently returns nothing and lazily-imported modules are left out.
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

# ── Credentials: bundled from the git-ignored core/kite_secrets.py ───────────
_secrets = PKG / "core" / "kite_secrets.py"
if not _secrets.exists():
    if os.environ.get("FINANCE_SUITE_ALLOW_NO_SECRETS") != "1":
        raise SystemExit(
            "\n[ERROR] finance_suite/core/kite_secrets.py is missing.\n"
            "        Copy kite_secrets.example.py to kite_secrets.py and fill in your Kite\n"
            "        API key/secret, or set FINANCE_SUITE_ALLOW_NO_SECRETS=1 to build an app\n"
            "        that reads KITE_API_KEY / KITE_API_SECRET from the environment.\n")
    print("WARNING: building WITHOUT kite_secrets.py (credentials must come from env vars)")

datas, binaries, hiddenimports = [], [], []

# Packages that ship data files / compiled libs PyInstaller can miss (union of both apps).
for pkg in ("kiteconnect", "curl_cffi", "yfinance", "certifi", "plyer", "tvDatafeed",
            "websocket", "sounddevice", "openpyxl", "pyarrow", "twisted", "autobahn"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass   # not installed in the build env; the self-check reports it at runtime

datas += collect_data_files("matplotlib")

# App assets / seed data
for asset in ("up_arrow.svg", "down_arrow.svg"):
    if (FYH_HOME / asset).exists():
        datas.append((str(FYH_HOME / asset), "."))
_eq = CON_HOME / "data" / "nse_equities.json"
if _eq.exists():
    datas += [(str(_eq), "data"), (str(_eq), ".")]
_cdb = CON_HOME / "data" / "consolidation.db"       # small seed cache, copied on first run only
if _cdb.exists():
    datas += [(str(_cdb), "data"), (str(_cdb), ".")]

# Every suite module (some are imported lazily), minus development-only tools.
_skip = {"finance_suite.five_year_high.validate"}
_suite_modules = [m for m in collect_submodules("finance_suite")
                  if m not in _skip and "example" not in m]
if "finance_suite.shell" not in _suite_modules:
    raise SystemExit("collect_submodules('finance_suite') found nothing; check the repo path")
print(f"Finance Suite: bundling {len(_suite_modules)} app modules")
hiddenimports += _suite_modules
hiddenimports += [
    "PySide6.QtSvg", "PySide6.QtSvgWidgets",
    "matplotlib.backends.backend_qtagg", "matplotlib.backends.backend_qt",
    "httpx", "httpx._transports.default", "httpcore", "h2", "tenacity",
    "_sounddevice_data", "winsound", "plyer.platforms.win.notification",
    "pandas", "numpy", "sqlite3", "pyarrow",
]

# Never UPX-compress Qt6 / VC++ runtime DLLs: it causes silent startup crashes.
_upx_exclude = [
    "vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "qwindows.dll",
    "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Svg.dll", "Qt6SvgWidgets.dll",
]

_icon = None
for cand in (SPEC_DIR / "icon.ico", FYH_HOME / "icon.ico", CON_HOME / "icon.ico"):
    if cand.exists():
        _icon = str(cand)
        break

# Never bundle these: neither app uses them, but optional imports inside other
# libraries reference them, so a build environment that happens to have them
# installed would otherwise ship ~800 MB of ML/vision libraries.
# (Pillow is NOT excluded: matplotlib needs it.)
_excludes = [
    "tkinter", "IPython", "jupyter", "notebook", "pytest", "finance_suite.five_year_high.validate",
    "torch", "functorch", "torchvision", "torchaudio", "transformers", "huggingface_hub", "safetensors",
    "onnxruntime", "tensorflow", "tensorboard", "keras", "jax",
    "cv2", "sklearn", "scipy", "sympy", "networkx", "nltk", "numba", "llvmlite",
    "dask", "distributed", "pygame", "botocore", "boto3", "s3transfer", "sqlalchemy",
]


def _analysis(script):
    return Analysis(
        [str(LAUNCHERS / script)],
        pathex=[str(REPO)],
        binaries=binaries,
        datas=datas,
        hiddenimports=hiddenimports,
        hookspath=[],
        hooksconfig={},
        runtime_hooks=[],
        excludes=_excludes,
        noarchive=False,
    )


def _exe(a, name, console):
    return EXE(
        PYZ(a.pure, a.zipped_data),
        a.scripts,
        [],
        exclude_binaries=True,          # one-FOLDER build (binaries go to COLLECT)
        name=name,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        upx_exclude=_upx_exclude,
        console=console,
        disable_windowed_traceback=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=_icon,
    )


a_app = _analysis("run_suite.py")
a_login = _analysis("run_suite_login.py")
exe_app = _exe(a_app, "FinanceSuite", console=False)
exe_login = _exe(a_login, "KiteLogin", console=True)

coll = COLLECT(
    exe_app, a_app.binaries, a_app.datas,
    exe_login, a_login.binaries, a_login.datas,
    strip=False,
    upx=True,
    upx_exclude=_upx_exclude,
    name="FinanceSuite",
)
