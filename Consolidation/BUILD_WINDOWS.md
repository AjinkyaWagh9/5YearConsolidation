# Building Consolidation for Windows (Automated)

This guide explains how to automatically build the **Consolidation Screener** into a standalone Windows desktop application (`Consolidation.exe` and `KiteLogin.exe`).

---

## 1. System Requirements

* **Operating System**: Windows 10 or Windows 11 (64-bit)
* **Python**: Python 3.10, 3.11, or 3.12 (download from [python.org](https://www.python.org/downloads/))
  * *Important*: When installing Python, ensure you check **"Add Python to PATH"**.
* **Internet Connection**: Required on the first build to download Python packages.

---

## 2. Dependencies

All required dependencies are specified in [`requirements.txt`](requirements.txt):

| Category | Package | Purpose |
| :--- | :--- | :--- |
| **GUI Framework** | `PySide6>=6.5.0` | Desktop UI, Table Views, Multi-threading, Signals & Slots |
| **Data Engine** | `pandas>=2.0.0` | OHLCV historical time series handling & rolling windows |
| **Numerical Logic** | `numpy>=1.24.0` | Math calculations, mean corridor bounds, proximity curve |
| **Interactive Charting** | `matplotlib>=3.7.0` | High-performance interactive stock charts, corridor overlays & hover crosshairs |
| **Data Storage** | `pyarrow>=14.0.0` | High-performance Parquet format reading & writing |
| **Live Feeds & History** | `kiteconnect>=5.0.0` | Zerodha Kite Connect WebSocket ticks and daily incremental sync |
| **Networking & SSL** | `certifi`, `requests`, `urllib3` | Secure HTTPS downloads and API sessions |
| **Audio Alerts** | `sounddevice>=0.4.6` | Hardware audio alert playback (falls back to native Windows `winsound.Beep`) |
| **Packaging Tool** | `pyinstaller>=6.0.0` | Freezes Python code into native Windows executables |

---

## 3. One-Click Automatic Build

1. Open the project folder in Windows Explorer.
2. Double-click **`build.bat`** (or **`build_app.bat`**).
3. The automated script will:
   * Detect Python on your system (checking PATH and standard install directories).
   * Create an isolated build virtual environment (`.venv_build`).
   * Install and upgrade all dependencies from `requirements.txt`.
   * Clean any previous build artifacts.
   * Run PyInstaller using `consolidation.spec`.
   * Verify generated executables.
   * Package everything into a standalone zip file: **`Consolidation.zip`**.

---

## 4. Build Output Structure

After compilation completes, the output is located in:

```
dist\Consolidation\
├── Consolidation.exe        <- Double-click to launch the GUI screener
├── KiteLogin.exe            <- Daily morning Zerodha login helper (CLI)
├── create_shortcut.bat      <- Double-click to put a shortcut on Desktop
└── _internal\               <- Shared Python, Qt, and C++ runtime libraries
```

Additionally, **`Consolidation.zip`** is created in the project root for easy distribution.

---

## 5. Transferring Data to Windows (No Need to Rebuild From Scratch!)

You **DO NOT** need to rebuild the data from scratch. You can simply copy your existing 5-year data from Mac to Windows.

There are two easy ways:

### Option A: Transfer Before Running `build_app.bat` (Recommended)
1. When transferring the project folder to your Windows machine, ensure the `data\` folder (containing `Daily\`, `consolidation.db`, and `nse_equities.json`) is included inside the project folder.
2. Run `build_app.bat`.
3. The build script will **automatically copy** `data\Daily\`, `data\consolidation.db`, and `data\nse_equities.json` directly into `dist\Consolidation\data\`, and include them in `Consolidation.zip`!

### Option B: Paste Directly into Windows App (If Already Built)
If the app is already compiled on Windows, you can paste the files directly in either of these locations:

* **Location 1 (Next to the app)**:
  ```
  dist\Consolidation\data\Daily\     (or dist\Consolidation\Daily\)
  dist\Consolidation\data\consolidation.db
  ```
* **Location 2 (Standard Windows User Data)**:
  Press `Win + R`, type `%APPDATA%\Consolidation`, hit Enter, and paste:
  ```
  %APPDATA%\Consolidation\Daily\
  %APPDATA%\Consolidation\consolidation.db
  ```

The app is programmed to automatically detect the parquet files and database in both locations on startup!

---

## 6. Daily Operation on Windows

### Step 1: Authenticate with Kite (Morning)
Double-click `KiteLogin.exe`.
* A browser window will open asking for your Zerodha login + TOTP.
* Once logged in, the token is automatically captured and stored in `%APPDATA%\Consolidation\access_token.json`.

### Step 2: Run the Screener
Double-click `Consolidation.exe` (or your Desktop shortcut).
* The application loads cached stock data from `%APPDATA%\Consolidation\consolidation.db`.
* Connects live to WebSocket ticks if market hours are active.
* Scans all stocks for low-volatility consolidation bases after major multi-year drawdowns.

---

## 7. Data & Log File Storage

To ensure the application has write permissions without requiring Administrator privileges, all runtime data is stored in the standard Windows user application directory:

```
%APPDATA%\Consolidation\
├── consolidation.db        (SQLite database storing OHLCV histories & tokens)
├── access_token.json       (Encrypted daily Zerodha session token)
└── screener.log            (Application runtime & diagnostic logs)
```

---

## 8. Troubleshooting

* **"Python was not found"**: Ensure Python is installed from [python.org](https://www.python.org/downloads/) and that **"Add Python to PATH"** was checked during installation.
* **Antivirus False Positive**: Certain antivirus engines flag newly compiled PyInstaller binaries. Add `dist\Consolidation\` to your antivirus exclusion list or submit for whitelisting.
* **Clean Rebuild**: Simply run `build_app.bat` again — it automatically cleans previous build caches (`build\` and `dist\`).
