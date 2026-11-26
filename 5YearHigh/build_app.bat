@echo off
setlocal
cd /d "%~dp0"
if exist "Build files\build_app.bat" (
    call "Build files\build_app.bat"
) else (
    echo [ERROR] "Build files\build_app.bat" not found.
    pause
    exit /b 1
)
endlocal
