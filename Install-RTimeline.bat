@echo off
setlocal
title RTimeline Installer
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-RTimeline.ps1"
if errorlevel 1 (
    echo.
    echo Setup did not finish. Read the error above and run this installer again.
    pause
    exit /b 1
)
echo.
echo RTimeline is installed. Open Blender, press N in the 3D Viewport, and choose RTimeline.
pause
