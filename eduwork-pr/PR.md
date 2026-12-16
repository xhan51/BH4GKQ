> 本 PR 的提案与参考实现由 **EduWork（DeepSeek Harness）辅助编写**。

## 问题与修改

新增 `docs/proposals/live-caption/README.md` 与 `README_EN.md`：提议在 EduWork 中提供同声传译字幕能力
（本机音频 → 本地识别 → 本地翻译 → 置顶悬浮字幕条），并把接入方式、隐私边界、验收条件写清楚。

只加文档，不改代码。

背景：现有一个独立的 Windows 参考实现（https://github.com/xhan51/BH4GKQ）已完成并在本机实测（系统声音回环 / 麦克风、Silero VAD、
SenseVoice 多语言识别、Hy-MT3-1.8B 本地翻译、悬浮字幕条、副屏投屏、txt/srt 记录；
端到端 0.3–1.8 s）。项目是 Python + Tkinter，不适合直接塞进公版仓库，所以先提案，再按评审意见实现插件。

相关：#127（DSH 插件征集）、#146（语音输入提案）。

## 验证

- `node scripts/check-source-docs.mjs`
- 文档内链接检查（人工）
- 不涉及运行时行为，无桌面/登录验证

## 兼容性与后续事项

- 无接口与配置变更；不新增依赖；
- 模型（约 3.6 GB）不进仓库，由插件在首次启用时下载或指向本地目录；
- 首版建议仅 Windows x64，macOS 另议；
- 模型许可：Hy-MT3 Apache-2.0、SenseVoice FunASR v1.1（署名）、Silero VAD MIT、llama.cpp MIT。

## 说明

本提案与参考实现（BH4GKQ 本地同声传译字幕工具，Python + Tkinter）由 [EduWork](https://github.com/ECNU/EduWork)（DeepSeek Harness）辅助编写：需求梳理、代码、测试与文档均在 EduWork 会话中完成并联调验证。
