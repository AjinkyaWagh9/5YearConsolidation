# Building the Finance Suite for Windows

The result is one app folder containing both screeners:

```
FinanceSuite\
  FinanceSuite.exe      5YearHigh Pro + Consolidation as tabs
  KiteLogin.exe         daily login for both; --self-check verifies the install
  create_shortcut.bat   run once to put a shortcut on the Desktop
  _internal\            shared Python/Qt libraries (leave as is)
```

## Requirements (build machine)

- Windows 10 or 11, **64-bit**
- **64-bit** Python 3.10 – 3.13 from python.org, with "Add Python to PATH" ticked
  (32-bit Python can't address the memory the caches need)
- Microsoft Visual C++ Redistributable 2015–2022 (x64); most PCs already have it
- The whole repository checked out: the spec uses `finance_suite\`, `launchers\`,
  `5YearHigh\` (icons) and `Consolidation\data\` (seed files)

## One-time setup: credentials

Copy `finance_suite\core\kite_secrets.example.py` to `kite_secrets.py` in the
same folder and fill in your Kite Connect API key and secret. The build bundles
this file. It is git-ignored, so it never reaches GitHub. The build stops if
the file is missing.

## Build

Double-click `packaging\build_app.bat`, or run it from a terminal. It:

1. finds Python,
2. creates or reuses `packaging\.venv_build` and installs `packaging\requirements.txt`,
3. runs PyInstaller with `finance_suite.spec`,
4. runs `KiteLogin.exe --self-check` on the result and reports any FAIL lines,
5. zips the folder to `packaging\FinanceSuite.zip`.

## Install / update on a PC

1. Unzip `FinanceSuite.zip` anywhere, e.g. `C:\Apps\FinanceSuite` or `C:\Program Files\FinanceSuite`.
2. Run `create_shortcut.bat` once.
3. Each morning, run `KiteLogin.exe`: one browser login covers both screeners.
4. Start `FinanceSuite.exe`.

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
