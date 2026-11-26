@echo off
REM ============================================================================
REM  Finance Suite (5YearHigh Pro + Consolidation) - one-click Windows build
REM
REM  Double-click build.bat in the project folder (or this file). It will:
REM    1. find a suitable Python (64-bit, 3.10-3.13), or download the official
REM       Python 3.12.10 installer from python.org, verify its SHA-256 and
REM       install it for this user only (no admin, PATH untouched)
REM    2. ask for the Kite API key/secret if finance_suite\core\kite_secrets.py
REM       is missing
REM    3. create a build environment and download every dependency
REM    4. build the app with PyInstaller and run its self-check
REM    5. zip it and open the finished folder
REM
REM  Build tools live in %LOCALAPPDATA%\FinanceSuite-build (short paths, outside
REM  OneDrive/Downloads). Delete that folder to force a completely fresh build.
REM ============================================================================
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
title Finance Suite - Windows build

for %%I in ("%~dp0..") do set "PROJECT=%%~fI"
set "WORK=%LOCALAPPDATA%\FinanceSuite-build"
set "VENV=%WORK%\venv"
set "VPY=%VENV%\Scripts\python.exe"
set "PY_VERSION=3.12.10"
set "PY_SHA256=67b5635e80ea51072b87941312d00ec8927c4db9ba18938f7ad2d27b328b95fb"
set "PY_URL=https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
set "PY_DIR=%WORK%\python312"
set "PY_CHECK=import sys,struct; sys.exit(0 if (3,10)<=sys.version_info[:2]<=(3,13) and struct.calcsize('P')==8 else 1)"
set "SECRETS=%PROJECT%\finance_suite\core\kite_secrets.py"
set "DIST=%~dp0dist"
set "APP=%~dp0dist\FinanceSuite"
set "ZIP=%PROJECT%\FinanceSuite-Windows.zip"

echo.
echo ============================================================
echo   Finance Suite - Windows build
echo ============================================================
echo   Project : %PROJECT%
echo   Tools   : %WORK%
echo.

if not exist "%PROJECT%\finance_suite\shell.py" (
    echo [ERROR] This script must stay in the "packaging" folder of the project.
    goto :fail
)
if not exist "%WORK%" mkdir "%WORK%"

REM ---------------------------------------------------------------- 0. app closed?
tasklist /fi "imagename eq FinanceSuite.exe" 2>nul | find /i "FinanceSuite.exe" >nul
if not errorlevel 1 (
    echo [ERROR] FinanceSuite.exe is running. Close it, then run this again.
    goto :fail
)

REM ---------------------------------------------------------------- 1. credentials
echo [1/6] Kite API credentials
if exist "%SECRETS%" (
    echo       found finance_suite\core\kite_secrets.py
    goto :have_secrets
)
echo       finance_suite\core\kite_secrets.py is missing. Enter your Kite Connect
echo       app credentials once - they are saved in that file and bundled into the app.
echo.
set "KITE_KEY_IN="
set "KITE_SECRET_IN="
set /p "KITE_KEY_IN=      Kite API key    : "
set /p "KITE_SECRET_IN=      Kite API secret : "
if "%KITE_KEY_IN%"=="" goto :no_secrets
if "%KITE_SECRET_IN%"=="" goto :no_secrets
> "%SECRETS%" echo KITE_API_KEY = "%KITE_KEY_IN%"
>> "%SECRETS%" echo KITE_API_SECRET = "%KITE_SECRET_IN%"
echo       saved.
goto :have_secrets
:no_secrets
echo [ERROR] Both the API key and the API secret are needed.
goto :fail
:have_secrets
echo.

REM ---------------------------------------------------------------- 2. python
echo [2/6] Python (64-bit, 3.10 - 3.13)
set "PYTHON_CMD="
call :try_python "%PY_DIR%\python.exe"
if not defined PYTHON_CMD call :try_launcher 3.12
if not defined PYTHON_CMD call :try_launcher 3.13
if not defined PYTHON_CMD call :try_launcher 3.11
if not defined PYTHON_CMD call :try_launcher 3.10
if not defined PYTHON_CMD for /f "delims=" %%P in ('where python 2^>nul') do call :try_python "%%P"
if not defined PYTHON_CMD for %%V in (312 313 311 310) do call :try_python "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
if not defined PYTHON_CMD for %%V in (312 313 311 310) do call :try_python "%ProgramFiles%\Python%%V\python.exe"
if not defined PYTHON_CMD call :install_python
if not defined PYTHON_CMD (
    echo [ERROR] Could not find or install a suitable Python.
    goto :fail
)
echo       using %PYTHON_CMD%
"%PYTHON_CMD%" --version
echo.

REM ---------------------------------------------------------------- 3. build environment
echo [3/6] Build environment
if not exist "%VPY%" goto :make_venv
"%VPY%" -c "%PY_CHECK%" >nul 2>&1
if errorlevel 1 (
    echo       existing environment is broken or outdated - recreating it
    rmdir /s /q "%VENV%"
    goto :make_venv
)
echo       reusing %VENV%
goto :venv_ready
:make_venv
echo       creating %VENV%
"%PYTHON_CMD%" -m venv "%VENV%"
if errorlevel 1 (
    echo [ERROR] Could not create the build environment.
    goto :fail
)
:venv_ready
echo.

