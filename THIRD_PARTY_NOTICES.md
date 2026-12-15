# 第三方组件与模型

本项目不随仓库分发模型权重。安装包中内置的组件如下，各自保留其原始许可与署名：

| 组件 | 用途 | 许可 | 来源 |
| --- | --- | --- | --- |
| Hy-MT3-1.8B | 翻译 | Apache-2.0 | https://huggingface.co/tencent/Hy-MT3-1.8B |
| SenseVoice | 多语言识别 | FunASR Model Open Source License v1.1 | https://github.com/FunAudioLLM/SenseVoice |
| Streaming Zipformer (bilingual zh-en) | 流式中英识别 | Apache-2.0 | https://github.com/k2-fsa/sherpa-onnx |
| Silero VAD | 语音活动检测 | MIT | https://github.com/snakers4/silero-vad |
| llama.cpp | 翻译模型推理 | MIT | https://github.com/ggml-org/llama.cpp |
| sherpa-onnx / onnxruntime | 识别模型推理 | Apache-2.0 / MIT | https://github.com/k2-fsa/sherpa-onnx |
| NumPy | 数值计算 | BSD-3-Clause | https://numpy.org |
| sounddevice / PortAudio | 录音 | MIT | https://python-sounddevice.readthedocs.io |
| PyAudio / PyAudioWPatch | WASAPI loopback | MIT | https://github.com/s0d3s/PyAudioWPatch |

插件/安装包中再分发上述组件时，请同时附上对应的许可文本。