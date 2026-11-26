@echo off
REM ============================================================================
REM  Finance Suite - Desktop shortcut creator (Windows Batch Edition)
REM  Double-click this file once after unzipping FinanceSuite to create a
REM  desktop shortcut pointing to FinanceSuite.exe in this folder.
REM ============================================================================
cd /d "%~dp0"

if not exist "FinanceSuite.exe" (
    echo [ERROR] FinanceSuite.exe was not found in this folder.
    echo         Make sure you have extracted all files from the zip first,
    echo         and that create_shortcut.bat is next to FinanceSuite.exe.
    echo.
    pause
    exit /b 1
)

echo Creating desktop shortcut for Finance Suite...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $d = $ws.SpecialFolders.Item('Desktop'); $s = $ws.CreateShortcut((Join-Path $d 'Finance Suite.lnk')); $s.TargetPath = '%~dp0FinanceSuite.exe'; $s.WorkingDirectory = '%~dp0'; $s.IconLocation = '%~dp0FinanceSuite.exe'; $s.Description = 'Finance Suite (5YearHigh Pro + Consolidation)'; $s.Save()"

if errorlevel 1 (
    echo [ERROR] Failed to create shortcut.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   Done. 'Finance Suite' shortcut created on your Desktop.
echo ============================================================
echo.
pause
