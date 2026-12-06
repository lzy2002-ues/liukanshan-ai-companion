# 口袋看山

摇一摇，和刘看山一起开启知乎奇遇。

口袋看山是一款结合 AI 陪伴与知乎内容探索的掌心萌宠：用户可以向刘看山倾诉，摇一摇发现相关内容，并通过助力与留言传递鼓励。

## 体验入口

- [在线体验](https://liukanshan-359936-9-1328981399.sh.run.tcloudbase.com/preview)
- [前端与服务源码](pocket-kanshan/)
- [本地运行说明](pocket-kanshan/README.md)

## 核心体验

- **陪伴对话**：向刘看山说话，获得回应。
- **摇一摇探索**：根据对话话题或随机发现知乎内容。
- **助力与来信**：向遇到的问题送出鼓励，查看收到的互动。

## 运行

源码位于 `pocket-kanshan/`，使用 Python 3.11 或更新版本。复制 `.env.example` 为 `.env` 并填写必要配置后，安装 `requirements.txt`，运行 `uvicorn handheld.app:app --port 8003 --env-file .env`，访问 `http://127.0.0.1:8003/preview`。语音、知乎等能力依赖对应服务的有效配置。

仓库中的 `docs/` 为项目早期规划资料；当前交付以 `pocket-kanshan/` 的 016 版源码为准。
