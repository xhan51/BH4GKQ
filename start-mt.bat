@echo off
chcp 65001 >nul
title Hy-MT3 翻译服务 (端口 9931)
cd /d "D:\LocMod-Data\Environments\llama.cpp\runtime"
"D:\LocMod-Data\Environments\llama.cpp\runtime\llama-server.exe" ^
  -m "D:\LocMod-Data\ModelHub\hy-mt3-1_8b\Quantizations\Hy-MT3-1.8B-Q8_0.gguf" ^
  -c 4096 -ngl auto --host 127.0.0.1 --port 9931 --alias "Hy-MT3 1.8B" ^
  --fit on -fa auto --parallel 1 --device CUDA0 --split-mode layer --fit-target 512
pause
