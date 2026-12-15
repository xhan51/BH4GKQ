# 模型与运行时

仓库不含权重。程序按下面的结构查找文件（相对程序目录或安装目录）：

```
models/
  sense-voice/        model.int8.onnx, tokens.txt
  zipformer-zh-en/    encoder.int8.onnx, decoder.onnx, joiner.int8.onnx, tokens.txt
  vad/                silero_vad.onnx
  Hy-MT3-1.8B-Q8_0.gguf
llama/
  llama-server.exe 及同目录的 dll（含 CUDA 运行时）
```

也可用环境变量覆盖：`HYSIMUL_MODELS`、`HYSIMUL_LLAMA_SERVER`、`HYSIMUL_MT_PATH`。

## 1. 识别：SenseVoice（sherpa-onnx 版）

- 下载：https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2
- 解包后把 `model.int8.onnx` 和 `tokens.txt` 放进 `models/sense-voice/`
- 许可：FunASR Model Open Source License Agreement v1.1（需保留模型名与来源署名）

## 2. 识别（可选）：流式中英 Zipformer

- 下载：https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20.tar.bz2
- 把 `encoder.int8.onnx`、`decoder.onnx`、`joiner.int8.onnx`、`tokens.txt` 放进 `models/zipformer-zh-en/`
- 只有选「流式中英」引擎时才需要

## 3. 断句：Silero VAD

- 下载：https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx
- 放到 `models/vad/silero_vad.onnx`
- 许可：MIT

## 4. 翻译：Hy-MT3-1.8B（GGUF）

- 下载：https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF（或 ModelScope 的 tencent/Hy-MT3-1.8B-GGUF）
- 取 `Hy-MT3-1.8B-Q8_0.gguf`，放到 `models/Hy-MT3-1.8B-Q8_0.gguf`
- 大小约 1.8 GB；许可：Apache-2.0
- 也可用 `Q6_K` 等更小的量化换显存，只要改 `HYSIMUL_MT_PATH`

## 5. 运行时：llama.cpp

- 下载：https://github.com/ggml-org/llama.cpp/releases 的 Windows 构建
  （如 `llama-bXXXX-bin-win-cuda-12.4-x64.zip` 与对应的 `cudart` 包）
- 解包后把 `llama-server.exe` 及其 dll 放进 `llama/`
- 无 NVIDIA 显卡时用 CPU 版构建也可以，启动参数会自动去掉 GPU 相关项
- 许可：MIT

## 6. 自检

```bash
python simul.py --doctor     # 检查模型与运行时是否齐备
python simul.py --selftest   # 识别 + 翻译端到端
```

PyInstaller 打包后的 exe 也支持同样的开关，结果写到 exe 旁边的 `doctor_report.txt` / `selftest.txt`。