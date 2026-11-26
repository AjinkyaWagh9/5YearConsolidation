@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo.
echo ============================================================
echo   Consolidation Screener - Windows Build System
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

echo [ERROR] Python 3.10+ was not found on your system.
echo         Please install Python from https://www.python.org/downloads
echo         IMPORTANT: Check the box "Add python.exe to PATH" during setup.
echo.
goto :script_exit

:python_found
echo [INFO] Detected Python command: %PYTHON_CMD%
"%PYTHON_CMD%" --version
echo.

REM --- Step 2: Create or reuse virtual environment ---
if exist ".venv_build\Scripts\activate.bat" goto :reuse_venv

echo [1/4] Creating virtual environment: .venv_build
"%PYTHON_CMD%" -m venv .venv_build
if errorlevel 1 (
    echo [ERROR] Failed to create virtual environment.
    goto :script_exit
)
goto :activate_venv

:reuse_venv
echo [1/4] Reusing existing virtual environment: .venv_build

:activate_venv
call ".venv_build\Scripts\activate.bat"
if errorlevel 1 (
    echo [ERROR] Failed to activate virtual environment.
    goto :script_exit
)

REM --- Step 3: Install dependencies ---
echo [2/4] Installing dependencies from requirements.txt
python -m pip install --upgrade pip
pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies from requirements.txt
    goto :script_exit
)

REM --- Step 4: Build executable with PyInstaller ---
echo [3/4] Building standalone application with PyInstaller
if exist "build" rmdir /s /q "build"
if exist "dist" rmdir /s /q "dist"

pyinstaller --noconfirm --clean consolidation.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller compilation failed.
    goto :script_exit
)

if not exist "dist\Consolidation\Consolidation.exe" (
    echo [ERROR] Verification failed: dist\Consolidation\Consolidation.exe not found.
    goto :script_exit
)

REM --- Step 5: Bundle shortcut helper and data ---
echo [4/4] Packaging distribution files
if exist "create_shortcut.bat" copy /y "create_shortcut.bat" "dist\Consolidation\" >nul

if exist "data\Daily" goto :copy_data_daily
if exist "Daily" goto :copy_root_daily
goto :copy_db

:copy_data_daily
echo [INFO] Bundling data\Daily dataset into dist\Consolidation\data\Daily
if not exist "dist\Consolidation\data\Daily" mkdir "dist\Consolidation\data\Daily"
robocopy "data\Daily" "dist\Consolidation\data\Daily" /E /NFL /NDL /NJH /NJS /nc /ns /np >nul
goto :copy_db

:copy_root_daily
echo [INFO] Bundling Daily dataset into dist\Consolidation\data\Daily
if not exist "dist\Consolidation\data\Daily" mkdir "dist\Consolidation\data\Daily"
robocopy "Daily" "dist\Consolidation\data\Daily" /E /NFL /NDL /NJH /NJS /nc /ns /np >nul

:copy_db
if exist "data\consolidation.db" (
    if not exist "dist\Consolidation\data" mkdir "dist\Consolidation\data"
    copy /y "data\consolidation.db" "dist\Consolidation\data\" >nul
)
if exist "data\nse_equities.json" (
    if not exist "dist\Consolidation\data" mkdir "dist\Consolidation\data"
    copy /y "data\nse_equities.json" "dist\Consolidation\data\" >nul
)

if exist "Consolidation.zip" del /f /q "Consolidation.zip"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path 'dist\Consolidation' -DestinationPath 'Consolidation.zip' -Force"

echo.
echo ============================================================
echo   BUILD COMPLETED SUCCESSFULLY!
echo ============================================================
echo.
echo   App folder: dist\Consolidation\
echo     - Consolidation.exe   -- Launch Screener GUI
echo     - KiteLogin.exe       -- Morning Zerodha login CLI
echo     - create_shortcut.bat -- Run once to create Desktop shortcut
echo.
echo   Distribution Archive:
echo     - Consolidation.zip   -- Ready to share or extract
echo ============================================================
echo.

:script_exit
echo.
echo ============================================================
echo   Press any key to close this terminal...
echo ============================================================
pause >nul
endlocal
