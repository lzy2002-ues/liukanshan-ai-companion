# 口袋看山 ——摇一摇开始你的知乎奇遇

本包对应 CloudBase 的 liukanshan-016 版，整理日期为 2026 年 12 月 6 日。

## 文件

- `liukanshan-handheld-interaction.html` 为前端，背景、角色和图标已内嵌。
- `handheld/` 提供 FastAPI 服务、手机扫码页、设备绑定、助力和流式语音接口。
- `shake_core/` 提供话题处理和知乎内容匹配。
- 根目录的 Python 文件提供对话、讯飞转写、知乎内容和语音辅助能力。
- `Dockerfile`、`.dockerignore`、`cloudbaserc.json` 用于云托管部署。
- `.env` 包含队内运行配置，完整交接包中提供。`.env.example` 是可提交到 Git 的配置模板。

## 本地启动

使用 Python 3.11 或更新版本，在解压后的项目根目录运行。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn handheld.app:app --host 0.0.0.0 --port 8003 --env-file .env
```

前端打开 http://127.0.0.1:8003/preview ，接口文档打开 http://127.0.0.1:8003/docs 。

使用 GitHub 源码包时，先将 `.env.example` 复制为 `.env`，再从队内交接包填写密钥。运行依赖已按当前云端实际安装项整理，语音识别采用讯飞。切换本地 Whisper 模式时，另行安装 `openai-whisper==20250625` 并配置模型。

本机手机扫码联调时，将本机 `.env` 中的 `HANDHELD_PHONE_ORIGIN` 留空，让后端生成本机局域网确认页地址。知乎 OAuth 的回调地址要与赛事后台登记值一致，本机 OAuth 调试需要对应的 HTTPS 回调入口。

## 上传 GitHub

将 GitHub 源码包解压后的文件提交到仓库根目录。`.gitignore` 已忽略真实 `.env`、SQLite 数据、虚拟环境和压缩包，提交配置模板 `.env.example`。

完整交接包中的 `.env` 含实际访问密钥，供队友本地使用或录入部署平台环境变量。完整交接 ZIP 也按队内文件传递。

## 腾讯云部署

服务配置使用现有环境 `linear-echidna-d8gxicz0e1cf25c1d` 和服务 `liukanshan`，容器端口为 8080。现有部署保留平台配置时，可直接用项目根目录部署。

```powershell
pnpm --package=@cloudbase/cli dlx tcb cloudrun deploy -e linear-echidna-d8gxicz0e1cf25c1d -s liukanshan --source . --port 8080 --wait
```

GitHub 新建云托管服务时，将 `.env` 内的运行配置录入平台的环境变量设置。`.dockerignore` 会把真实 `.env` 排除在镜像之外。新域名需要同步设置 `HANDHELD_PHONE_ORIGIN`、`ZHIHU_OAUTH_REDIRECT_URI`，并在知乎赛事后台登记同一回调地址。

当前前端为 https://liukanshan-359936-9-1328981399.sh.run.tcloudbase.com/preview ，API 文档为 https://liukanshan-359936-9-1328981399.sh.run.tcloudbase.com/docs 。

SQLite 在首次启动时初始化，默认本地生成在项目目录和 `handheld/` 下。容器使用 `/data`，持久化运行时需要给这个目录挂载存储。

## 本次打包核对

前端和手机确认页与线上 016 版逐字节核对。保留首页随机知乎热榜匹配、对话后的话题匹配、统一的“直接摇一摇”按钮文字、四个虚拟身份、助力收件以及自填昵称优先显示的行为。
