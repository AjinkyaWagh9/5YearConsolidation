@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo.
echo ============================================================
echo   5YearHigh Pro - Building Windows App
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
python -m PyInstaller --noconfirm --clean 5yearhigh.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    goto :script_exit
)

if not exist "dist\5YearHigh\5YearHigh.exe" (
    echo [ERROR] Build did not produce dist\5YearHigh\5YearHigh.exe
    goto :script_exit
)

REM --- Step 5: Final packaging ---
echo [4/4] Packaging distribution files
if exist "..\up_arrow.svg" copy /y "..\up_arrow.svg" "dist\5YearHigh\" >nul
if exist "..\down_arrow.svg" copy /y "..\down_arrow.svg" "dist\5YearHigh\" >nul
if exist "up_arrow.svg" copy /y "up_arrow.svg" "dist\5YearHigh\" >nul
if exist "down_arrow.svg" copy /y "down_arrow.svg" "dist\5YearHigh\" >nul
if exist "..\icon.ico" copy /y "..\icon.ico" "dist\5YearHigh\" >nul
if exist "icon.ico" copy /y "icon.ico" "dist\5YearHigh\" >nul
if exist "create_shortcut.bat" copy /y "create_shortcut.bat" "dist\5YearHigh\" >nul

if exist "5YearHigh.zip" del /f /q "5YearHigh.zip"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path 'dist\5YearHigh' -DestinationPath '5YearHigh.zip' -Force"
if exist "5YearHigh.zip" copy /y "5YearHigh.zip" "..\5YearHigh.zip" >nul 2>&1

echo.
echo ============================================================
echo   BUILD COMPLETED SUCCESSFULLY!
echo ============================================================
echo.
echo   App folder : dist\5YearHigh\
echo     - 5YearHigh.exe   (double-click to run)
echo     - KiteLogin.exe   (daily login helper)
echo     - _internal\     (libraries)
echo   Archive    : 5YearHigh.zip
echo ============================================================
echo.

:script_exit
echo.
echo ============================================================
echo   Press any key to close this terminal...
echo ============================================================
pause >nul
endlocal
