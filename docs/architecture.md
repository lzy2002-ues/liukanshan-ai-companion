# V1 技术架构

## 已选技术

| 层 | 选择 | 职责 |
| --- | --- | --- |
| 桌面容器 | Electron | Windows 悬浮窗、窗口管理、托盘、通知、打包 |
| 界面 | React + TypeScript + Tailwind CSS | 对话、时间线、目标和记忆页面 |
| 桌面状态 | Zustand | 当前窗口、当日数据与交互状态 |
| 服务端 | Node.js + TypeScript + Express | API、模型调用、知乎接入、定时任务 |
| 数据 | Supabase / PostgreSQL | 用户、目标、事件、记忆、消息与任务执行记录 |
| 测试 | Playwright | 首次体验闭环和主要交互回归 |

## 边界

```text
Electron + React 桌面端
        │  只调用应用 API；不保存密钥
        ▼
Node / Express 服务
  ├── Supabase（结构化数据、认证、存储）
  ├── 赛事提供的模型 / 看山工作台
  └── 赛事提供的知乎官方 Skill / API
```

## 为什么采用

- 所有主要业务使用 JavaScript/TypeScript，适合团队借助 Codex 开发。
- Electron 对 Windows 桌面悬浮和多窗口成熟，首版交付风险低。
- PostgreSQL 适合表达用户、事件、目标、内容和共同记忆之间的关联。
- 密钥与 OAuth 仅驻留服务端，避免随安装包泄露。

## 运行原则

- 桌面端关闭后能否继续产生事件，取决于服务端/定时任务的部署方案；V1 先以演示可复现为目标。
- 外部接口不可用时，返回明确降级状态或演示数据标识，不能伪装成实时数据。
- 所有生活事件与任务执行均需要持久化状态，避免重复触发。
