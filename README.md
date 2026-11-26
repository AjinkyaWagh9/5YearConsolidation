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

**Daily login.** Running either app's login (or pasting a token into either
GUI) saves the token to one shared file, which both apps read: `data/` at the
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

## Tests

```
pytest                     # both suites, from the repo root
```

Tests run against temporary copies of both databases and token files
(`tools/isolate_data.py`); they never write to your live `data/` folders.

## Build (Windows)

These are unchanged: `5YearHigh\build_app.bat` and `Consolidation\build_app.bat`.
They need the whole repo checked out, because the specs pull in `finance_suite/`
and `launchers/`.
