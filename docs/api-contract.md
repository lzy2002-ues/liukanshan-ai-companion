# V1 API 数据契约

所有接口使用 JSON。成功响应包含 `data`，失败响应包含 `error.code` 和 `error.message`；所有写入资源都含 ISO 8601 格式的 `createdAt`、`updatedAt`。

## 核心对象

```ts
type GoalOwner = "user" | "liukanshan" | "shared";
type GoalStatus = "active" | "completed" | "paused" | "abandoned";
type EventStatus = "planned" | "in_progress" | "completed" | "skipped" | "failed";
type DataSource = "zhihu_official" | "demo" | "user" | "system";

interface LifeEvent {
  id: string;
  theme: "food" | "travel" | "learning" | string;
  title: string;
  occurredAt: string;
  status: EventStatus;
  source: DataSource;
  zhihuItemIds: string[];
  outcome?: string;
  participantUserIds: string[];
}

interface Goal {
  id: string;
  owner: GoalOwner;
  title: string;
  status: GoalStatus;
  progress: number;
  target: number;
  dueAt?: string;
  relatedEventIds: string[];
}

interface SharedMemory {
  id: string;
  title: string;
  summary: string;
  theme: string;
  occurredAt: string;
  lifeEventIds: string[];
  goalIds: string[];
  zhihuItemIds: string[];
  source: DataSource;
}
```

## 首版接口

| 方法与路径 | 输入 | 输出 | 用途 |
| --- | --- | --- | --- |
| `GET /api/today` | 无 | 今日计划、事件、目标 | 主窗口开场与今日页 |
| `POST /api/chat/messages` | `conversationId`, `content` | 助手消息、建议操作 | 对话 |
| `GET /api/life-events` | 可选日期、主题 | 事件列表 | 时间线 |
| `POST /api/life-events/plan` | 日期、主题偏好 | 计划事件 | 创建/确认日程 |
| `GET /api/goals` | 可选状态、归属 | 目标列表 | 目标页 |
| `POST /api/goals` | 标题、归属、目标值、期限 | 新目标 | 创建目标 |
| `PATCH /api/goals/:id` | 状态或进度 | 更新后目标 | 更新目标 |
| `GET /api/zhihu/*` | 由官方能力定义 | 内容/授权状态 | 知乎探索 |
| `GET /api/memories` | 可选主题 | 记忆列表 | 共同记忆 |
| `POST /api/memories` | 关联事件、目标、对话 | 新记忆 | 保存经历 |

## 隐私与数据来源

- `source = zhihu_official` 仅用于赛事官方接口实际返回的数据。
- 无官方接口或接口失败时使用 `source = demo`，客户端必须显示“演示内容”。
- 任何用户知乎个人数据必须有明确的官方授权字段与用途说明；没有授权就不存储、不请求。
