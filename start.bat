@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
echo === Hy-Simul 本地同声传译 ===
curl.exe -s -o nul --max-time 3 http://127.0.0.1:9931/health
if errorlevel 1 (
  echo [!] 翻译服务未运行，请先双击 start-mt.bat
  pause
  exit /b 1
)
python simul.py %*
pause
