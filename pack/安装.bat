@echo off
chcp 65001 >nul
title BH4GKQ Setup
if not exist "%~dp0BH4GKQ.exe" (
  echo [!] BH4GKQ.exe not found next to this script.
  pause & exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
echo.
pause
