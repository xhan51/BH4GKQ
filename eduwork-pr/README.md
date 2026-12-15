# 提给 ECNU/EduWork 的 PR

这个文件夹是提 PR 用的材料：

```
proposal/README.md       提案正文（中文）
proposal/README_EN.md    提案正文（英文）
PR.md                    PR 标题与描述
```

## 方式一：提案 PR（推荐，先做这个）

1. Fork https://github.com/ECNU/EduWork
2. 从 main 建分支：`feat/live-caption`
3. 把 `proposal/` 里的两个文件放到 fork 的 `docs/proposals/live-caption/`
4. 提交并推送：`git add docs/proposals/live-caption && git commit -m "docs: 同声传译字幕提案"`
5. 在 GitHub 上开 Draft PR，标题：`docs: 同声传译字幕提案`，正文用 `PR.md`

## 方式二：直接在 issue 里征集意见

在 #127（[征集] 好用的 DSH 插件）或新开 issue 附上截图与这个提案链接，先看维护者是否接受形式。

## 提交前检查

- [ ] 分支名以 `feat/` 开头
- [ ] Draft PR，描述里写清问题、行为变化、验证命令
- [ ] 文档里没有本机路径、账号、密钥（本提案已检查）
- [ ] 涉及第三方模型时保留署名与许可
- [ ] 运行 `node scripts/check-source-docs.mjs`

## 需要的凭据

这台机器目前没有 GitHub 登录（没有 gh CLI，也没有凭据管理器条目）。
推送前需要在浏览器里登录 GitHub，或者由本人手动执行 git push。
## 本地已准备（本机状态）

- 本仓库已 git init，commit `267fd22`（30 个文件，不含模型）
- EduWork 浅克隆在 `D:\EduWork-pr`，分支 `feat/live-caption`，commit `01f4ea7`
  （只加了 `docs/proposals/live-caption/README.md` 与 `README_EN.md`）
- 已在该分支运行 `node scripts/check-source-docs.mjs`：838 files / 1157 links / broken: []
- 补丁：`eduwork-pr/live-caption.patch`