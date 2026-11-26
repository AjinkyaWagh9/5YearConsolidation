# Building 5YearHigh Pro for Windows

This guide covers building and distributing **5YearHigh Pro** as a standalone, production-ready Windows desktop application.

---

## 1. Quick Start (One-Click Build)

On a Windows 10/11 machine with Python 3.10–3.13 installed:

```cmd
cd path\to\5YearHigh
build_app.bat
```

> **Note**: You can run `build_app.bat` either directly from the project root or from inside the `Build files\` folder.

### What Happens Automatically:
1. Detects Python 3.10+ (checks `PATH`, local app data, and standard program file directories).
2. Creates or reuses a clean virtual environment in `.venv_build\`.
3. Upgrades `pip` and installs all dependencies from `requirements.txt` + `pyinstaller`.
4. Executes PyInstaller with `--clean` using [Build files/5yearhigh.spec](file:///Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh/Build%20files/5yearhigh.spec).
5. Bundles UI assets (`up_arrow.svg`, `down_arrow.svg`, optional `icon.ico`) and `create_shortcut.bat`.
6. Produces a distribution zip archive: **`5YearHigh.zip`**.

---

## 2. Distribution Package Structure

The build produces a **one-folder** distribution under `dist\5YearHigh\`:

```text
dist\5YearHigh\
  ├── 5YearHigh.exe          # Main application (windowed GUI, no console)
  ├── KiteLogin.exe           # CLI helper for Zerodha daily login
  ├── create_shortcut.bat     # Creates a Desktop shortcut
  ├── up_arrow.svg            # UI sorting/status asset
  ├── down_arrow.svg          # UI sorting/status asset
  ├── icon.ico                # Application icon (if provided)
  └── _internal\              # Shared runtime (Python DLL, Qt6, Matplotlib, Pandas, etc.)
```

> [!IMPORTANT]
> **Why One-Folder instead of One-File?**
> A one-file executable unpacks ~800MB into a temporary `_MEIxxxx` directory on *every single launch*, drastically increasing startup latency, triggering aggressive antivirus heuristics, and risking crash loops if temporary files are locked. The one-folder structure launches instantly and allows `5YearHigh.exe` and `KiteLogin.exe` to share the same `_internal\` binaries.

---

## 3. Manual Step-by-Step Build

If you prefer building manually in an existing shell:

```cmd
REM 1. Navigate to Build files
cd "Build files"

REM 2. Create and activate virtual environment
python -m venv .venv_build
call .venv_build\Scripts\activate.bat

REM 3. Install dependencies
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller

REM 4. Build with PyInstaller
python -m PyInstaller --noconfirm --clean 5yearhigh.spec

REM 5. Copy helper scripts & assets
copy ..\up_arrow.svg dist\5YearHigh\
copy ..\down_arrow.svg dist\5YearHigh\
copy create_shortcut.bat dist\5YearHigh\
```

---

## 4. Dependencies Breakdown

Dependencies are specified in [requirements.txt](file:///Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh/requirements.txt):

| Category | Package | Version | Purpose |
| :--- | :--- | :--- | :--- |
| **GUI Framework** | `PySide6` | `>=6.5` | Modern Qt6 GUI widgets, SVG rendering, Fusion style |
| **Data & Computing** | `numpy` | `>=1.24` | Vectorized math, tone generation, moving windows |
| | `pandas` | `>=2.0` | Time series filtering, rolling highs, tabular data |
| | `yfinance` | `>=0.2.30` | Yahoo Finance fallback market data provider |
| | `tvdatafeed` | `git/zip` | Intraday OHLCV candlestick historical feed |
| | `websocket-client`| latest | WebSocket transport for live market streams |
| **Broker Integration** | `kiteconnect` | `>=5.0` | Zerodha Kite Connect API client |
| **Charting Engine** | `matplotlib` | `>=3.7` | Intraday & daily candlestick and indicator charts |
| **Networking & HTTP** | `httpx[http2]`| `>=0.27` | High-performance asynchronous HTTP/2 client |
| | `tenacity` | `>=8.2` | Resilient retries for API fetch operations |
| **Audio Alerts** | `sounddevice` | `>=0.4.6` | Parking sensor audio alert generation |
| **Reporting** | `openpyxl` | `>=3.1` | Excel spreadsheet export for closed positions |
| **OS Notifications** | `plyer` | `>=2.1` | Native Windows desktop notifications |
| **Build & Packaging** | `pyinstaller` | `>=6.0` | Desktop binary compiler and bundler |
| **Testing** | `pytest` | `>=7.0` | Test runner for test suites |

---

## 5. End-User Installation & First Run

1. Extract `5YearHigh.zip` anywhere on the target PC (e.g., `C:\Tools\5YearHigh` or `Documents`).
2. Double-click `create_shortcut.bat` once. It automatically locates the user's Desktop (supporting OneDrive-redirected desktops) and creates `5YearHigh.lnk`.
3. **Morning Login (Zerodha)**:
   - Double-click `KiteLogin.exe`.
   - Browser opens the Zerodha Kite login page. Complete 2FA/TOTP.
   - The token is captured and securely saved to `%APPDATA%\5YearHigh\access_token.json`.
4. Double-click `5YearHigh.exe` to run the application.

---

## 6. Runtime Storage & Crash Logging on Windows

Because the application folder may reside in a read-only directory, all runtime data, databases, and diagnostic logs are stored under the current user's profile:

```text
%APPDATA%\5YearHigh\
  ├── stock_cache.db       # SQLite local database (historical OHLCV cache)
  ├── access_token.json    # Daily Zerodha access token
  ├── 5yearhigh.log        # Rolling diagnostic application log (2MB x 3 backups)
  ├── crash.txt            # Unhandled Python thread exceptions
  └── faulthandler.log     # Low-level C++/Qt segfaults and hard aborts
```

### Accessing Logs on Windows:
- Press **Win + R**, paste `%APPDATA%\5YearHigh`, and press Enter.

---

## 7. Pre-Shipment Validation Checklist

Before releasing a new Windows build:

- [ ] All unit tests pass (`pytest`).
- [ ] `build_app.bat` completes with exit code 0.
- [ ] `dist\5YearHigh\5YearHigh.exe` and `dist\5YearHigh\KiteLogin.exe` are present.
- [ ] `up_arrow.svg`, `down_arrow.svg`, and `create_shortcut.bat` are copied into `dist\5YearHigh\`.
- [ ] Tested on a clean Windows machine without Python pre-installed.
- [ ] Checked `%APPDATA%\5YearHigh\5yearhigh.log` to confirm logging initializes cleanly.
- [ ] Tested audio alert sound and OS toast notification.
