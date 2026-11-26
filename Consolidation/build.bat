@echo off
cd /d "%~dp0"
call "build_app.bat"
if errorlevel 1 (
    echo.
    echo [ERROR] Build script terminated with error code %errorlevel%.
    pause
)
