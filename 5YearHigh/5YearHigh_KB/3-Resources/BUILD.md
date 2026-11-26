---
tags: [resource, build, windows, pyinstaller]
---

# Building 5YearHigh Pro for Windows

## Quick Start (TL;DR)

On a Windows machine with Python 3.10+ on PATH:

```batch
cd path\to\5YearHigh
build_app.bat
```

Output: **`5YearHigh.zip`** (ready to distribute).

Unzip on target machine → `create_shortcut.bat` → Desktop shortcut created.

---

## What You Get

```
dist\5YearHigh\
  ├── 5YearHigh.exe       (the app — double-click this)
  ├── KiteLogin.exe        (daily login helper — run once each morning)
  ├── create_shortcut.bat  (creates a Desktop shortcut)
  └── _internal\           (Qt, matplotlib, pandas, etc. — leave it alone)
```

**DO NOT touch `_internal\`.** PyInstaller's runtime depends on it exactly as-is. Deleting or modifying files in there breaks the app.

---

## The Build Process (Annotated)

### Phase 1: Environment Check
```batch
python --version
```
Must be **Python 3.10 or later**. If not on PATH, install from https://python.org/downloads and tick "Add Python to PATH".

### Phase 2: Virtual Environment
```batch
python -m venv .venv_build
.venv_build\Scripts\activate.bat
```
Creates an isolated build environment so system Python stays clean.

### Phase 3: Install Dependencies
```batch
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller
```

**What gets installed:**
- `PySide6` — Qt bindings for the GUI
- `pandas`, `numpy` — data manipulation
- `yfinance` — historical stock data
- `kiteconnect` — Zerodha broker API
- `matplotlib` — charting engine
- `pyinstaller` — executable builder

### Phase 4: Build with PyInstaller
```batch
pyinstaller --noconfirm --clean 5yearhigh.spec
```

**Critical flags:**
- `--noconfirm` — don't ask before overwriting
- `--clean` — wipe PyInstaller's cache. **Always use this** to avoid stale hook state.

**What happens:**
1. Wipe `build/` and `dist/` folders (no stale files → no weird directory trees)
2. Analyze `main.py` and `kite_login.py` — find all imports
3. Collect Qt libraries, matplotlib data, pandas C extensions, etc. into `_internal/`
4. Build two EXEs: `5YearHigh.exe` (windowed GUI) and `KiteLogin.exe` (CLI, for automated login)
5. Gather both into `dist\5YearHigh\` folder (one clean layout, shared `_internal`)
6. **Verify `dist\5YearHigh\5YearHigh.exe` exists.** If not, the build failed.

### Phase 5: Create Distribution ZIP
```batch
copy create_shortcut.bat dist\5YearHigh\
powershell Compress-Archive -Path dist\5YearHigh -DestinationPath 5YearHigh.zip -Force
```

Bundles the app folder + shortcut creator into a single ZIP for easy sharing.

---

## Build Folder Structure (Why It Matters)

### ❌ Old Broken Approach (One-File)
```
dist\
  ├── 5YearHigh.exe         (800+ MB, all-in-one)
  └── KiteLogin.exe
```

**Problems:**
- Single fat EXE extracts to a temp `_MEI12345/` folder on **every launch** (slow, AV-flag-prone)
- Cleanup can race on exit, leaving orphaned temp folders
- Hard to debug (extract/modify/retest is tedious)
- Any Qt DLL reload fails → whole app dies

### ✅ New Correct Approach (One-Folder)
```
dist\5YearHigh\
  ├── 5YearHigh.exe         (thin bootloader)
  ├── KiteLogin.exe
  ├── create_shortcut.bat
  └── _internal\
      ├── python313.dll
      ├── Qt6Core.dll
      ├── matplotlib/
      ├── pandas/
      └── ... (libraries live here permanently)
```

**Benefits:**
- Both EXEs share a **single `_internal/`** — no duplication
- Runs directly from the folder, no extraction
- Faster startup (no temp unpack)
- Easier troubleshooting (files are on disk, visible, modifiable if needed)

---

## How `5yearhigh.spec` Enforces One-Folder

The **`.spec` file is the build blueprint.** It controls whether you get one-file or one-folder.

**Critical section:**
```python
exe = EXE(
    pyz,
    a.scripts,
    [],                      # ← EMPTY binaries/datas here
    exclude_binaries=True,   # ← CRITICAL: tells PyI to exclude them from EXE
    name="5YearHigh",
    console=False,           # windowed app
)

