@echo off
setlocal
cd /d "%~dp0"

if not exist "Consolidation.exe" (
    echo [ERROR] Consolidation.exe was not found in this folder.
    echo         Make sure create_shortcut.bat is next to Consolidation.exe.
    echo.
    pause
    exit /b 1
)

echo Creating desktop shortcut for Consolidation Screener...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut('%USERPROFILE%\Desktop\Consolidation.lnk'); $s.TargetPath = '%~dp0Consolidation.exe'; $s.WorkingDirectory = '%~dp0'; $s.IconLocation = '%~dp0Consolidation.exe'; $s.Description = 'Consolidation Screener'; $s.Save()"

if errorlevel 1 (
    echo [ERROR] Failed to create shortcut.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   Done! 'Consolidation' shortcut created on your Desktop.
echo ============================================================
echo.
pause
endlocal