REM ---------------------------------------------------------------- 4. dependencies
echo [4/6] Downloading and installing dependencies (first run: several minutes)
"%VPY%" -m pip install --upgrade pip --disable-pip-version-check > "%WORK%\pip.log" 2>&1
"%VPY%" -m pip install -r "%~dp0requirements.txt" --disable-pip-version-check >> "%WORK%\pip.log" 2>&1
if errorlevel 1 (
    echo [ERROR] Installing dependencies failed. Last lines of %WORK%\pip.log:
    powershell -NoProfile -Command "Get-Content -Tail 30 '%WORK%\pip.log'"
    goto :fail
)
echo       done (details: %WORK%\pip.log)
echo.

REM ---------------------------------------------------------------- 5. build
echo [5/6] Building the app (a few minutes)
"%VPY%" -m PyInstaller --noconfirm --clean --workpath "%WORK%\pyinstaller" --distpath "%DIST%" "%~dp0finance_suite.spec" > "%WORK%\pyinstaller.log" 2>&1
if errorlevel 1 (
    echo [ERROR] PyInstaller failed. Last lines of %WORK%\pyinstaller.log:
    powershell -NoProfile -Command "Get-Content -Tail 40 '%WORK%\pyinstaller.log'"
    goto :fail
)
if not exist "%APP%\FinanceSuite.exe" (
    echo [ERROR] The build did not produce FinanceSuite.exe. See %WORK%\pyinstaller.log
    goto :fail
)
if exist "%~dp0create_shortcut.bat" copy /y "%~dp0create_shortcut.bat" "%APP%\" >nul
echo       built %APP%
echo.

REM ---------------------------------------------------------------- 6. verify + package
echo [6/6] Self-check of the built app
echo.
"%APP%\KiteLogin.exe" --self-check
set "CHECK_RESULT=%errorlevel%"
echo.
if exist "%ZIP%" del /f /q "%ZIP%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path '%APP%' -DestinationPath '%ZIP%' -Force"

echo ============================================================
if "%CHECK_RESULT%"=="0" (
    echo   BUILD COMPLETED
) else (
    echo   BUILD COMPLETED - but the self-check reported FAIL lines above.
    echo   Fix them before using or sharing this build.
)
echo ============================================================
echo.
echo   App folder : %APP%
echo       FinanceSuite.exe     both screeners - double-click to run
echo       KiteLogin.exe        optional daily browser login
echo       create_shortcut.bat  run once for a Desktop shortcut
echo   Zip        : %ZIP%
echo.
start "" explorer "%APP%"
goto :done

REM ============================================================================
:try_python
REM  %1 = path to python.exe; sets PYTHON_CMD if it is 64-bit Python 3.10-3.13
if defined PYTHON_CMD exit /b 0
if "%~1"=="" exit /b 0
if not exist "%~1" exit /b 0
echo %~1| find /i "WindowsApps" >nul
if not errorlevel 1 exit /b 0
"%~1" -c "%PY_CHECK%" >nul 2>&1
if errorlevel 1 exit /b 0
set "PYTHON_CMD=%~1"
exit /b 0

:try_launcher
REM  %1 = version for the py launcher, e.g. 3.12
if defined PYTHON_CMD exit /b 0
where py >nul 2>&1
if errorlevel 1 exit /b 0
for /f "delims=" %%E in ('py -%1 -c "import sys; print(sys.executable)" 2^>nul') do call :try_python "%%E"
exit /b 0

:install_python
echo       No suitable Python found. Downloading Python %PY_VERSION% (64-bit) from python.org...
set "PY_EXE=%WORK%\python-%PY_VERSION%-amd64.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; $ProgressPreference = 'SilentlyContinue'; Invoke-WebRequest -UseBasicParsing -Uri '%PY_URL%' -OutFile '%PY_EXE%'"
if errorlevel 1 (
    echo [ERROR] Download failed. Check the internet connection, or install 64-bit
    echo         Python 3.12 from python.org yourself and run this again.
    exit /b 0
)
powershell -NoProfile -ExecutionPolicy Bypass -Command "if ((Get-FileHash -Algorithm SHA256 '%PY_EXE%').Hash -ne '%PY_SHA256%') { exit 1 }"
if errorlevel 1 (
    echo [ERROR] The downloaded installer failed its SHA-256 check - deleted, not run.
    del /f /q "%PY_EXE%"
    exit /b 0
)
echo       verified. Installing for this user only into %PY_DIR% ...
"%PY_EXE%" /quiet InstallAllUsers=0 PrependPath=0 Include_launcher=0 Include_test=0 Include_doc=0 Shortcuts=0 AssociateFiles=0 "TargetDir=%PY_DIR%"
if errorlevel 1 (
    echo [ERROR] The Python installer failed.
    exit /b 0
)
call :try_python "%PY_DIR%\python.exe"
exit /b 0

:fail
echo.
echo ============================================================
echo   BUILD STOPPED - see the message above.
echo   Logs: %WORK%\pip.log and %WORK%\pyinstaller.log
echo ============================================================
echo.
pause
endlocal
exit /b 1

:done
pause
endlocal
exit /b 0
