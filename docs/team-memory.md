# 团队共享记忆与交接

> 此文件是两位成员及各自 Codex 的共同上下文。每次开始工作先阅读；每次完成一个可交接的阶段后更新。不要记录密码、Token、API Key 或用户隐私数据。

## 已确认的产品方向

- 产品是 Windows 桌面 AI 陪伴 App；核心体验为：桌面偶遇 → 分享主题生活 → 知乎探索 → 共同目标 → 共同记忆。
- 刘看山不是普通聊天机器人、打卡工具或内容搬运器；它应有连续、可追溯的自主生活状态。
- 「吃饭、旅行、学习」等生活不是现实验证行为，而是知乎内容主题下的连续经历与月度记录。
- 知乎是刘看山生活素材的核心来源；真实数据只可来自赛事官方 Skill/API。接口尚未确认时，演示数据必须明确标注。
- 第一版优先 Windows，使用 Electron + React + TypeScript + Tailwind CSS + Zustand、Node.js + Express、Supabase/PostgreSQL 与 Playwright。

## 当前已完成

- 本地 Git 仓库已初始化。
- GitHub 公开仓库已创建：`https://github.com/lzy2002-ues/liukanshan-ai-companion`。
- 根目录 `AGENTS.md`、产品、架构、API、知乎接入和素材清单文档已建立。
- 素材目录已建立：`assets/original/` 与 `assets/processed/`。

## 当前尚未完成

- 将本地文档首次提交并推送至 GitHub。
- 邀请协作者并等待其接受邀请。
- 提供并登记刘看山官方素材。
- 确认赛事知乎 Skill/API 与看山工作台的实际权限、凭证、限流和调用格式。
- 设计文档批准后，才开始项目脚手架和产品代码。

## 下一步建议

1. 创建首个 Git 提交并推送文档。
2. 协作者克隆仓库，在 Codex 中打开仓库根目录。
3. 协作者让 Codex 先阅读 `AGENTS.md` 和本文件，再挑选一个 Issue/模块开始。
4. 根据赛事资料填写 `docs/zhihu-integration.md`。

## 交接模板

每次更新，在最上方新增一条：

```md
### YYYY-MM-DD — 工作主题

- 完成：
- 决定：
- 验证：
- 待办/阻塞：
- 接手建议：
```