# Gather binaries + datas into ONE folder
coll = COLLECT(
    exe, a.binaries, a.datas,
    exe_login, a_login.binaries, a_login.datas,
    name="5YearHigh",       # creates dist\5YearHigh\
)
```

**If you accidentally change it to:**
```python
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,   # ← WRONG: includes binaries in the EXE
    a.datas,      # ← WRONG: includes data in the EXE
    [],
    # No COLLECT() → one-file build
)
```

You'll get a **one-file build** (the old broken way) with all its problems.

**Golden rule:** If your `build_app.bat` doesn't produce `dist\5YearHigh\` (a folder), the spec is wrong.

---

## Runtime Log Locations (Where to Check for Crashes)

The app writes three crash/log files to the **Windows user folder**, NOT the app folder:

```
%APPDATA%\5YearHigh\
  ├── 5yearhigh.log      (rotating log, 2 MB per file, keeps 3 backups)
  ├── crash.txt           (Python uncaught exceptions — main + worker threads)
  └── faulthandler.log    (native crashes — Qt/C++ aborts, segfaults)
```

**To access on Windows:**
```powershell
# In PowerShell:
explorer $env:APPDATA\5YearHigh

# Or in File Explorer:
# Press Win+R, type: %APPDATA%\5YearHigh
```

**Why not in the app folder?** The app may live in a read-only location (Program Files, portable USB drive, etc.). Logs must go to the user's writable home directory.

---

## Troubleshooting the Build

### "PyInstaller build failed"
1. Check the error message above it — usually a missing import or bad hook.
2. Run `pip list` to confirm all dependencies installed.
3. Try building with just `main.py` first (remove kite_login for now).

### "`dist\5YearHigh\5YearHigh.exe` does not exist"
The build completed but COLLECT() didn't run.
1. Check that your `.spec` has `exclude_binaries=True` and ends with `COLLECT(...)`.
2. Wipe `build/` and `dist/` manually.
3. Re-run with `--clean`.

### App won't launch (black window then dies)
1. Check `%APPDATA%\5YearHigh\crash.txt` for the Python traceback.
2. If no crash file exists, check `faulthandler.log` (native crash — likely Qt misconfiguration).
3. Try running from a terminal (`cmd` → `cd dist\5YearHigh && 5YearHigh.exe`) to see stderr output before the window closes.

### Antivirus flags it as suspicious
One-file builds (fat EXEs that unpack) trigger AV more often. One-folder builds (like ours) are cleaner. If AV still flags it:
1. Submit your executable to https://www.virustotal.com for a scan.
2. Report false positives to your AV vendor.

---

## Checklist Before Shipping

- [ ] `build_app.bat` ran without errors
- [ ] `5YearHigh.zip` was created
- [ ] Unzipped the ZIP on a **clean test machine** (not your dev PC)
- [ ] `create_shortcut.bat` created a working Desktop shortcut
- [ ] App launched, logged in, and ticked live data
- [ ] Opened a stock chart (should fetch and render)
- [ ] Checked `%APPDATA%\5YearHigh\5yearhigh.log` for "5YearHigh starting" line (means logging is working)
- [ ] No stray `_MEI` folders left on disk (sign of one-file build — should be zero)

---

## Appendix: How Crash Logging Works (Post 2026-07-01)

The app now writes crashes to **three independent layers**, so you never lose the trace:

| Layer | File | Triggers | How |
|-------|------|----------|-----|
| **Python logging** | `5yearhigh.log` | `logger.critical()` | Standard Python logging; routed through handlers |
| **Direct trace** | `crash.txt` | `sys.excepthook` + `threading.excepthook` | Raw `open()` call, independent of logging system |
| **Native aborts** | `faulthandler.log` | Segfault, Qt abort, etc. | `faulthandler` module; captures signals |

**Why three layers?**
- If logging init failed (e.g., folder not writable), `crash.txt` still gets the Python exception.
- If the Python exception hook never fires (native crash), `faulthandler.log` captures the abort.
- If both fail (catastrophic), you still know the app crashed because the log-open failure is written to `crash.txt`.

**Example: app crashes while switching stocks**
1. Look in `%APPDATA%\5YearHigh\crash.txt` for the full traceback.
2. If empty, check `faulthandler.log` for native context (line number in a C extension, etc.).
3. Send both files to the dev team — one of them will have the root cause.

---

## Related Documents
- [[5YearHigh]] — Project overview
- [[Token-Bucket-Rate-Limiter]] — Kite API rate limiting
- [[Dynamic-Categorical-Stop-Loss]] — Stop loss strategies

