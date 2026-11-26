@echo off
REM ============================================================================
REM  5YearHigh Pro - Desktop shortcut creator (Windows Batch Edition)
REM  Double-click this file once after unzipping 5YearHigh to create a
REM  desktop shortcut pointing to 5YearHigh.exe in this folder.
REM ============================================================================
cd /d "%~dp0"

if not exist "5YearHigh.exe" (
    echo [ERROR] 5YearHigh.exe was not found in this folder.
    echo         Make sure you have extracted all files from the zip first,
    echo         and that create_shortcut.bat is next to 5YearHigh.exe.
    echo.
    pause
    exit /b 1
)

echo Creating desktop shortcut for 5YearHigh Pro...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $d = $ws.SpecialFolders.Item('Desktop'); $s = $ws.CreateShortcut((Join-Path $d '5YearHigh.lnk')); $s.TargetPath = '%~dp05YearHigh.exe'; $s.WorkingDirectory = '%~dp0'; $s.IconLocation = '%~dp05YearHigh.exe'; $s.Description = '5YearHigh Pro'; $s.Save()"

if errorlevel 1 (
    echo [ERROR] Failed to create shortcut.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   Done. '5YearHigh' shortcut created on your Desktop.
echo ============================================================
echo.
pause
