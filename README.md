# Finance Suite: 5YearHigh Pro + Consolidation Screener

Both screeners are being merged into one app in phases. Each app still runs
and builds on its own.

## Layout

```
finance_suite/            importable code
  five_year_high/         5YearHigh Pro (was 5YearHigh/Scripts)
  consolidation/          Consolidation Screener (was Consolidation/*.py)
  core/                   shared auth, rate limiter, alerts, TickHub
  shell.py                the combined window (both screeners as tabs)
launchers/                entry scripts used by PyInstaller and for local runs
5YearHigh/                data/, tests/, Backtest/, build files, assets, docs
Consolidation/            data/, tests/, build files, docs
tools/golden_snapshot.py  regression check: screener output must not change
```

Each app's data stays in its own folder: `5YearHigh/data` and
`Consolidation/data` when running from source, and `%APPDATA%` when frozen.

## First-time setup

Copy `finance_suite/core/kite_secrets.example.py` to `kite_secrets.py` in the
same folder, then fill in your Kite Connect credentials. Both apps use this one
git-ignored file. You can set `KITE_API_KEY` and `KITE_API_SECRET` as
environment variables instead; they take precedence.

**Daily login.** Paste today's access token into either tab, or run
`KiteLogin`. The token is saved to one shared file. In the combined window the
other tab connects with it automatically, so you only paste once. The file is at `data/` at the
repo root when running from source, `%APPDATA%\FinanceSuite` when frozen. Log
in once a day and both apps are authenticated.

## Run from source (from the repo root)

```
python -m finance_suite                             # both screeners, one window (tabs)
python -m finance_suite.five_year_high              # 5YearHigh GUI
python -m finance_suite.five_year_high.kite_login   # 5YearHigh daily login
python -m finance_suite.consolidation               # Consolidation GUI
python -m finance_suite.consolidation.kite_login    # Consolidation daily login
```

In the combined window both screeners share one Kite connection, one rate
limiter and one alert stream. `FINANCE_SUITE_TABS=5yearhigh` (or `consolidation`)
opens just one tab. The standalone commands keep working.

Running a file directly also works, e.g. `python finance_suite/five_year_high/__main__.py`
or an IDE's "Run Python File" on `main.py` / `kite_login.py`.

## Logs

| File | What goes in it | Cap |
|---|---|---|
| `5YearHigh/data/5yearhigh.log` | 5YearHigh, the shared core, third-party libraries | 2 MB, rotated to `.1`–`.3` (8 MB max) |
| `Consolidation/data/screener.log` | Consolidation and the shared core | 2 MB, rotated to `.1`–`.3` (8 MB max) |
| `5YearHigh/data/crash.txt`, `faulthandler.log` | uncaught tracebacks and native crashes | trimmed at startup above 1 MB (one `.1` copy kept) |

The frozen build writes the same files under `%APPDATA%`. HTTP request lines
from `httpx` and the per-symbol volume-profile lines are no longer logged at
INFO. An identical warning or error from the same logger is written once per
5 minutes, and the next one carries the count of suppressed repeats. Setup
lives in `finance_suite/core/logsetup.py`.

## Tests

```
pytest                     # both suites, from the repo root
```

Tests run against temporary copies of both databases and token files
(`tools/isolate_data.py`); they never write to your live `data/` folders.

## Build (Windows)

**Combined app (recommended):** on the Mac run `python3 tools/make_windows_zip.py`,
copy the zip to Windows, unzip it and double-click **`build.bat`**. It installs
Python if needed, downloads every dependency and builds one folder with
`FinanceSuite.exe` (both screeners) and `KiteLogin.exe` (one daily login for
both). See [packaging/BUILD_WINDOWS.md](packaging/BUILD_WINDOWS.md).

The standalone builds still work: `5YearHigh\build_app.bat` and
`Consolidation\build_app.bat`. All builds need the whole repo checked out and
`finance_suite\core\kite_secrets.py` present.

```
python -m finance_suite.kite_login          # one daily login for both screeners
python -m finance_suite.selfcheck           # verify a checkout (no login, no network)
```
