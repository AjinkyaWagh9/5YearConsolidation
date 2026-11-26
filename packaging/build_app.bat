@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo.
echo ============================================================
echo   Finance Suite (5YearHigh Pro + Consolidation) - Building Windows App
echo ============================================================
echo.

REM --- Step 1: Detect Python 3.10+ ---
set "PYTHON_CMD="

python --version >nul 2>&1
if not errorlevel 1 (
    set "PYTHON_CMD=python"
    goto :python_found
)

py --version >nul 2>&1
if not errorlevel 1 (
    set "PYTHON_CMD=py"
    goto :python_found
)

python3 --version >nul 2>&1
if not errorlevel 1 (
    set "PYTHON_CMD=python3"
    goto :python_found
)

if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" (
    set "PYTHON_CMD=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    goto :python_found
)
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PYTHON_CMD=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    goto :python_found
)
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" (
    set "PYTHON_CMD=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    goto :python_found
)
if exist "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" (
    set "PYTHON_CMD=%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    goto :python_found
)
if exist "%USERPROFILE%\AppData\Local\Programs\Python\Python313\python.exe" (
    set "PYTHON_CMD=%USERPROFILE%\AppData\Local\Programs\Python\Python313\python.exe"
    goto :python_found
)
if exist "%USERPROFILE%\AppData\Local\Programs\Python\Python312\python.exe" (
    set "PYTHON_CMD=%USERPROFILE%\AppData\Local\Programs\Python\Python312\python.exe"
    goto :python_found
)
if exist "%USERPROFILE%\AppData\Local\Programs\Python\Python311\python.exe" (
    set "PYTHON_CMD=%USERPROFILE%\AppData\Local\Programs\Python\Python311\python.exe"
    goto :python_found
)
if exist "%USERPROFILE%\AppData\Local\Programs\Python\Python310\python.exe" (
    set "PYTHON_CMD=%USERPROFILE%\AppData\Local\Programs\Python\Python310\python.exe"
    goto :python_found
)
if exist "C:\Python313\python.exe" (
    set "PYTHON_CMD=C:\Python313\python.exe"
    goto :python_found
)
if exist "C:\Python312\python.exe" (
    set "PYTHON_CMD=C:\Python312\python.exe"
    goto :python_found
)
if exist "C:\Python311\python.exe" (
    set "PYTHON_CMD=C:\Python311\python.exe"
    goto :python_found
)
if exist "C:\Python310\python.exe" (
    set "PYTHON_CMD=C:\Python310\python.exe"
    goto :python_found
)
if exist "C:\Program Files\Python313\python.exe" (
    set "PYTHON_CMD=C:\Program Files\Python313\python.exe"
    goto :python_found
)
if exist "C:\Program Files\Python312\python.exe" (
    set "PYTHON_CMD=C:\Program Files\Python312\python.exe"
    goto :python_found
)
if exist "C:\Program Files\Python311\python.exe" (
    set "PYTHON_CMD=C:\Program Files\Python311\python.exe"
    goto :python_found
)
if exist "C:\Program Files\Python310\python.exe" (
    set "PYTHON_CMD=C:\Program Files\Python310\python.exe"
    goto :python_found
)

echo [ERROR] Python was not found on PATH or common installation directories.
echo         Install Python 3.10+ from https://www.python.org/downloads
echo         and tick "Add Python to PATH" during setup, then re-run.
echo.
goto :script_exit

:python_found
echo [INFO] Detected Python command: %PYTHON_CMD%
"%PYTHON_CMD%" --version
echo.

REM --- Credentials check: the spec bundles finance_suite\core\kite_secrets.py ---
if not exist "..\finance_suite\core\kite_secrets.py" (
    if not "%FINANCE_SUITE_ALLOW_NO_SECRETS%"=="1" (
        echo [ERROR] finance_suite\core\kite_secrets.py is missing.
        echo         Copy kite_secrets.example.py to kite_secrets.py in that folder and fill in
        echo         your Kite API key and secret, then re-run this script.
        echo.
        goto :script_exit
    )
)

REM --- Step 2: Create or reuse virtual environment ---
if exist ".venv_build\Scripts\activate.bat" goto :reuse_venv

echo [1/4] Creating build virtual environment: .venv_build
"%PYTHON_CMD%" -m venv .venv_build
if errorlevel 1 (
    echo [ERROR] Failed to create virtual environment.
    goto :script_exit
)
goto :activate_venv

:reuse_venv
echo [1/4] Reusing existing build virtual environment: .venv_build

:activate_venv
call ".venv_build\Scripts\activate.bat"
if errorlevel 1 (
    echo [ERROR] Failed to activate virtual environment.
    goto :script_exit
)

REM --- Step 3: Install dependencies ---
echo [2/4] Installing dependencies from requirements.txt
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo [ERROR] Dependency installation failed.
    goto :script_exit
)

REM --- Step 4: Build app with PyInstaller ---
echo [3/4] Building the app with PyInstaller
if exist "build" rmdir /s /q "build"
if exist "dist" rmdir /s /q "dist"
python -m PyInstaller --noconfirm --clean finance_suite.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    goto :script_exit
)

if not exist "dist\FinanceSuite\FinanceSuite.exe" (
    echo [ERROR] Build did not produce dist\FinanceSuite\FinanceSuite.exe
    goto :script_exit
)

REM --- Step 5: Verify and package ---
echo [4/4] Verifying the build and packaging it
"dist\FinanceSuite\KiteLogin.exe" --self-check
if errorlevel 1 (
    echo.
    echo [WARNING] The self-check above reported failures. The app folder was still
    echo           created, but fix the FAIL lines before distributing it.
    echo.
)
if exist "create_shortcut.bat" copy /y "create_shortcut.bat" "dist\FinanceSuite\" >nul
if exist "FinanceSuite.zip" del /f /q "FinanceSuite.zip"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path 'dist\FinanceSuite' -DestinationPath 'FinanceSuite.zip' -Force"
echo.
echo ============================================================
echo   BUILD COMPLETED
echo ============================================================
echo.
echo   App folder : packaging\dist\FinanceSuite\
echo     - FinanceSuite.exe    (both screeners; double-click to run)
echo     - KiteLogin.exe       (daily login for both screeners)
echo     - create_shortcut.bat (run once for a desktop shortcut)
echo     - _internal\          (libraries - leave as is)
echo   Archive    : packaging\FinanceSuite.zip
echo.
echo   Check an installed copy any time with:  KiteLogin.exe --self-check
echo ============================================================
echo.
:script_exit
echo.
echo ============================================================
echo   Press any key to close this terminal...
echo ============================================================
pause >nul
endlocal
