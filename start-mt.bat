@echo off
chcp 65001 >nul
title Hy-MT3 翻译服务 (端口 9931)
rem llama-server.exe 放在 .\llama\，模型放在 .\models\Hy-MT3-1.8B-Q8_0.gguf
rem 也可用环境变量 HYSIMUL_LLAMA_SERVER / HYSIMUL_MT_PATH 指定
set "SERVER=%~dp0llama\llama-server.exe"
if defined HYSIMUL_LLAMA_SERVER set "SERVER=%HYSIMUL_LLAMA_SERVER%"
set "MODEL=%~dp0models\Hy-MT3-1.8B-Q8_0.gguf"
if defined HYSIMUL_MT_PATH set "MODEL=%HYSIMUL_MT_PATH%"
if not exist "%SERVER%" (
  echo 找不到 llama-server.exe：%SERVER%
  pause & exit /b 1
)
if not exist "%MODEL%" (
  echo 找不到模型：%MODEL%
  pause & exit /b 1
)
cd /d "%~dp0llama"
"%SERVER%" -m "%MODEL%" -c 4096 -ngl auto --host 127.0.0.1 --port 9931 --alias "Hy-MT3 1.8B" ^
  --fit on -fa auto --parallel 1 --split-mode layer --fit-target 512
pause
