# Building the Finance Suite for Windows

The result is one app folder containing both screeners:

```
FinanceSuite\
  FinanceSuite.exe      5YearHigh Pro + Consolidation as tabs
  KiteLogin.exe         daily login for both; --self-check verifies the install
  create_shortcut.bat   run once to put a shortcut on the Desktop
  _internal\            shared Python/Qt libraries (leave as is)
```

## One-click build

1. **On the Mac:** `python3 tools/make_windows_zip.py` writes
   `~/Desktop/FinanceSuite-project.zip` (about 1 MB: source plus build scripts,
   without databases, logs, tokens or git history). It includes your
   `kite_secrets.py`, so keep the zip private. Zipping the whole folder in
   Finder also works; the zip is just much larger.
2. **On Windows:** copy the zip over, right-click → *Extract All*, open the
   `FinanceSuite` folder and **double-click `build.bat`**.

`build.bat` then does everything:

| Step | What happens |
|---|---|
| 1. Credentials | Uses `finance_suite\core\kite_secrets.py`; if it's missing, asks for the API key and secret once and saves them there |
| 2. Python | Uses a suitable installed Python (64-bit, 3.10–3.13). If there is none, it downloads the official Python 3.12.10 installer from python.org, **checks its SHA-256**, and installs it for your user only: no admin rights, PATH left unchanged |
| 3. Build environment | Creates `%LOCALAPPDATA%\FinanceSuite-build\venv` (reused next time) |
| 4. Dependencies | Downloads and installs everything in `packaging\requirements.txt` |
| 5. Build | Runs PyInstaller with `finance_suite.spec` |
| 6. Verify | Runs `KiteLogin.exe --self-check` on the result, zips the app to `FinanceSuite-Windows.zip`, and opens the app folder |

The first run takes about 10–20 minutes, mostly downloads. Later runs reuse the
tools and take a few minutes. The finished app is in `packaging\dist\FinanceSuite\`.

What you need: Windows 10/11 64-bit and an internet connection. Windows may show
"Windows protected your PC" for `build.bat` because the zip came from another
computer: click *More info* → *Run anyway*.

Logs if something fails: `%LOCALAPPDATA%\FinanceSuite-build\pip.log` and
`pyinstaller.log`. To force a completely fresh build, delete the
`%LOCALAPPDATA%\FinanceSuite-build` folder.

## Install / update on a PC

1. Use `packaging\dist\FinanceSuite\` as it is, or unzip `FinanceSuite-Windows.zip`
   anywhere, e.g. `C:\Apps\FinanceSuite` or `C:\Program Files\FinanceSuite`.
2. Run `create_shortcut.bat` once.
3. Start `FinanceSuite.exe`. Each morning, paste today's access token into either
   tab and the other tab connects too. `KiteLogin.exe` is an optional browser
   login that does the same.

To update, replace the folder with the new build. Your data is not inside it.

## Where data lives

| What | Location |
|---|---|
| 5YearHigh database, logs, crash files | `%APPDATA%\5YearHigh\` |
| Consolidation database, logs, price history (`Daily\`) | `%APPDATA%\Consolidation\` |
| Today's Kite token, single-instance locks, self-check report | `%APPDATA%\FinanceSuite\` |

These are the same folders the standalone 5YearHigh and Consolidation apps
used, so existing data carries over. The large caches (about 180 MB and 160 MB)
are not bundled. They are built on first use with "Build Cache" / "Update Cache".

## Checking an installation

```
KiteLogin.exe --self-check
```

This prints a report and saves it to `%APPDATA%\FinanceSuite\self_check.txt`.
It checks that every module and library loads, that Qt's platform and SVG
plugins work, that the data folders are writable, that the databases open,
and that the price history, credentials and today's login are present. It
does not open a screener, log in, or use the network.

## Only one copy at a time

`FinanceSuite.exe` will not start while a standalone 5YearHigh or Consolidation
(or another suite) is running, and vice versa. A dialog explains why. Two
copies would write to the same database and open a second Kite connection. If
an app crashes, its lock is released automatically.

## Antivirus / SmartScreen

Unsigned PyInstaller apps that open network connections are sometimes flagged.
For your own PCs, add a Windows Defender exclusion for the app folder. To
distribute to other people, sign the two .exe files with a code-signing
certificate.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Build stops: `kite_secrets.py is missing` | See "One-time setup" above |
| App opens with a "could not start" tab | The other tab still works; details are in that app's log in `%APPDATA%` |
| "already running" dialog | Close the other window; check Task Manager for a leftover `FinanceSuite.exe` |
| Self-check: `Qt SVG image plugin` FAIL | Rebuild; make sure PySide6 installed fully in `.venv_build` |
| Nothing happens on launch | Check `%APPDATA%\5YearHigh\crash.txt` and `faulthandler.log` |
