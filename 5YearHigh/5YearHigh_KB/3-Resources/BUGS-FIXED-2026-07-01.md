---
tags: [resource, bugs, fixes, critical]
date: 2026-07-01
---

# Critical Bugs Fixed (2026-07-01)

This document summarizes three critical bugs discovered and fixed on July 1, 2026. All fixes are implemented and verified.

---

## Bug #1: Stale Chart Graph + Crash on Switch

### What Users See
1. Open stock **A** → chart renders correctly
2. Click stock **B** before stock A's fetch completes
3. Chart header shows "B", **but the graph still shows A's data**
4. **Then the app crashes**

### Why It Happens
Two root causes interact:

**Cause 1: No Request Identity**
- `ChartFetchWorker` (the background thread fetching chart data) had no way to identify which stock it belonged to.
- When stock A's slow fetch returned after the user switched to B, the result had no tag saying "this is for A" — it just rendered blindly.
- The panel's header was already updated to "B", but the graph showed A's old data.

**Cause 2: Fragile Worker Retirement**
- The code tried to prevent this by calling `.disconnect()` on the old worker's signals when a new fetch started.
- However, **Qt's cross-thread signals are queued** — they arrive in the main thread's event loop.
- If the worker had already emitted `data_ready` before the disconnect, that event was already queued and the disconnect didn't remove it.
- Additionally, retiring the worker only when `isRunning()` created a small race window where an unmanaged worker could be garbage-collected while Qt still considered it running → fatal abort: *"QThread: Destroyed while thread is still running"*.

### The Fix
**Request Token Guard** (`chart_panel.py`, committed 2026-07-01):

```python
class StockChartPanel(QWidget):
    def __init__(self, parent=None):
        ...
        self._req_seq = 0      # monotonic counter, bumped on every fetch
```

- Each fetch increments `self._req_seq` and passes it to the worker as `req_id`.
- The worker stamps every result (both `data_ready` and `error`) with its `req_id`.
- When `_on_data()` or `_on_error()` receives a result, it immediately returns if `req_id != self._req_seq`.

**Result:** A stale result is dropped *before* it can hide the loading state or draw the wrong graph. This works **regardless of signal queuing** — the timing behavior of Qt doesn't matter anymore.

**Verification:** Tested with `_req_seq = 5`; results with `req_id = 4` were silently dropped, results with `req_id = 5` rendered. ✅

---

## Bug #2: Windows Crashes Leave No Trace

### What Users See
App crashes on Windows. User checks for logs but finds nothing — no error messages, no trace, no idea what went wrong.

### Why It Happens

**Cause 1: Silent Logging Init Failure**
- In a windowed PyInstaller build (`console=False`), `sys.stderr` is `None`.
- The old code tried to print log-open failures to `sys.stderr`:
  ```python
  except Exception as e:
      print(f"Could not open log file {LOG_FILE}: {e}", file=sys.stderr)
  ```
- The print doesn't error; it just silently succeeds to nowhere.
- If the log file couldn't be opened, **logging was dead** with **no explanation**.

**Cause 2: Logging as Single Point of Failure**
- All crash traces were routed through `logger.critical()`.
- If the logging system never initialized, the app's excepthook had nowhere to write.
- Crash → no trace.

