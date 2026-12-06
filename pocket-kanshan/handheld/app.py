"""刘看山掌机前端联调服务。"""
import argparse
import base64
import hashlib
import hmac
import html
import io
import os
import re
import secrets
import socket
import sqlite3
import time
from contextlib import asynccontextmanager, closing
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal, Optional
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
import qrcode

from handheld import release, windows_device
import main as toy

DATABASE_PATH = Path(os.environ.get("HANDHELD_DATABASE_PATH") or Path(__file__).with_name("handheld.sqlite3"))
PREVIEW_HTML = Path(__file__).resolve().parent.parent / "liukanshan-handheld-interaction.html"
DIALOGUE_HTML = Path(__file__).resolve().parent.parent / "liukanshan-dialogue.html"
bearer = HTTPBearer(auto_error=False)

ONLINE_WINDOW_SECONDS = 180

VIRTUAL_USERS: tuple[dict[str, object], ...] = (
    {
        "device_id": "VIRTUAL-01",
        "user_id": "usr_virtual_01",
        "display_name": "阿禾",
        "activation_code": "100001",
        "pet_avatar_id": "liukanshan_01",
        "topics": ("实习", "秋招", "面试", "简历", "职场", "工作", "焦虑", "成长", "考研", "毕业", "offer"),
        "preset_title": "秋招找实习一直没回音，大家是怎么稳住心态继续改简历的？",
        "preset_content": "把每次面试被问到的问题记下来，哪怕今天只改好一段项目经历也算前进。慢一点没关系，属于你的机会正在路上。",
        "preset_likes": 128,
    },
    {
        "device_id": "VIRTUAL-02",
        "user_id": "usr_virtual_02",
        "display_name": "雪团子",
        "activation_code": "100002",
        "pet_avatar_id": "liukanshan_02",
        "topics": ("ai", "大模型", "编程", "python", "代码", "算法", "硬件", "esp32", "科技", "数码", "黑客松", "开发"),
        "preset_title": "独立开发或参加黑客松时，有哪些让你幸福感暴增的 AI 编程技巧？",
        "preset_content": "先把最小可运行的闭环跑通，再一步步打磨交互细节。和队友一起把脑海里的点子做成能摸到的掌机，本身就超酷！",
        "preset_likes": 256,
    },
    {
        "device_id": "VIRTUAL-03",
        "user_id": "usr_virtual_03",
        "display_name": "小山",
        "activation_code": "100003",
        "pet_avatar_id": "liukanshan_03",
        "topics": ("情绪", "累", "休息", "失眠", "睡眠", "心理", "压力", "开心", "日常", "生活", "散步", "放松"),
        "preset_title": "觉得很累想停下来休息一天，为什么心里总会有负罪感？",
        "preset_content": "允许自己偶尔电量不足，就像掌机也需要待机充电一样。今天好好睡一觉、吹吹晚风，明天醒来又是元气满满的小看山。",
        "preset_likes": 192,
    },
    {
        "device_id": "VIRTUAL-04",
        "user_id": "usr_virtual_04",
        "display_name": "小北极",
        "activation_code": "100004",
        "pet_avatar_id": "liukanshan_04",
        "topics": ("电影", "音乐", "读书", "旅行", "运动", "跑步", "摄影", "美食", "游戏", "动漫", "周末"),
        "preset_title": "有哪些适合一个人在周末安静看完的高分电影或好书？",
        "preset_content": "泡一杯热茶看一部治愈系老电影，看着银幕里的雪地和远方，好像积攒了一整周的疲惫都被轻轻接住了。",
        "preset_likes": 164,
    },
)
VIRTUAL_BY_DEVICE = {str(item["device_id"]): item for item in VIRTUAL_USERS}
VIRTUAL_BY_USER = {str(item["user_id"]): item for item in VIRTUAL_USERS}

def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def make_device_token(activation_code: str) -> str:
    return hmac.new(
        activation_code.encode("utf-8"),
        b"liukanshan-device-access",
        hashlib.sha256,
    ).hexdigest()


def clean_zhihu_text(raw: str, max_len: int = 220) -> str:
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    without_tags = re.sub(r"<[^>]+>", "", unescaped)
    compact = re.sub(r"\s+", " ", without_tags).strip()
    if len(compact) <= max_len:
        return compact
    clipped = compact[: max_len - 1].rstrip("，,、；;：: ")
    return clipped + "…"


