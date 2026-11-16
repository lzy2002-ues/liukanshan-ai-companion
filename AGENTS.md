# 刘看山项目协作说明

## 产品原则

- 核心体验是：桌面偶遇 → 分享主题生活 → 知乎探索 → 共同目标 → 共同记忆。
- 刘看山的生活事件必须有结构化状态与来源；不能只生成随机文案。
- 吃饭、旅行、学习等生活主题应与知乎内容主题和月度经历关联。
- 知乎个人数据仅可通过赛事官方授权能力获取；禁止 Cookie 抓取、模拟登录和未授权爬取。

## 技术边界

- 桌面端：Electron + React + TypeScript + Tailwind CSS + Zustand。
- 服务端：Node.js + TypeScript + Express。
- 数据：Supabase / PostgreSQL。
- 测试：Playwright。
- 模型密钥、Supabase service key、OAuth secret 只能放在服务端环境变量；绝不提交到 Git。

## 文档优先

- 每次新会话开始时，先阅读本文件，再阅读 `docs/team-memory.md`、`docs/product-v1.md`、`docs/architecture.md` 和与当前工作相关的文档；不确定时先提问，不自行改写已确认决定。
- 每次完成可交接的工作后，更新 `docs/team-memory.md`：记录已完成内容、关键决定、遗留问题、下一步和验证结果。
- 修改产品边界时同步更新 `docs/product-v1.md`。
- 修改跨端数据字段或路由时同步更新 `docs/api-contract.md`。
- 任何知乎能力先登记 `docs/zhihu-integration.md` 的实际权限与限制。
- 新素材先登记 `docs/asset-inventory.md`，原始文件不得覆盖。

## Git 协作

- 每项工作使用 `codex/<scope>` 分支，例如 `codex/desktop-pet`。
- 提交应小而聚焦；不要混入无关格式化或重构。
- 合并前运行与改动相关的检查和测试，并在 Pull Request 中说明验证方式。
- 不覆盖他人未提交的改动，不执行破坏性 Git 操作。

## 当前目录约定

- `assets/original/`：官方原始素材，只读保存。
- `assets/processed/`：经确认可供 App 使用的素材副本。
- `docs/`：产品、架构、接口、素材与外部接入说明。
- 后续代码目录在基础架构获得批准后创建。