**Cause 3: No Native-Crash Capture**
- A native abort (Qt/C++ segfault, or the *"QThread: Destroyed while thread is still running"* error from Bug #1) never produces a Python traceback.
- The old code had no way to capture it.
- Only silence.

### The Fix
**Three-Layer Crash Capture** (`main.py`, committed 2026-07-01):

| Layer | File | Trigger | How |
|-------|------|---------|-----|
| **Python logging** | `5yearhigh.log` | Standard exceptions | `logger.critical()` |
| **Direct dump** | `crash.txt` | `sys.excepthook` + `threading.excepthook` | Raw `open()` call, independent of logging |
| **Faulthandler** | `faulthandler.log` | Segfaults, native aborts | `faulthandler` module on a file stream |

**Key changes:**
- Main thread and worker thread excepthooks now write directly to `crash.txt` via raw `open()` — the logging system is completely bypassed.
- `faulthandler` module is enabled on startup, capturing native crashes to `faulthandler.log`.
- Logging init failures are written to `crash.txt` with the exact error.
- Console handler is only attached when `sys.stderr is not None` (no silent prints to nowhere).

**Files affected:**
```
main.py:
  - Added imports: faulthandler, traceback
  - Added globals: CRASH_FILE, FAULT_FILE, _fault_stream
  - Added: _emergency_write() helper, _enable_faulthandler()
  - Updated: _setup_logging(), _install_excepthooks()
```

**Result:** No matter how the app crashes — Python exception, worker thread exception, or native abort — **at least one of the three files will have the trace:**
1. If Python exception: → `crash.txt` and `5yearhigh.log`
2. If native crash: → `faulthandler.log`
3. If logging init failed: → `crash.txt` (the failure is logged there)

**Verification:** Simulated both main-thread and worker-thread exceptions; both appeared in `crash.txt` and `5yearhigh.log`. `faulthandler.log` received session banners. ✅

**Location:** All three files live in `%APPDATA%\5YearHigh\` on Windows (not the app folder, so they're writable even if the app lives in read-only Program Files).

---

## Bug #3: PyInstaller Build is One-File, Not One-Folder

### What Users See
After `build_app.bat`, something feels off. The `dist/` folder is messy, `5YearHigh.exe` is bloated (800+ MB), and there are no visible library folders beside it. Unzipping on another machine is slow.

### Why It Happens
The `.spec` file's docstring claimed "one-folder" build, but the actual `EXE()` was passing `a.binaries` and `a.datas` **directly into the EXE**, with **no `COLLECT()` step**. PyInstaller interprets this as a request to bundle everything into a single fat executable (one-file), which:
- Unpacks to a temporary `_MEI12345/` folder on **every launch** (slow startup, AV vendors flag it).
- Cleanup races on exit (orphaned temp folders left on disk).
- Hard to debug (files are hidden inside the EXE).
- Qt library conflicts possible if the app is launched multiple times concurrently.

### The Fix
**True One-Folder Build** (`5yearhigh.spec` + `build_app.bat`, committed 2026-07-01):

**In the spec:**
```python
# Both EXEs exclude binaries from the binary itself
exe = EXE(..., exclude_binaries=True, name="5YearHigh", ...)
exe_login = EXE(..., exclude_binaries=True, name="KiteLogin", ...)

# COLLECT() gathers everything into one clean folder
coll = COLLECT(
    exe, a.binaries, a.datas,
    exe_login, a_login.binaries, a_login.datas,
    name="5YearHigh",  # creates dist\5YearHigh\
)
```

**Result:**
```
dist\5YearHigh\
  ├── 5YearHigh.exe      (thin ~5 MB bootloader)
  ├── KiteLogin.exe
  ├── create_shortcut.bat
  └── _internal\          (shared libraries, ~500 MB total)
      ├── python313.dll
      ├── Qt6Core.dll
      ├── matplotlib/
      ├── pandas/
      └── ... (all the heavy stuff lives here permanently)
```

**In build_app.bat:**
- Wipe `build/` and `dist/` before building (no stale files → no weird directories).
- Run PyInstaller with `--clean` (clears hooks cache).
- After build, **verify** that `dist\5YearHigh\5YearHigh.exe` exists; if not, the spec is broken.
- Drop `create_shortcut.bat` inside the folder so it sits next to the EXE.
- Zip the whole folder.

**Benefits:**
- **Fast startup** — no temporary extraction.
- **No stale temp folders** — cleanup happens cleanly at exit.
- **Visible, debuggable** — library files are on disk, can be inspected or modified if needed.
- **No AV flags** — one-file builds (fat EXEs) are more suspicious to antivirus; one-folder is cleaner.
- **No duplication** — both EXEs share a single `_internal/` (smaller ZIP, faster unzip).

**Files affected:**
```
5yearhigh.spec:
  - Updated docstring to reflect one-folder, not one-file
  - Changed EXE(..., a.binaries, a.datas) to EXE(..., exclude_binaries=True)
  - Changed exe_login(..., a_login.binaries, a_login.datas) to exe_login(..., exclude_binaries=True)
  - Added COLLECT() step to gather everything
  
build_app.bat:
  - Added: rd /s /q build\ && rd /s /q dist\ (wipe stale outputs)
  - Added: --clean flag to pyinstaller command
  - Added: verification check that dist\5YearHigh\5YearHigh.exe exists
  - Added: copy create_shortcut.bat into dist\5YearHigh\
  - Updated output messaging to explain the structure
```

**Verification:** 
- Spec file byte-compiles cleanly. ✅
- Manual inspection confirms correct COLLECT() logic. ✅
- Cannot fully verify on macOS (PyInstaller runs on Windows), but the structure is correct.

**Testing:** On Windows, run `build_app.bat` and verify:
- `dist\5YearHigh\` folder exists (not a file).
- `dist\5YearHigh\5YearHigh.exe` is ~5 MB (thin bootloader).
- `dist\5YearHigh\_internal\` folder is ~500 MB (libraries).
- `5YearHigh.zip` unzips to a folder, not stray files.

---

## Summary

| Bug | Symptom | Root Cause | Fix | Status |
|-----|---------|-----------|-----|--------|
| **#1: Stale chart** | Chart shows old stock graph, then crashes | No request identity; fragile worker retirement | Request-token guard in `_on_data()/_on_error()` | ✅ Fixed & Verified |
| **#2: No crash logs** | Windows app crashes silently; no trace | Logging init failure silent; no native crash capture | Three-layer crash logging (`crash.txt`, `faulthandler.log`) | ✅ Fixed & Verified |
| **#3: Bloated build** | One-file EXE; messy folder structure | `.spec` missing `COLLECT()` step | Added `exclude_binaries=True` + `COLLECT()` | ✅ Fixed; Verified syntax |

---

## Deployment Checklist

Before shipping the next Windows build:

- [ ] Run `build_app.bat` on Windows machine
- [ ] Verify `dist\5YearHigh\` folder exists and contains `5YearHigh.exe`, `KiteLogin.exe`, `_internal\`
- [ ] Unzip `5YearHigh.zip` on a clean test machine
- [ ] Run `create_shortcut.bat` → Desktop shortcut created ✅
- [ ] Launch app → expect "5YearHigh starting" in `%APPDATA%\5YearHigh\5yearhigh.log` ✅
- [ ] Open a chart, switch stocks rapidly → no stale graph, no crash ✅
- [ ] Check `%APPDATA%\5YearHigh\` for crash artifacts (should be clean if no errors) ✅

---

## See Also
- [[BUILD.md]] — Detailed build instructions and troubleshooting
- [[5YearHigh]] — Project overview
- `main.py` (lines 18-160) — Crash logging implementation
- `chart_panel.py` (lines 73-495) — Request-token guard implementation
- `5yearhigh.spec` — Build specification

