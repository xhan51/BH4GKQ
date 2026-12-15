@echo off
chcp 65001 >nul
title BH4GKQ Uninstall
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1"
timeout /t 3 >nul