def connect_database() -> sqlite3.Connection:
    connection = sqlite3.connect(DATABASE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def seed_virtual_users(connection: sqlite3.Connection) -> None:
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    now_ts = int(time.time())
    for item in VIRTUAL_USERS:
        device_id = str(item["device_id"])
        user_id = str(item["user_id"])
        display_name = str(item["display_name"])
        activation_code = str(item["activation_code"])
        pet_avatar_id = str(item["pet_avatar_id"])
        token = make_device_token(activation_code)
        connection.execute(
            """
            INSERT INTO devices (device_id, user_id, display_name, activation_code_hash, access_token_hash, is_virtual)
            VALUES (?, ?, ?, ?, ?, 1)
            ON CONFLICT(device_id) DO UPDATE SET
                display_name = excluded.display_name,
                activation_code_hash = excluded.activation_code_hash,
                access_token_hash = COALESCE(devices.access_token_hash, excluded.access_token_hash),
                is_virtual = 1
            """,
            (device_id, user_id, display_name, digest(activation_code), digest(token)),
        )
        connection.execute(
            """
            INSERT INTO avatars (user_id, pet_avatar_id, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO NOTHING
            """,
            (user_id, pet_avatar_id, now_iso),
        )
        preset_card_id = f"preset_{user_id}"
        preset_url = f"https://www.zhihu.com/question/6880000{device_id[-2:]}"
        connection.execute(
            """
            INSERT INTO card_authors (
                card_id, author_user_id, title, content, zhihu_url, zhihu_author,
                base_likes, source_type, keywords, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'preset', ?, ?)
            ON CONFLICT(card_id) DO UPDATE SET
                title = excluded.title,
                content = excluded.content,
                zhihu_url = excluded.zhihu_url,
                base_likes = excluded.base_likes
            """,
            (
                preset_card_id,
                user_id,
                str(item["preset_title"]),
                str(item["preset_content"]),
                preset_url,
                display_name,
                int(item["preset_likes"]),
                " ".join(str(t) for t in item["topics"][:3]),
                now_ts,
            ),
        )


def initialize_database() -> None:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS qr_sessions (
                desktop_hash TEXT PRIMARY KEY, phone_hash TEXT UNIQUE NOT NULL,
                check_code TEXT NOT NULL, expires INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending', guest_id TEXT
            )
        """)
        qr_cols = {r["name"] for r in connection.execute("PRAGMA table_info(qr_sessions)")}
        if "nickname" not in qr_cols:
            connection.execute("ALTER TABLE qr_sessions ADD COLUMN nickname TEXT")
        if "virtual_device_id" not in qr_cols:
            connection.execute("ALTER TABLE qr_sessions ADD COLUMN virtual_device_id TEXT")
        connection.execute("""CREATE TABLE IF NOT EXISTS qr_oauth (
            state_hash TEXT PRIMARY KEY, phone_hash TEXT UNIQUE NOT NULL
            REFERENCES qr_sessions(phone_hash) ON DELETE CASCADE,
            nickname TEXT NOT NULL DEFAULT '')""")
        oauth_cols = {row["name"] for row in connection.execute("PRAGMA table_info(qr_oauth)")}
        if "nickname" not in oauth_cols:
            connection.execute("ALTER TABLE qr_oauth ADD COLUMN nickname TEXT NOT NULL DEFAULT ''")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS devices (
                device_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                activation_code_hash TEXT NOT NULL,
                access_token_hash TEXT UNIQUE,
                memory_consent INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        device_cols = {r["name"] for r in connection.execute("PRAGMA table_info(devices)")}
        if "is_virtual" not in device_cols:
            connection.execute("ALTER TABLE devices ADD COLUMN is_virtual INTEGER NOT NULL DEFAULT 0")
        if "last_seen_at" not in device_cols:
            connection.execute("ALTER TABLE devices ADD COLUMN last_seen_at INTEGER NOT NULL DEFAULT 0")

        connection.execute("""CREATE TABLE IF NOT EXISTS match_topics (
            user_id TEXT PRIMARY KEY REFERENCES devices(user_id), keywords TEXT NOT NULL)""")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS user_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL REFERENCES devices(user_id),
                question TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS shake_history (
                user_id TEXT NOT NULL REFERENCES devices(user_id),
                card_id TEXT NOT NULL,
                seen_at INTEGER NOT NULL,
                PRIMARY KEY (user_id, card_id)
            )
        """)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                message_id TEXT PRIMARY KEY,
                recipient_user_id TEXT NOT NULL REFERENCES devices (user_id),
                type TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                read_at TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS pet_moods (
                user_id TEXT PRIMARY KEY NOT NULL REFERENCES devices (user_id),
                mood TEXT NOT NULL
            )
            """
        )
        connection.execute("""
            CREATE TABLE IF NOT EXISTS avatars (
                user_id TEXT PRIMARY KEY REFERENCES devices(user_id),
                pet_avatar_id TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS card_authors (
                card_id TEXT PRIMARY KEY NOT NULL,
                author_user_id TEXT NOT NULL REFERENCES devices(user_id)
            )
        """)
        existing_card_cols = {row["name"] for row in connection.execute("PRAGMA table_info(card_authors)")}
        if "title" not in existing_card_cols:
            connection.execute("ALTER TABLE card_authors ADD COLUMN title TEXT NOT NULL DEFAULT ''")
        if "content" not in existing_card_cols:
            connection.execute("ALTER TABLE card_authors ADD COLUMN content TEXT NOT NULL DEFAULT ''")
        if "zhihu_url" not in existing_card_cols:
            connection.execute("ALTER TABLE card_authors ADD COLUMN zhihu_url TEXT NOT NULL DEFAULT ''")
        if "zhihu_author" not in existing_card_cols:
            connection.execute("ALTER TABLE card_authors ADD COLUMN zhihu_author TEXT NOT NULL DEFAULT ''")
        if "base_likes" not in existing_card_cols:
            connection.execute("ALTER TABLE card_authors ADD COLUMN base_likes INTEGER NOT NULL DEFAULT 0")
        if "source_type" not in existing_card_cols:
            connection.execute("ALTER TABLE card_authors ADD COLUMN source_type TEXT NOT NULL DEFAULT 'post'")
        if "keywords" not in existing_card_cols:
            connection.execute("ALTER TABLE card_authors ADD COLUMN keywords TEXT NOT NULL DEFAULT ''")
        if "updated_at" not in existing_card_cols:
            connection.execute("ALTER TABLE card_authors ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0")

        connection.execute("""
            CREATE TABLE IF NOT EXISTS card_cheers (
                sender_user_id TEXT NOT NULL REFERENCES devices(user_id),
                client_action_id TEXT NOT NULL,
                card_id TEXT NOT NULL REFERENCES card_authors(card_id),
                message_id TEXT NOT NULL UNIQUE REFERENCES messages(message_id),
                PRIMARY KEY (sender_user_id, client_action_id)
            )
        """)
        seed_virtual_users(connection)
        release.initialize_tables(connection)


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    app.state.chat_replies = {}
    app.state.chat_in_flight = {}
    app.state.chat_lock = Lock()
    provider = release.create_provider()
    app.state.shake_zhihu = provider
    try:
        yield
    finally:
        await provider.close()


app = FastAPI(
    title="刘看山掌机联调后端",
    lifespan=lifespan,
    openapi_tags=[{"name": name} for name in ("设备绑定", "虚拟测试用户", "首页与宠物互动", "看山对话", "摇一摇与知乎匹配", "助力与来信")],
    swagger_ui_parameters={"persistAuthorization": True, "docExpansion": "none"},
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


app.add_middleware(release.RequestSizeLimit)


@app.get("/", include_in_schema=False)
def entry() -> RedirectResponse:
    return RedirectResponse("/preview" if PREVIEW_HTML.is_file() else "/docs")


@app.get("/preview", include_in_schema=False)
def handheld_preview() -> FileResponse:
    if not PREVIEW_HTML.is_file():
        raise HTTPException(404, "请先将 liukanshan-handheld-interaction.html 放在 main.py 同一目录")
    return FileResponse(PREVIEW_HTML, media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/dialogue", include_in_schema=False)
def dialogue_preview() -> FileResponse:
    if not DIALOGUE_HTML.is_file():
        raise HTTPException(404, "请先将对话页前端文件 liukanshan-dialogue.html 放在项目根目录")
    return FileResponse(DIALOGUE_HTML, media_type="text/html", headers={"Cache-Control": "no-store"})


class BindRequest(BaseModel):
    device_id: str = Field(min_length=1, max_length=64)
    activation_code: str = Field(min_length=1, max_length=128)


class BindResponse(BaseModel):
    display_name: str
    user_id: str
    device_id: str
    access_token: str
    memory_consent: bool
    pet_avatar_id: str | None = None
    is_virtual: bool = False


class VirtualUserItem(BaseModel):
    device_id: str
    user_id: str
    display_name: str
    pet_avatar_id: str
    online: bool = False
    unread_count: int = 0


class HomeResponse(BaseModel):
    pet_mood: str
    pet_state: str
    unread_count: int


class QrTicket(BaseModel):
    ticket: str = Field(min_length=32, max_length=128)


class PhoneNickname(QrTicket):
    nickname: Annotated[str, StringConstraints(strip_whitespace=True, max_length=24)] = ""


class PhoneChoice(PhoneNickname):
    virtual_device_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] = ""


def _resolve_public_origin(request: Request) -> str:
    configured = os.getenv("HANDHELD_PHONE_ORIGIN", "").rstrip("/")
    if configured:
        return configured
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    forwarded_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    scheme = forwarded_proto if forwarded_proto in {"http", "https"} else request.url.scheme
    host = request.url.hostname or "127.0.0.1"
    if host in {"localhost", "127.0.0.1", "::1"}:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))
                lan_ip = probe.getsockname()[0]
                port = request.url.port
                return f"{scheme}://{lan_ip}:{port}" if port else f"{scheme}://{lan_ip}"
        except OSError:
            pass
    if forwarded_host:
        return f"{scheme}://{forwarded_host}".rstrip("/")
    return str(request.base_url).rstrip("/")


@app.post("/auth/qr/start", tags=["设备绑定"], summary="生成掌机演示登录二维码")
def start_pairing(request: Request):
    origin_header = (request.headers.get("origin") or "").rstrip("/")
    if origin_header:
        origin_host = urlsplit(origin_header).netloc.lower()
        req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip().lower()
        allowed_custom = urlsplit(os.getenv("HANDHELD_PHONE_ORIGIN", "")).netloc.lower()
        if origin_host and origin_host not in {req_host, allowed_custom}:
            raise HTTPException(403, "请从掌机预览页发起扫码登录")
    desktop, phone = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    check_code = f"{secrets.randbelow(1000000):06}"
    origin = _resolve_public_origin(request)
    url = f"{origin}/pair#{phone}"
    image = io.BytesIO()
    qrcode.make(url).save(image, format="PNG")
    now = int(time.time())
    ttl = 300 if os.getenv("ZHIHU_OAUTH_APP_ID") else 180
    with closing(connect_database()) as db, db:
        db.execute("DELETE FROM qr_sessions WHERE expires <= ?", (now,))
        if db.execute("SELECT COUNT(*) FROM qr_sessions").fetchone()[0] >= 512:
            raise HTTPException(429, "扫码请求较多，请稍后重试")
        db.execute(
            "INSERT INTO qr_sessions(desktop_hash,phone_hash,check_code,expires) VALUES (?,?,?,?)",
            (digest(desktop), digest(phone), check_code, now + ttl),
        )
    return {
        "device_code": desktop,
        "user_code": check_code,
        "expires_in": ttl,
        "interval": 1,
        "verification_uri_complete": url,
        "qr_image_data_url": "data:image/png;base64," + base64.b64encode(image.getvalue()).decode(),
    }


@app.get("/pair", include_in_schema=False)
def phone_confirmation():
    return FileResponse(
        Path(__file__).with_name("pair.html"),
        media_type="text/html",
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@app.post("/auth/qr/phone/{action}", tags=["设备绑定"], summary="手机查看、确认或取消演示登录")
def phone_action(action: Literal["scan", "confirm", "deny"], body: PhoneChoice):
    chosen_virtual = body.virtual_device_id if body.virtual_device_id in VIRTUAL_BY_DEVICE else ""
    now = int(time.time())
    with closing(connect_database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM qr_sessions WHERE phone_hash=? AND expires>?",
            (digest(body.ticket), now),
        ).fetchone()
        if not row:
            raise HTTPException(410, "二维码已过期，请在掌机刷新")
        status = row["status"]
        if status in {"pending", "scanned"}:
            status = {"scan": "scanned", "confirm": "confirmed", "deny": "denied"}[action]
            nickname = body.nickname if action == "confirm" else None
            if action == "confirm" and chosen_virtual:
                nickname = str(VIRTUAL_BY_DEVICE[chosen_virtual]["display_name"])
            db.execute(
                "UPDATE qr_sessions SET status=?, nickname=?, virtual_device_id=? WHERE phone_hash=?",
                (status, nickname, chosen_virtual if action == "confirm" else None, row["phone_hash"]),
            )
        online_rows = db.execute(
            "SELECT device_id, last_seen_at FROM devices WHERE is_virtual = 1"
        ).fetchall()
        online_map = {r["device_id"]: (now - int(r["last_seen_at"] or 0)) <= ONLINE_WINDOW_SECONDS for r in online_rows}
        return {
            "status": status,
            "user_code": row["check_code"],
            "zhihu_enabled": all(os.getenv(k) for k in ("ZHIHU_OAUTH_APP_ID", "ZHIHU_OAUTH_APP_KEY", "ZHIHU_OAUTH_REDIRECT_URI")),
            "virtual_users": [
                {
                    "device_id": str(v["device_id"]),
                    "display_name": str(v["display_name"]),
                    "online": bool(online_map.get(str(v["device_id"]), False)),
                }
                for v in VIRTUAL_USERS
            ],
        }


def oauth_config():
    app_id = os.getenv("ZHIHU_OAUTH_APP_ID", "")
    key = os.getenv("ZHIHU_OAUTH_APP_KEY", "")
    redirect = os.getenv("ZHIHU_OAUTH_REDIRECT_URI", "")
    if not (app_id and key and urlsplit(redirect).scheme == "https" and urlsplit(redirect).hostname):
        raise HTTPException(503, "知乎登录尚未配置，请稍后再试")
    return app_id, key, redirect


@app.post("/auth/zhihu/start", include_in_schema=False)
def start_zhihu(body: PhoneNickname):
    app_id, _, redirect = oauth_config()
    state = secrets.token_urlsafe(32)
    phone_hash = digest(body.ticket)
    with closing(connect_database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT status FROM qr_sessions WHERE phone_hash=? AND expires>?",
            (phone_hash, int(time.time())),
        ).fetchone()
        if not row or row["status"] != "scanned":
            raise HTTPException(410, "请重新扫描掌机二维码")
        db.execute(
            "INSERT OR REPLACE INTO qr_oauth (state_hash, phone_hash, nickname) VALUES (?,?,?)",
            (digest(state), phone_hash, body.nickname),
        )
    query = urlencode({"app_id": app_id, "redirect_uri": redirect, "response_type": "code", "state": state})
    response = JSONResponse({"url": "https://openapi.zhihu.com/authorize?" + query}, headers={"Cache-Control": "no-store"})
    response.set_cookie("zhihu_pair", state, max_age=300, path="/auth/zhihu/callback", httponly=True, secure=True, samesite="lax")
    return response


@app.get("/auth/zhihu/callback", include_in_schema=False)
def zhihu_callback(request: Request, authorization_code: str = "", state: str = "", code: str = ""):
    authorization_code = authorization_code or code
    if not authorization_code:
        raise HTTPException(400, "未收到知乎授权码，请从掌机扫码发起授权")
    cookie = request.cookies.get("zhihu_pair", "")
    if cookie and not state:
        raise HTTPException(400, "知乎回调未返回 state，无法确认本次扫码身份。请返回掌机使用体验登录，并向赛事方确认回调参数。")
    if not state or not cookie or not hmac.compare_digest(state.encode(), cookie.encode()):
        raise HTTPException(400, "授权会话校验失败，请重新扫码")
    app_id, key, redirect = oauth_config()
    with closing(connect_database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT phone_hash, qr_oauth.nickname AS preferred_nickname
               FROM qr_oauth JOIN qr_sessions USING(phone_hash)
               WHERE state_hash=? AND expires>? AND status='scanned'""",
            (digest(state), int(time.time())),
        ).fetchone()
        if not row:
            raise HTTPException(410, "授权会话已结束，请重新扫码")
        db.execute("DELETE FROM qr_oauth WHERE state_hash=?", (digest(state),))
    try:
        with httpx.Client(timeout=10) as client:
            payload = client.post(
                "https://openapi.zhihu.com/access_token",
                data={
                    "app_id": app_id,
                    "app_key": key,
                    "redirect_uri": redirect,
                    "grant_type": "authorization_code",
                    "code": authorization_code,
                },
            ).raise_for_status().json()
            token = next(
                (
                    part.get("access_token")
                    for part in (payload, payload.get("data"), payload.get("Data"))
                    if isinstance(part, dict) and part.get("access_token")
                ),
                None,
            )
            if not isinstance(token, str) or not token:
                raise ValueError()
            nickname = row["preferred_nickname"]
            access_secret = os.getenv("ZHIHU_ACCESS_SECRET")
            if not nickname and access_secret:
                try:
                    profile = client.get(
                        "https://openapi.zhihu.com/user",
                        headers={
                            "Authorization": "Bearer " + access_secret,
                            "X-OAuth-Token": token,
                            "X-Request-Timestamp": str(int(time.time())),
                        },
                    ).raise_for_status().json()
                    for part in (profile.get("data"), profile.get("Data"), profile.get("user"), profile):
                        if isinstance(part, dict):
                            name = part.get("name") or part.get("Fullname") or part.get("fullname")
                            if isinstance(name, str) and name.strip():
                                nickname = name.strip()[:24]
                                break
                except (httpx.HTTPError, ValueError, AttributeError):
                    pass
    except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
        raise HTTPException(502, "知乎授权或资料读取失败，请重新扫码") from None
    with closing(connect_database()) as db, db:
        if (
            db.execute(
                """UPDATE qr_sessions SET status='confirmed', nickname=?
                   WHERE phone_hash=? AND status='scanned' AND expires>?""",
                (nickname or "知乎用户", row["phone_hash"], int(time.time())),
            ).rowcount
            != 1
        ):
            raise HTTPException(410, "配对已结束，请重新扫码")
    response = PlainTextResponse(
        "知乎授权成功，请回到掌机继续。",
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    response.delete_cookie("zhihu_pair", path="/auth/zhihu/callback")
    return response


phone_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
phone_app.post("/auth/zhihu/start")(start_zhihu)
phone_app.get("/auth/zhihu/callback")(zhihu_callback)
phone_app.get("/pair")(phone_confirmation)
phone_app.post("/auth/qr/phone/{action}")(phone_action)


async def demo_app(scope, receive, send):
    """One local preview process; phones on Wi-Fi only access the confirmation routes."""
    if scope["type"] == "http" and scope.get("client", ("",))[0] not in {"127.0.0.1", "::1"}:
        await phone_app(scope, receive, send)
    else:
        await app(scope, receive, send)


@app.post("/auth/qr/status", tags=["设备绑定"], summary="掌机查询手机确认结果")
def pairing_status(body: QrTicket):
    now = int(time.time())
    with closing(connect_database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM qr_sessions WHERE desktop_hash=? AND expires>?",
            (digest(body.ticket), now),
        ).fetchone()
        if not row or row["status"] != "confirmed":
            return {"status": row["status"] if row else "expired"}

        virtual_dev_id = row["virtual_device_id"] or ""
        if virtual_dev_id in VIRTUAL_BY_DEVICE:
            vinfo = VIRTUAL_BY_DEVICE[virtual_dev_id]
            user_id = str(vinfo["user_id"])
            token = make_device_token(str(vinfo["activation_code"]))
            db.execute(
                "UPDATE devices SET access_token_hash = ?, last_seen_at = ? WHERE device_id = ?",
                (digest(token), now, virtual_dev_id),
            )
            db.execute("UPDATE qr_sessions SET guest_id = ? WHERE desktop_hash = ?", (user_id, row["desktop_hash"]))
            avatar = db.execute("SELECT pet_avatar_id FROM avatars WHERE user_id=?", (user_id,)).fetchone()
            avatar_id = avatar[0] if avatar else str(vinfo["pet_avatar_id"])
            return {
                "status": "confirmed",
                "session": {
                    "device_id": virtual_dev_id,
                    "user_id": user_id,
                    "display_name": str(vinfo["display_name"]),
                    "access_token": token,
                    "memory_consent": False,
                    "onboarding_required": False,
                    "is_virtual": True,
                    "profile": {"pet_avatar_id": avatar_id},
                },
            }

        user_id = row["guest_id"] or uuid4().hex
        token = hmac.new(body.ticket.encode(), b"qr-demo-session", hashlib.sha256).hexdigest()
        device_id = "QR-" + user_id
        nickname = row["nickname"] or "体验看山" + row["check_code"]
        if row["guest_id"] is None:
            db.execute(
                "INSERT INTO devices(device_id,user_id,display_name,activation_code_hash,access_token_hash,is_virtual,last_seen_at) VALUES (?,?,?,?,?,0,?)",
                (device_id, user_id, nickname, digest(secrets.token_urlsafe(32)), digest(token), now),
            )
            db.execute("UPDATE qr_sessions SET guest_id=? WHERE desktop_hash=?", (user_id, row["desktop_hash"]))
        else:
            db.execute("UPDATE devices SET last_seen_at=? WHERE user_id=?", (now, user_id))
        avatar = db.execute("SELECT pet_avatar_id FROM avatars WHERE user_id=?", (user_id,)).fetchone()
        return {
            "status": "confirmed",
            "session": {
                "device_id": device_id,
                "user_id": user_id,
                "display_name": nickname,
                "access_token": token,
                "memory_consent": False,
                "onboarding_required": avatar is None,
                "is_virtual": False,
                "profile": {"pet_avatar_id": avatar[0] if avatar else None},
            },
        }


@app.get("/virtual-users", tags=["虚拟测试用户"], response_model=list[VirtualUserItem], summary="获取内置虚拟发帖用户列表")
def list_virtual_users() -> list[VirtualUserItem]:
    now = int(time.time())
    with closing(connect_database()) as connection:
        rows = connection.execute(
            """
            SELECT d.device_id, d.user_id, d.display_name, d.last_seen_at,
                   COALESCE(a.pet_avatar_id, 'liukanshan_01') AS pet_avatar_id,
                   (SELECT COUNT(*) FROM messages m WHERE m.recipient_user_id = d.user_id AND m.read_at IS NULL) AS unread_count
            FROM devices d
            LEFT JOIN avatars a ON a.user_id = d.user_id
            WHERE d.is_virtual = 1
            ORDER BY d.device_id
            """
        ).fetchall()
    return [
        VirtualUserItem(
            device_id=row["device_id"],
            user_id=row["user_id"],
            display_name=row["display_name"],
            pet_avatar_id=row["pet_avatar_id"],
            online=(now - int(row["last_seen_at"] or 0)) <= ONLINE_WINDOW_SECONDS,
            unread_count=int(row["unread_count"] or 0),
        )
        for row in rows
    ]


@app.post(
    "/virtual-users/{device_id}/login",
    tags=["虚拟测试用户"],
    response_model=BindResponse,
    summary="一键切换/登录某个虚拟用户掌机视角（用于互助与收赞联调）",
)
def login_virtual_user(device_id: str) -> BindResponse:
    vinfo = VIRTUAL_BY_DEVICE.get(device_id.strip().upper())
    if vinfo is None:
        raise HTTPException(404, "未找到该虚拟用户，请从 VIRTUAL-01 ~ VIRTUAL-04 中选择")
    now = int(time.time())
    access_token = make_device_token(str(vinfo["activation_code"]))
    with closing(connect_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        seed_virtual_users(connection)
        connection.execute(
            "UPDATE devices SET access_token_hash = ?, last_seen_at = ? WHERE device_id = ?",
            (digest(access_token), now, str(vinfo["device_id"])),
        )
        avatar = connection.execute(
            "SELECT pet_avatar_id FROM avatars WHERE user_id = ?", (str(vinfo["user_id"]),)
        ).fetchone()
    return BindResponse(
        display_name=str(vinfo["display_name"]),
        pet_avatar_id=avatar[0] if avatar else str(vinfo["pet_avatar_id"]),
        user_id=str(vinfo["user_id"]),
        device_id=str(vinfo["device_id"]),
        access_token=access_token,
        memory_consent=False,
        is_virtual=True,
    )


class PetFeedRequest(BaseModel):
    feed_type: Literal["feed", "tap"] = Field(
        description="feed 表示投喂，tap 表示轻点互动", examples=["feed"]
    )


class PetFeedResponse(BaseModel):
    success: bool
    animation: Literal["feed", "tap"]
    mood: str


class CheerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_action_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] = Field(
        description="每次新的长按生成新编号，同一次操作重试时沿用原编号", examples=["cheer-test-001"]
    )


class CheerResponse(BaseModel):
    delivered: bool
    supported: bool = True
    message_id: str
    recipient_display_name: str
    card_id: str
    cheer_count: int
    like_count: int


class EncounterCheerRequest(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    client_action_id: str = ""


class MessageItem(BaseModel):
    message_id: str
    type: str
    title: str
    content: str
    created_at: str
    is_read: bool
    sender_display_name: str | None = None
    card_id: str | None = None


class MessageListResponse(BaseModel):
    unread_count: int
    items: list[MessageItem]


class MessageReadResponse(BaseModel):
    is_read: bool
    read_at: str


@app.post("/devices/bind", tags=["设备绑定"], response_model=BindResponse, summary="绑定设备")
def bind_device(request: BindRequest) -> BindResponse:
    now = int(time.time())
    with closing(connect_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        device = connection.execute(
            "SELECT * FROM devices WHERE device_id = ?", (request.device_id,)
        ).fetchone()
        if device is None or not secrets.compare_digest(
            device["activation_code_hash"], digest(request.activation_code)
        ):
            raise HTTPException(status_code=401, detail="设备编号或激活码不正确")

        access_token = make_device_token(request.activation_code)
        connection.execute(
            "UPDATE devices SET access_token_hash = ?, last_seen_at = ? WHERE device_id = ?",
            (digest(access_token), now, request.device_id),
        )
        avatar = connection.execute(
            "SELECT pet_avatar_id FROM avatars WHERE user_id = ?", (device["user_id"],)
        ).fetchone()
    return BindResponse(
        display_name=device["display_name"],
        pet_avatar_id=avatar[0] if avatar else None,
        user_id=device["user_id"],
        device_id=device["device_id"],
        access_token=access_token,
        memory_consent=bool(device["memory_consent"]),
        is_virtual=bool(device["is_virtual"]),
    )


def current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
) -> str:
    if credentials is not None:
        now = int(time.time())
        with closing(connect_database()) as connection:
            device = connection.execute(
                "SELECT user_id, last_seen_at FROM devices WHERE access_token_hash = ?",
                (digest(credentials.credentials),),
            ).fetchone()
            if device is not None:
                if now - int(device["last_seen_at"] or 0) >= 10:
                    with connection:
                        connection.execute(
                            "UPDATE devices SET last_seen_at = ? WHERE user_id = ?",
                            (now, device["user_id"]),
                        )
                return device["user_id"]
    raise HTTPException(
        status_code=401,
        detail="请先绑定设备并携带有效的 access_token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def count_unread_messages(connection: sqlite3.Connection, user_id: str) -> int:
    return connection.execute(
        "SELECT COUNT(*) FROM messages WHERE recipient_user_id = ? AND read_at IS NULL",
        (user_id,),
    ).fetchone()[0]


class AvatarChoice(BaseModel):
    pet_avatar_id: str = Field(pattern=r"^liukanshan_0[1-6]$")


@app.patch("/me/avatar", tags=["设备绑定"], summary="保存匿名形象")
def save_avatar(choice: AvatarChoice, user_id: str = Depends(current_user)):
    with closing(connect_database()) as connection, connection:
        row = connection.execute("""
            INSERT INTO avatars VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            ON CONFLICT(user_id) DO UPDATE SET pet_avatar_id=excluded.pet_avatar_id, updated_at=excluded.updated_at
            RETURNING pet_avatar_id, updated_at
        """, (user_id, choice.pet_avatar_id)).fetchone()
    return dict(row)


def _record_user_question(user_id: str, text: str) -> None:
    cleaned = text.strip()
    if len(cleaned) < 2:
        return
    now = int(time.time())
    with closing(connect_database()) as connection, connection:
        connection.execute(
            "INSERT INTO user_questions (user_id, question, created_at) VALUES (?, ?, ?)",
            (user_id, cleaned[:500], now),
        )
        connection.execute(
            """
            DELETE FROM user_questions
            WHERE user_id = ? AND id NOT IN (
                SELECT id FROM user_questions WHERE user_id = ? ORDER BY id DESC LIMIT 15
            )
            """,
            (user_id, user_id),
        )


@app.post("/chat/messages", tags=["看山对话"], response_model=toy.ChatMessageResponse, summary="发送文字消息")
def chat(message: toy.ChatMessageRequest, request: Request, user_id: str = Depends(current_user)) -> toy.ChatMessageResponse:
    _record_user_question(user_id, message.text)
    return toy.send_chat_message(message, request, user_id)


@app.post("/chat/voice-messages", tags=["看山对话"], response_model=toy.VoiceChatResponse, summary="按住说话：上传录音转文字并获取刘看山回复")
def voice_chat(
    request: Request,
    audio_file: toy.SpeechRecording,
    client_message_id: Annotated[toy.ChatIdentifier, Form(description="本次录音的唯一编号，重试时沿用原编号")],
    session_id: toy.SpeechSession = None,
    user_id: str = Depends(current_user),
) -> toy.VoiceChatResponse:
    result = toy.send_voice_message(request, audio_file, client_message_id, user_id, session_id)
    if result.transcription and result.transcription.text:
        _record_user_question(user_id, result.transcription.text)
    return result


@app.post("/speech/transcribe", tags=["看山对话"], response_model=toy.SpeechTranscriptionResponse, summary="仅将录音转为文字（不触发 AI 回复）")
def speech_transcribe(
    audio_file: toy.SpeechRecording,
    _user_id: str = Depends(current_user),
    session_id: toy.SpeechSession = None,
) -> toy.SpeechTranscriptionResponse:
    return toy.transcribe_recording(audio_file, allow_simulated=True)


def get_pet_mood(connection: sqlite3.Connection, user_id: str) -> str:
    row = connection.execute(
        "SELECT mood FROM pet_moods WHERE user_id = ?", (user_id,)
    ).fetchone()
    return row["mood"] if row is not None else "neutral"


@app.get("/home", tags=["首页与宠物互动"], response_model=HomeResponse, summary="获取首页状态")
def get_home(user_id: str = Depends(current_user)) -> HomeResponse:
    with closing(connect_database()) as connection:
        mood = get_pet_mood(connection, user_id)
        unread_count = count_unread_messages(connection, user_id)
    return HomeResponse(pet_mood=mood, pet_state="idle", unread_count=unread_count)


@app.post("/pet/feed", tags=["首页与宠物互动"], response_model=PetFeedResponse, summary="点击或投喂宠物")
def feed_pet(request: PetFeedRequest, user_id: str = Depends(current_user)) -> PetFeedResponse:
    with closing(connect_database()) as connection, connection:
        if request.feed_type == "feed":
            mood = "happy"
            connection.execute(
                """
                INSERT INTO pet_moods (user_id, mood) VALUES (?, ?)
                ON CONFLICT(user_id) DO UPDATE SET mood = excluded.mood
                """,
                (user_id, mood),
            )
        else:
            mood = get_pet_mood(connection, user_id)
    return PetFeedResponse(success=True, animation=request.feed_type, mood=mood)


@app.post(
    "/cards/{card_id}/cheer",
    tags=["助力与来信"],
    response_model=CheerResponse,
    summary="收到知乎帖子卡片后长按点赞助力",
    responses={404: {"description": "卡片没有已关联的收件人"}, 409: {"description": "操作编号已用于其他卡片或给自己加油"}},
)
def cheer_for_card(card_id: str, action: CheerRequest, user_id: str = Depends(current_user)) -> CheerResponse:
    with closing(connect_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        card = connection.execute(
            """
            SELECT c.author_user_id, c.title, c.base_likes, c.source_type,
                   d.display_name AS author_display_name
            FROM card_authors c JOIN devices d ON d.user_id = c.author_user_id
            WHERE c.card_id = ?
            """,
            (card_id,),
        ).fetchone()
        previous = connection.execute(
            "SELECT card_id, message_id FROM card_cheers WHERE sender_user_id = ? AND client_action_id = ?",
            (user_id, action.client_action_id),
        ).fetchone()
        if previous is not None:
            if previous["card_id"] != card_id:
                raise HTTPException(409, "这个操作编号已经用于另一张卡片")
            cheer_count = connection.execute(
                "SELECT COUNT(*) FROM card_cheers WHERE card_id = ?", (card_id,)
            ).fetchone()[0]
            base_likes = int(card["base_likes"] or 0) if card else 0
            return CheerResponse(
                delivered=True,
                message_id=previous["message_id"],
                recipient_display_name=card["author_display_name"] if card else "",
                card_id=card_id,
                cheer_count=cheer_count,
                like_count=base_likes + cheer_count,
            )

        if card is None:
            raise HTTPException(404, "这张帖子卡片还没有关联可收赞的掌机用户")
        if card["author_user_id"] == user_id:
            raise HTTPException(409, "这是你自己的帖子卡片")
        sender = connection.execute("SELECT display_name FROM devices WHERE user_id = ?", (user_id,)).fetchone()
        sender_name = sender["display_name"] if sender else "一位小看山"
        message_id = uuid4().hex

        connection.execute(
            "INSERT INTO messages (message_id, recipient_user_id, type, title, content) VALUES (?, ?, 'support', ?, ?)",
            (message_id, card["author_user_id"], "收到点赞助力", "正在同步点赞数…"),
        )
        connection.execute(
            "INSERT INTO card_cheers (sender_user_id, client_action_id, card_id, message_id) VALUES (?, ?, ?, ?)",
            (user_id, action.client_action_id, card_id, message_id),
        )
        cheer_count = connection.execute(
            "SELECT COUNT(*) FROM card_cheers WHERE card_id = ?", (card_id,)
        ).fetchone()[0]
        total_likes = int(card["base_likes"] or 0) + cheer_count
        short_title = clean_zhihu_text(card["title"] or "知乎分享", 36)
        source_label = "知乎热榜摇一摇" if card["source_type"] == "hot_list" else "问题匹配摇一摇"
        msg_title = f"{sender_name}赞了你的帖子"
        msg_content = (
            f"{sender_name}通过「{source_label}」匹配到了你发布的帖子《{short_title}》，"
            f"为你点亮了一次赞同助力！\n\n当前帖子累计赞同助力：{total_likes}（掌机助力 +{cheer_count}）。"
        )
        connection.execute(
            "UPDATE messages SET title = ?, content = ? WHERE message_id = ?",
            (msg_title, msg_content, message_id),
        )
    return CheerResponse(
        delivered=True,
        supported=True,
        message_id=message_id,
        recipient_display_name=card["author_display_name"],
        card_id=card_id,
        cheer_count=cheer_count,
        like_count=total_likes,
    )


@app.post(
    "/encounters/cheer",
    tags=["助力与来信"],
    response_model=CheerResponse,
    summary="兼容原版硬件固件：对摇到的知乎帖子长按点赞助力并通知对方掌机",
)
def cheer_encounter_by_url(body: EncounterCheerRequest, user_id: str = Depends(current_user)) -> CheerResponse:
    target_url = body.url.strip()
    action_id = body.client_action_id.strip() or f"enc-{uuid4().hex[:20]}"
    with closing(connect_database()) as connection:
        previous = connection.execute(
            """
            SELECT c.card_id, c.zhihu_url
            FROM card_cheers ch JOIN card_authors c ON c.card_id = ch.card_id
            WHERE ch.sender_user_id = ? AND ch.client_action_id = ?
            """,
            (user_id, action_id),
        ).fetchone()
        if previous is not None and previous["zhihu_url"] != target_url:
            raise HTTPException(409, "这个操作编号已经用于另一张卡片")
        row = connection.execute(
            """
            SELECT c.card_id FROM card_authors c
            LEFT JOIN shake_history h ON h.card_id = c.card_id AND h.user_id = ?
            WHERE c.zhihu_url = ? AND c.author_user_id != ?
              AND (h.card_id IS NOT NULL OR c.source_type = 'preset')
            ORDER BY h.seen_at DESC, h.rowid DESC, c.updated_at DESC
            LIMIT 1
            """,
            (user_id, target_url, user_id),
        ).fetchone() if previous is None else previous
    if row is None:
        raise HTTPException(404, "未找到可助力的知乎帖子卡片")
    return cheer_for_card(row["card_id"], CheerRequest(client_action_id=action_id), user_id)


@app.get("/messages", tags=["助力与来信"], response_model=MessageListResponse, summary="获取来信与收到助力列表")
def list_messages(
    unread_only: bool = False,
    limit: int = Query(default=20, ge=1, le=100),
    user_id: str = Depends(current_user),
) -> MessageListResponse:
    with closing(connect_database()) as connection, connection:
        connection.execute("BEGIN")
        rows = connection.execute(
            """
            SELECT m.message_id, m.type, m.title, m.content, m.created_at,
                   m.read_at IS NOT NULL AS is_read,
                   d.display_name AS sender_display_name,
                   c.card_id AS card_id
            FROM messages m LEFT JOIN card_cheers c ON c.message_id = m.message_id
            LEFT JOIN devices d ON d.user_id = c.sender_user_id
            WHERE m.recipient_user_id = ? AND (? = 0 OR m.read_at IS NULL)
            ORDER BY m.created_at DESC, m.rowid DESC
            LIMIT ?
            """,
            (user_id, unread_only, limit),
        ).fetchall()
        unread_count = count_unread_messages(connection, user_id)
    return MessageListResponse(
        unread_count=unread_count,
        items=[MessageItem(**dict(row)) for row in rows],
    )


@app.patch(
    "/messages/{message_id}/read",
    tags=["助力与来信"],
    response_model=MessageReadResponse,
    summary="标记来信已读",
    responses={404: {"description": "未找到当前用户的来信"}},
)
def mark_message_read(
    message_id: str, user_id: str = Depends(current_user)
) -> MessageReadResponse:
    with closing(connect_database()) as connection, connection:
        row = connection.execute(
            """
            UPDATE messages
            SET read_at = COALESCE(read_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
            WHERE message_id = ? AND recipient_user_id = ?
            RETURNING read_at
            """,
            (message_id, user_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="来信不存在")
    return MessageReadResponse(is_read=True, read_at=row["read_at"])


class CheerCard(BaseModel):
    card_id: str
    display_name: str
    pet_avatar_id: str = "liukanshan_01"
    title: str = ""
    content: str = ""
    summary: str = ""
    url: str = ""
    source: str = "zhihu_hot"
    zhihu_url: str = ""
    zhihu_author: str = ""
    author_name: str | None = None
    base_likes: int = 0
    cheer_count: int = 0
    like_count: int = 0
    match_mode: str = "post"
    keywords: list[str] = Field(default_factory=list)
    viewer_cheered: bool = False


class DeviceSpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=600)


@app.get("/device/firmware-status", tags=["设备设置"], summary="原版硬件固件连通性与协议自检")
def firmware_status():
    return {
        "ready": True,
        "protocol": "liukanshan-20261202",
        "speaker_pcm_hz": 16000,
        "unix_time": int(time.time()),
    }


@app.post("/device/speech/pcm", tags=["看山对话"], summary="原版硬件固件扬声器 16kHz PCM 语音播报")
def device_speech_pcm(body: DeviceSpeechRequest, _user_id: str = Depends(current_user)):
    from fastapi.responses import Response as RawResponse
    try:
        from windows_tts import synthesize_wav
        import av, io as _io
        wav_bytes = synthesize_wav(body.text[:300], None)
        pcm_parts = []
        with av.open(_io.BytesIO(wav_bytes), mode="r") as container:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in container.decode(audio=0):
                for chunk in resampler.resample(frame):
                    pcm_parts.append(chunk.to_ndarray().astype("<i2", copy=False).tobytes())
            for chunk in resampler.resample(None):
                pcm_parts.append(chunk.to_ndarray().astype("<i2", copy=False).tobytes())
        return RawResponse(content=b"".join(pcm_parts), media_type="application/octet-stream")
    except Exception as exc:
        raise HTTPException(503, "当前服务器环境暂未启用语音播报引擎") from exc


def local_device(request: Request, user_id: str = Depends(current_user)):
    origin = request.headers.get("origin")
    if (
        os.name != "nt"
        or not request.client
        or request.client.host not in {"127.0.0.1", "::1"}
        or request.url.hostname not in {"localhost", "127.0.0.1", "::1"}
        or (origin and origin != str(request.base_url).rstrip("/"))
    ):
        raise HTTPException(403, "请在掌机电脑本机打开设备设置")


@app.get("/device/wifi", dependencies=[Depends(local_device)], tags=["设备设置"])
def scan_wifi():
    return windows_device.wifi_state()


class NetworkChoice(BaseModel):
    ssid: str = Field(min_length=1, max_length=32)


@app.post("/device/wifi/connect", dependencies=[Depends(local_device)], tags=["设备设置"])
def connect_wifi(choice: NetworkChoice):
    return windows_device.connect_wifi(choice.ssid)


class VolumeChoice(BaseModel):
    volume: int = Field(ge=0, le=100)


@app.get("/device/volume", dependencies=[Depends(local_device)], tags=["设备设置"])
def read_volume():
    return windows_device.speaker()


@app.put("/device/volume", dependencies=[Depends(local_device)], tags=["设备设置"])
def set_volume(choice: VolumeChoice):
    return windows_device.speaker(choice.volume)


@app.get("/me/display-name", tags=["设备绑定"])
def display_name(user_id: str = Depends(current_user)):
    with closing(connect_database()) as db:
        row = db.execute(
            "SELECT device_id, display_name, is_virtual FROM devices WHERE user_id=?", (user_id,)
        ).fetchone()
        return {
            "display_name": row["display_name"],
            "device_id": row["device_id"],
            "is_virtual": bool(row["is_virtual"]),
        }


class ReceivedCheer(BaseModel):
    message_id: str
    card_id: str
    sender_display_name: str
    created_at: str


def _ensure_valid_zhihu_url(raw_url: str, card_id: str) -> str:
    candidate = (raw_url or "").strip()
    parts = urlsplit(candidate)
    if (
        parts.scheme == "https"
        and parts.hostname in {"www.zhihu.com", "zhuanlan.zhihu.com", "zhihu.com"}
        and parts.path
        and parts.path != "/"
    ):
        if parts.hostname == "zhihu.com":
            return f"https://www.zhihu.com{parts.path}" + (f"?{parts.query}" if parts.query else "")
        return candidate
    numeric = int(hashlib.sha256(card_id.encode("utf-8")).hexdigest()[:8], 16) % 900000000 + 100000000
    return f"https://www.zhihu.com/question/{numeric}"


def _row_to_cheer_card(row: sqlite3.Row) -> CheerCard:
    base_likes = int(row["base_likes"] or 0)
    cheer_count = int(row["cheer_count"] or 0)
    like_count = base_likes + cheer_count
    kw_str = (row["keywords"] or "").strip()
    source_type = row["source_type"] or "post"
    fw_source = "zhihu_search" if source_type == "dialogue" else "zhihu_hot"
    valid_url = _ensure_valid_zhihu_url(row["zhihu_url"] or "", row["card_id"])
    display_name = row["display_name"]
    zh_author = row["zhihu_author"] or ""
    content_text = row["content"] or ""
    author_tag = f"发帖人：{display_name}"
    if zh_author and zh_author != display_name:
        author_tag += f"（知乎 @{zh_author}）"
    fw_summary = f"{author_tag} · 赞同助力 {like_count}\n{content_text}"
    return CheerCard(
        card_id=row["card_id"],
        display_name=display_name,
        pet_avatar_id=row["pet_avatar_id"] or "liukanshan_01",
        title=row["title"] or "",
        content=content_text,
        summary=fw_summary,
        url=valid_url,
        source=fw_source,
        zhihu_url=valid_url,
        zhihu_author=zh_author,
        base_likes=base_likes,
        cheer_count=cheer_count,
        like_count=like_count,
        match_mode=source_type,
        keywords=kw_str.split() if kw_str else [],
        viewer_cheered=bool(row["viewer_cheered"]),
    )


@app.get("/cards", tags=["助力与来信"], response_model=list[CheerCard], summary="获取可助力的掌机帖子卡片")
def list_cards(preset_only: bool = False, user_id: str = Depends(current_user)) -> list[CheerCard]:
    with closing(connect_database()) as connection:
        rows = connection.execute(
            """
            SELECT c.card_id, d.display_name, COALESCE(a.pet_avatar_id, 'liukanshan_01') AS pet_avatar_id,
                   c.title, c.content, c.zhihu_url, c.zhihu_author, c.base_likes, c.source_type, c.keywords,
                   (SELECT COUNT(*) FROM card_cheers ch WHERE ch.card_id = c.card_id) AS cheer_count,
                   EXISTS(SELECT 1 FROM card_cheers ch2 WHERE ch2.card_id = c.card_id AND ch2.sender_user_id = ?) AS viewer_cheered
            FROM card_authors c
            JOIN devices d ON d.user_id = c.author_user_id
            LEFT JOIN avatars a ON a.user_id = d.user_id
            WHERE d.user_id != ? AND d.is_virtual = 1
              AND (? = 0 OR c.source_type = 'preset')
            ORDER BY c.updated_at DESC, d.device_id, c.card_id
            LIMIT 30
            """,
            (user_id, user_id, preset_only),
        ).fetchall()
    return [_row_to_cheer_card(row) for row in rows]


@app.get("/cards/{card_id}", tags=["助力与来信"], response_model=CheerCard, summary="获取单张分享卡片详情（含当前点赞助力数）")
def get_card(card_id: str, user_id: str = Depends(current_user)) -> CheerCard:
    with closing(connect_database()) as connection:
        row = connection.execute(
            """
            SELECT c.card_id, d.display_name, COALESCE(a.pet_avatar_id, 'liukanshan_01') AS pet_avatar_id,
                   c.title, c.content, c.zhihu_url, c.zhihu_author, c.base_likes, c.source_type, c.keywords,
                   (SELECT COUNT(*) FROM card_cheers ch WHERE ch.card_id = c.card_id) AS cheer_count,
                   EXISTS(SELECT 1 FROM card_cheers ch2 WHERE ch2.card_id = c.card_id AND ch2.sender_user_id = ?) AS viewer_cheered
            FROM card_authors c
            JOIN devices d ON d.user_id = c.author_user_id
            LEFT JOIN avatars a ON a.user_id = d.user_id
            WHERE c.card_id = ?
            """,
            (user_id, card_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "未找到这张分享卡片")
    return _row_to_cheer_card(row)


def _choose_virtual_author(connection: sqlite3.Connection, viewer_user_id: str, post_text: str) -> dict[str, object]:
    """
    选择将知乎帖子归属给哪位虚拟掌机发帖人：
    1. 排除当前摇一摇的用户自己（避免摇到自己无法点赞助力）；
    2. 若另一台掌机/网页当前正登录着某个虚拟用户（最近3分钟在线），优先匹配给在线的对方掌机，确保演示时对方掌机立刻收到助力；
    3. 若无其他在线虚拟用户，则按话题亲和度 + 轮换策略分配给 4 位虚拟用户。
    """
    candidates = [item for item in VIRTUAL_USERS if str(item["user_id"]) != viewer_user_id]
    if not candidates:
        candidates = list(VIRTUAL_USERS)

    now = int(time.time())
    seen_rows = connection.execute(
        "SELECT user_id, last_seen_at FROM devices WHERE is_virtual = 1 AND user_id != ?",
        (viewer_user_id,),
    ).fetchall()
    online_ids = {
        r["user_id"]
        for r in seen_rows
        if (now - int(r["last_seen_at"] or 0)) <= ONLINE_WINDOW_SECONDS
    }
    history_count = connection.execute(
        "SELECT COUNT(*) FROM shake_history WHERE user_id = ?", (viewer_user_id,)
    ).fetchone()[0]

    online_candidates = [c for c in candidates if str(c["user_id"]) in online_ids]
    if online_candidates:
        return online_candidates[history_count % len(online_candidates)]

    lowered = post_text.lower()
    scored: list[tuple[int, int, dict[str, object]]] = []
    for idx, candidate in enumerate(candidates):
        hits = sum(1 for kw in candidate["topics"] if str(kw).lower() in lowered)
        rotation_bonus = 1 if (history_count % len(candidates)) == idx else 0
        scored.append((hits * 10 + rotation_bonus, -idx, candidate))
    scored.sort(reverse=True)
    return scored[0][2]


def _save_and_build_card(
    connection: sqlite3.Connection,
    *,
    viewer_user_id: str,
    author: dict[str, object],
    zhihu_key: str,
    title: str,
    content: str,
    zhihu_url: str,
    zhihu_author: str,
    base_likes: int,
    source_type: Literal["hot_list", "dialogue"],
    keywords: list[str],
) -> CheerCard:
    author_uid = str(author["user_id"])
    short_uid = author_uid[-2:]
    card_id = f"zh_{short_uid}_{digest(zhihu_key)[:14]}"
    now = int(time.time())
    clean_title = clean_zhihu_text(title, 90) or "知乎精选分享"
    clean_content = clean_zhihu_text(content, 220) or "来看看这篇知乎上的高赞讨论，长按下方按钮为发帖伙伴点赞助力吧。"
    clean_author = clean_zhihu_text(zhihu_author, 24)
    if clean_author in {"知乎用户", ""}:
        clean_author = str(author["display_name"])

    connection.execute(
        """
        INSERT INTO card_authors (
            card_id, author_user_id, title, content, zhihu_url, zhihu_author,
            base_likes, source_type, keywords, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(card_id) DO UPDATE SET
            title = excluded.title,
            content = excluded.content,
            zhihu_url = excluded.zhihu_url,
            zhihu_author = excluded.zhihu_author,
            base_likes = MAX(card_authors.base_likes, excluded.base_likes),
            source_type = excluded.source_type,
            keywords = excluded.keywords,
            updated_at = excluded.updated_at
        """,
        (
            card_id,
            author_uid,
            clean_title,
            clean_content,
            zhihu_url or "https://www.zhihu.com",
            clean_author,
            max(0, int(base_likes)),
            source_type,
            " ".join(keywords[:4]),
            now,
        ),
    )
    connection.execute(
        """
        INSERT INTO shake_history (user_id, card_id, seen_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id, card_id) DO UPDATE SET seen_at = excluded.seen_at
        """,
        (viewer_user_id, card_id, now),
    )
    row = connection.execute(
        """
        SELECT c.card_id, d.display_name, COALESCE(a.pet_avatar_id, 'liukanshan_01') AS pet_avatar_id,
               c.title, c.content, c.zhihu_url, c.zhihu_author, c.base_likes, c.source_type, c.keywords,
               (SELECT COUNT(*) FROM card_cheers ch WHERE ch.card_id = c.card_id) AS cheer_count,
               EXISTS(SELECT 1 FROM card_cheers ch2 WHERE ch2.card_id = c.card_id AND ch2.sender_user_id = ?) AS viewer_cheered
        FROM card_authors c
        JOIN devices d ON d.user_id = c.author_user_id
        LEFT JOIN avatars a ON a.user_id = d.user_id
        WHERE c.card_id = ?
        """,
        (viewer_user_id, card_id),
    ).fetchone()
    return _row_to_cheer_card(row)


def build_zhihu_card(connection, user_id, result, source_type, keywords):
    """Keep the existing cheer and letter flow for cards backed by real Zhihu posts."""
    content = result["zhihu_content"]
    author = _choose_virtual_author(connection, user_id, result["title"] + " " + result["summary"])
    card = _save_and_build_card(
        connection,
        viewer_user_id=user_id,
        author=author,
        zhihu_key=content["url"],
        title=result["title"],
        content=result["summary"],
        zhihu_url=content["url"],
        zhihu_author=content.get("author_name") or "",
        base_likes=content.get("vote_up_count") or 0,
        source_type=source_type,
        keywords=keywords,
    )
    # The displayed author comes from Zhihu. The demo recipient lives in card_authors.
    return card.model_copy(update={"summary": result["summary"], "author_name": content.get("author_name")})


app.include_router(release.create_router(connect_database, current_user, build_zhihu_card))


@app.get("/cheers", tags=["助力与来信"], summary="查看最近收到的助力")
def received_cheers(limit: int = Query(20, ge=1, le=100), user_id: str = Depends(current_user)) -> list[ReceivedCheer]:
    with closing(connect_database()) as connection:
        rows = connection.execute("""
            SELECT m.message_id, c.card_id, d.display_name AS sender_display_name, m.created_at
            FROM card_cheers c JOIN messages m ON m.message_id = c.message_id
            JOIN devices d ON d.user_id = c.sender_user_id
            WHERE m.recipient_user_id = ? ORDER BY m.created_at DESC, m.rowid DESC LIMIT ?
        """, (user_id, limit)).fetchall()
    return [ReceivedCheer(**dict(row)) for row in rows]


def provision_device(device_id: str, display_name: str, card_title: str = "", card_content: str = "") -> str:
    activation_code = secrets.token_urlsafe(24)
    user_id = uuid4().hex
    with closing(connect_database()) as connection, connection:
        connection.execute(
            """
            INSERT INTO devices (device_id, user_id, activation_code_hash, display_name, is_virtual)
            VALUES (?, ?, ?, ?, 0)
            """,
            (device_id, user_id, digest(activation_code), display_name),
        )
        if card_title or card_content:
            connection.execute(
                "INSERT INTO card_authors (card_id, author_user_id, title, content) VALUES (?, ?, ?, ?)",
                (uuid4().hex, user_id, card_title or f"{display_name}的分享", card_content or ""),
            )
    return activation_code


def reset_activation_code(device_id: str) -> str:
    code = secrets.token_urlsafe(24)
    with closing(connect_database()) as connection, connection:
        updated = connection.execute(
            "UPDATE devices SET activation_code_hash = ?, access_token_hash = NULL WHERE device_id = ?",
            (digest(code), device_id),
        )
        if updated.rowcount != 1:
            raise LookupError("找不到该设备，请先用设备编号和昵称登记")
    return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="为前端联调登记一台设备及其助力卡片")
    parser.add_argument("device_id")
    parser.add_argument("display_name", nargs="?", help="在助力列表中显示的测试昵称")
    parser.add_argument("--title", default="", help="可选：该设备默认分享卡片的标题")
    parser.add_argument("--content", default="", help="可选：该设备默认分享卡片的正文")
    parser.add_argument("--reset-code", action="store_true", help="给已有设备换发激活码，原登录凭证随即失效")
    args = parser.parse_args()
    device_id = args.device_id.strip()
    display_name = (args.display_name or "").strip()
    if not 1 <= len(device_id) <= 64:
        parser.error("设备编号为 1–64 个字符")
    if args.reset_code and args.display_name is not None:
        parser.error("换发激活码时只需设备编号和 --reset-code")
    if not args.reset_code and not 1 <= len(display_name) <= 40:
        parser.error("请提供 1–40 个字符的昵称")
    initialize_database()
    try:
        activation_code = (
            reset_activation_code(device_id)
            if args.reset_code
            else provision_device(device_id, display_name, args.title.strip(), args.content.strip())
        )
    except LookupError as exc:
        parser.error(str(exc))
    except sqlite3.IntegrityError:
        parser.error(f"设备已登记。若原激活码遗失，可运行 python -m handheld.app {device_id} --reset-code 换发")
    print(f"设备编号 {device_id}\n激活码 {activation_code}")
