# BH4GKQ · 本地同声传译字幕

> 系统声音 → 断句 → 多语言识别 → 本地翻译 → 悬浮双语字幕。全程离线，只出字幕，不出语音。

![BH4GKQ 界面](docs/images/ui.png)

## 这是什么

Windows 桌面同声传译工具：把**电脑正在播放的声音**（视频、网课、会议、直播，经 WASAPI loopback 采集）
或**麦克风**里的语音，实时识别并翻译成目标语言，用一条置顶悬浮字幕条显示在屏幕上。
识别、翻译、断句全部在本机完成，音频不出电脑。

## 特性

| 模块 | 实现 |
| --- | --- |
| 音频输入 | WASAPI 系统声音回环 / 麦克风，设备选择会被记住 |
| 断句 | Silero VAD + 自适应前导缓冲 + 句级合并（避免吃字、避免碎句） |
| 识别 | SenseVoice int8 多语言（中/英/日/韩/粤，自动判别）；可选流式中英 Zipformer |
| 翻译 | Hy-MT3-1.8B Q8_0（llama.cpp，CUDA 可选），102 语种 |
| 显示 | 悬浮字幕条（置顶、可拖动、右键菜单、透明度/字号/颜色可调）+ 副屏全屏投屏 |
| 字幕模式 | 双语 / 仅译文 / 仅原文 |
| 记录 | 每次会话保存 txt + srt |
| 界面 | 深色 / 浅色主题，中文界面 |
| 自检 | `--doctor`（环境）、`--selftest`（识别 + 翻译端到端） |

## 延迟（实测）

测试机：AMD Ryzen 7 4800H + GTX 1650 4GB，识别在 CPU 4 线程，翻译在 GPU。

| 输入 | 识别 | 译文首字 | 端到端 |
| --- | --- | --- | --- |
| 中文 6.1 s | 58–197 ms | 172–314 ms | 330–724 ms |
| 英文 5.6 s | 224 ms | 331 ms | 779 ms |
| 日文 4.4 s | 174 ms | 257 ms | 675 ms |

英文视频（TED 4 分钟，系统声音输入）实测：端到端 1.1–1.8 s，译文首字 75–207 ms。
延迟随句子长度变化；测量脚本在 `tools/` 下。

## 安装

### A. 单文件安装包（推荐）

`BH4GKQ-Setup-1.0.exe`（2.55 GB）

> 本仓库只托管源码与文档：安装包体积超出 GitHub 托管范围，未随仓库发布；可按下方「打包」一节自行构建。

- 双击即可；装到 `%LOCALAPPDATA%\BH4GKQ`，自动创建桌面 / 开始菜单图标，可在「设置 → 应用」中卸载
- 内置全部组件：SenseVoice、Zipformer、Silero VAD、Hy-MT3-1.8B Q8_0、llama.cpp CUDA 运行时
- 装完自动启动；断网也能用

### B. 绿色版

把 `BH4GKQ-完整版` 文件夹整个拷走，双击 `BH4GKQ.exe`。
目录中需要有 `models\` 与 `llama\`（获取方式见 [docs/MODELS.md](docs/MODELS.md)）。

### C. 源码运行

```bash
pip install -r requirements.txt
python simul.py
```

源码不含模型，先用环境变量指向模型目录（见下文与 docs/MODELS.md），例如：

```powershell
$env:HYSIMUL_MODELS = 'D:\models'
$env:HYSIMUL_LLAMA_SERVER = 'D:\llama\llama-server.exe'
$env:HYSIMUL_MT_PATH = 'D:\models\Hy-MT3-1.8B-Q8_0.gguf'
python simul.py
```

## 命令行

```bash
python simul.py --doctor                     # 环境检查，写 doctor_report.txt
python simul.py --selftest                   # 端到端自检（翻译 + 识别）
python simul.py --wav a.wav --target en      # 翻译音频文件
python simul.py --engine streaming --target zh --wav a.wav
```

| 参数 | 说明 |
| --- | --- |
| `--engine multilingual\|streaming` | 识别引擎 |
| `--source auto\|zh\|en\|ja\|ko\|yue` | 源语言，默认自动判别 |
| `--target zh\|en\|ja\|ko\|...` | 目标语言 |
| `--fast` | 命令行模式不按实时速度喂音频 |

| 环境变量 | 用途 |
| --- | --- |
| `HYSIMUL_MODELS` | 模型根目录 |
| `HYSIMUL_LLAMA_SERVER` | `llama-server.exe` 路径 |
| `HYSIMUL_MT_PATH` | 翻译模型 gguf 路径 |
| `HYSIMUL_MT` | 外部翻译服务地址（默认 `http://127.0.0.1:9931/v1/chat/completions`） |

## 打包

```bash
python -m PyInstaller --noconfirm --clean --windowed --name BH4GKQ --icon icon.ico \
  --hidden-import ui_v2 --hidden-import pyaudiowpatch --collect-all pyaudiowpatch \
  --collect-all sherpa_onnx --collect-all sounddevice --collect-all numpy \
  --hidden-import sounddevice --hidden-import tkinter --hidden-import cffi \
  --distpath release simul.py
```

单文件安装包由 `pack/` 下的脚本 + WinRAR SFX 生成，见 `pack/sfx_comment.txt`。

> 提示：PyInstaller 的日志写在 stderr；PowerShell 只重定向 stdout 会误判为失败。

## 目录

```
simul.py              主程序：音频采集、VAD、识别、翻译、命令行
ui_v2.py              Tkinter 界面：主窗口、悬浮字幕条、副屏投屏、设置、录制
pack/                 Windows 安装脚本（Inno / SFX）与卸载脚本
tools/                开发与测量脚本
docs/                 模型获取说明、图片、EduWork 提案
eduwork-pr/           提给 ECNU/EduWork 的 PR 材料
```

## 已知边界

- **Windows x64**：WASAPI loopback 采集与置顶字幕条目前都是 Windows 专属；其他平台需要另做采集与窗口管理
- **单路音频**：一个 VAD → 一条流水线 → 一条字幕
- **不出语音**（无 TTS）；如需要，可接 llama.cpp 的 `/v1/audio/speech` 或 Windows SAPI
- **字幕级同传**：端到端 0.3–1.8 s，不是电话级 500 ms
- 识别语种为中文 / 英文 / 日语 / 韩语 / 粤语；翻译支持 102 语种
- Hy-MT3 偶尔会在长句上漏译或重复；限定 `--source` 一般会更稳
- GPU 加速仅 NVIDIA（CUDA）；无 GPU 时退回 CPU 也能运行

## 与 EduWork

这个工具是为 [EduWork](https://github.com/ECNU/EduWork) 的同传字幕能力做的候选实现；
提案与 PR 说明见 [eduwork-pr/README.md](eduwork-pr/README.md)。

## 许可

项目代码采用木兰宽松许可证第 2 版，见 [LICENSE](LICENSE)。
第三方组件与模型许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 致谢

- 翻译模型：Hy-MT3-1.8B（Tencent Hunyuan，Apache-2.0）
- 识别模型：SenseVoice（FunAudioLLM，FunASR Model License v1.1）
- 断句模型：Silero VAD（MIT）
- 推理运行时：sherpa-onnx、llama.cpp
- 交互灵感：讯飞同传的悬浮字幕条