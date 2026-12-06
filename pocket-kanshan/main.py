import argparse
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import wave
from contextlib import asynccontextmanager, closing
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic, time
from typing import Annotated, Literal, NamedTuple, Optional
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from opencc import OpenCC
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from zhihu_creator import router as creator_router
from zhihu_knowledge import router as knowledge_router
from zhihu_tools import router as tools_router
from zhihu_search import (
    GlobalSearchResponse, HotListResponse, QuestionRecommendations, SearchResponse,
    get_hot_list, recommend_questions, search_web, search_zhihu,
)


DATABASE_PATH = Path(
    os.environ.get("TOY_DATABASE_PATH") or Path(__file__).with_name("toy.sqlite3")
)
SPEECH_MODEL_DIR = Path(__file__).with_name(".asr-model")
SPEECH_MODEL_PATH = next((SPEECH_MODEL_DIR / name for name in ("small.pt", "base.pt")
                          if (SPEECH_MODEL_DIR / name).is_file()), SPEECH_MODEL_DIR / "tiny.pt")
SPEECH_MODEL_LOCK = Lock()
SYNTHESIS_SLOTS = BoundedSemaphore(2)
AUDIO_LINK_LIFETIME_SECONDS = 600
simplified_chinese = OpenCC("t2s.json")
bearer = HTTPBearer(auto_error=False)


def connect_database() -> sqlite3.Connection:
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database() -> None:
    with closing(connect_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS devices (
                device_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL UNIQUE,
                activation_code_hash TEXT NOT NULL,
                access_token_hash TEXT UNIQUE,
                memory_consent INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        if "consent_updated_at" not in {row["name"] for row in connection.execute("PRAGMA table_info(devices)")}:
            connection.execute("ALTER TABLE devices ADD COLUMN consent_updated_at TEXT")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS user_profiles (
                user_id TEXT PRIMARY KEY NOT NULL REFERENCES devices (user_id),
                basic_info TEXT NOT NULL DEFAULT '{}',
                interests TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            )
            """
        )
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
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS speech_audio (
                link_hash TEXT PRIMARY KEY,
                expires_at INTEGER NOT NULL,
                wav BLOB NOT NULL
            )
            """
        )
        connection.execute("""
            CREATE TABLE IF NOT EXISTS card_authors (
                card_id TEXT PRIMARY KEY NOT NULL,
                author_user_id TEXT NOT NULL REFERENCES devices(user_id)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS card_cheers (
                sender_user_id TEXT NOT NULL REFERENCES devices(user_id),
                client_action_id TEXT NOT NULL,
                card_id TEXT NOT NULL REFERENCES card_authors(card_id),
                message_id TEXT NOT NULL UNIQUE REFERENCES messages(message_id),
                PRIMARY KEY (sender_user_id, client_action_id)
            )
        """)
        connection.execute("DELETE FROM speech_audio WHERE expires_at <= ?", (int(time()),))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    app.state.chat_replies = {}
    app.state.chat_in_flight = {}
    app.state.chat_lock = Lock()
    yield


app = FastAPI(
    title="刘看山玩具后端",
    lifespan=lifespan,
    openapi_tags=[
        {"name": "设备绑定"},
        {"name": "首页与宠物互动"},
        {"name": "用户画像"},
        {"name": "语音处理"},
        {"name": "助力与来信"},
        {"name": "长期记忆授权"},
        {"name": "知乎直答"},
        {"name": "知乎搜索"},
        {"name": "全网搜索"},
        {"name": "知乎热榜"},
        {"name": "知乎问题发现"},
        {"name": "知乎创作能力"},
        {"name": "知乎知识库"},
        {"name": "小工具"},
    ],
    swagger_ui_parameters={"persistAuthorization": True, "docExpansion": "none"},
)


PREVIEW_HTML = Path(__file__).with_name("liukanshan-handheld-interaction.html")


@app.get("/preview", include_in_schema=False)
def handheld_preview() -> FileResponse:
    if not PREVIEW_HTML.is_file():
        raise HTTPException(404, "请先将 liukanshan-handheld-interaction.html 放在 main.py 同一目录")
    return FileResponse(PREVIEW_HTML, media_type="text/html", headers={"Cache-Control": "no-store"})


class BindRequest(BaseModel):
    device_id: str = Field(min_length=1, max_length=64)
    activation_code: str = Field(min_length=1, max_length=128)


class BindResponse(BaseModel):
    user_id: str
    device_id: str
    access_token: str
    memory_consent: bool


ProfileText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    basic_info: Optional[dict[ProfileText, ProfileText]] = Field(default=None, max_length=32, description="提供时替换整组基本资料", examples=[{"身份": "学生"}])
    interests: Optional[list[ProfileText]] = Field(default=None, max_length=32, description="提供时替换兴趣列表", examples=[["跑步", "求职"]])


class ProfileResponse(BaseModel):
    basic_info: dict[str, str]
    interests: list[str]
    updated_at: Optional[str]


class MemoryConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: StrictBool


class MemoryConsentResponse(BaseModel):
    consent: bool
    updated_at: str


class HomeResponse(BaseModel):
    pet_mood: str
    pet_state: str
    unread_count: int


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
    message_id: str


class MessageItem(BaseModel):
    message_id: str
    type: str
    title: str
    content: str
    created_at: str
    is_read: bool


class MessageListResponse(BaseModel):
    unread_count: int
    items: list[MessageItem]


class MessageReadResponse(BaseModel):
    is_read: bool
    read_at: str


ChatIdentifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
MAX_CHAT_TEXT_LENGTH = 1000
MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_AUDIO_DURATION_MS = 60_000
SpeechRecording = Annotated[UploadFile, File(description="录音文件（支持 WAV / WebM / OGG / MP4 / M4A），最长 60 秒，最大 10 MiB")]
SpeechSession = Annotated[Optional[ChatIdentifier], Form(description="续聊时可传当前会话编号")]


class SpeechTranscriptionResponse(BaseModel):
    text: str
    duration_ms: int
    simulated: bool
    language: Optional[str] = None
    provider: str = "local"


class SpeechSynthesisRequest(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)] = Field(
        description="要朗读的文字，可直接使用 chat.reply", examples=["你好，我是看山。今天想聊点什么？"]
    )
    voice_id: Literal["default", "kangkang", "huihui", "yaoyao"] = Field(
        default="default", description="本机普通话音色"
    )


class SpeechSynthesisResponse(BaseModel):
    audio_url: str = Field(description="10 分钟内可以直接播放的 WAV 链接")
    duration_ms: int = Field(description="音频时长，单位为毫秒")


class ChatMessageRequest(BaseModel):
    client_message_id: ChatIdentifier
    session_id: Optional[ChatIdentifier] = None
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_CHAT_TEXT_LENGTH)]


class ChatMessageResponse(BaseModel):
    message_id: str
    session_id: str
    reply: str
    emotion: str
    session_summary: str
    suggest_shake: bool
    zhihu_suggestion: Optional[str]
    simulated: bool


class VoiceChatResponse(BaseModel):
    transcription: SpeechTranscriptionResponse
    chat: ChatMessageResponse


class RecentChatReply(NamedTuple):
    expires_at: float
    text: str
    response: ChatMessageResponse


@app.post("/devices/bind", tags=["设备绑定"], response_model=BindResponse, summary="绑定设备")
def bind_device(request: BindRequest) -> BindResponse:
    with closing(connect_database()) as connection, connection:
        device = connection.execute(
            "SELECT * FROM devices WHERE device_id = ?", (request.device_id,)
        ).fetchone()
        if device is None or not secrets.compare_digest(
            device["activation_code_hash"], digest(request.activation_code)
        ):
            raise HTTPException(status_code=401, detail="设备编号或激活码不正确")

        # 同一组激活凭证重试时返回相同 token，数据库只保存摘要。
        access_token = hmac.new(
            request.activation_code.encode("utf-8"),
            b"liukanshan-device-access",
            hashlib.sha256,
        ).hexdigest()
        connection.execute(
            "UPDATE devices SET access_token_hash = ? WHERE device_id = ?",
            (digest(access_token), request.device_id),
        )

    return BindResponse(
        user_id=device["user_id"],
        device_id=device["device_id"],
        access_token=access_token,
        memory_consent=bool(device["memory_consent"]),
    )


def current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
) -> str:
    if credentials is not None:
        with closing(connect_database()) as connection:
            device = connection.execute(
                "SELECT user_id FROM devices WHERE access_token_hash = ?",
                (digest(credentials.credentials),),
            ).fetchone()
        if device is not None:
            return device["user_id"]
    raise HTTPException(
        status_code=401,
        detail="请先绑定设备并携带有效的 access_token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_creator_device(response: Response, user_id: str = Depends(current_user)) -> None:
    owner_device = os.getenv("ZHIHU_CREATOR_DEVICE_ID", "").strip()
    if not owner_device:
        raise HTTPException(503, "请先在后端将 ZHIHU_CREATOR_DEVICE_ID 配置为创作者本人控制的设备")
    with closing(connect_database()) as connection:
        owner = connection.execute(
            "SELECT 1 FROM devices WHERE device_id = ? AND user_id = ?", (owner_device, user_id)
        ).fetchone()
    if owner is None:
        raise HTTPException(403, "仅创作者本人配置的设备可访问")
    response.headers["Cache-Control"] = "private, no-store"


app.include_router(creator_router, dependencies=[Depends(require_creator_device)])
app.include_router(knowledge_router, dependencies=[Depends(require_creator_device)])
app.include_router(tools_router, dependencies=[Depends(require_creator_device)])


@app.get("/zhihu/search", tags=["知乎搜索"], response_model=SearchResponse, summary="搜索知乎站内内容",
         dependencies=[Depends(current_user)])
def search_zhihu_content(
    query: Annotated[str, Query(min_length=1, description="查询关键词，例如：第一次实习面试")],
    count: Annotated[int, Query(description="结果数，默认及上限均为 10")] = 10,
    sort_by: Annotated[str | None, Query(description="可留空，例如 VoteUpCount:desc")] = None,
) -> SearchResponse:
    query = query.strip()
    if not query:
        raise HTTPException(422, "查询关键词不能为空")
    return search_zhihu(query, count if 0 < count <= 10 else 10, sort_by)


@app.get("/zhihu/global-search", tags=["全网搜索"], response_model=GlobalSearchResponse, summary="搜索全网公开内容",
         dependencies=[Depends(current_user)])
def search_web_content(
    query: Annotated[str, Query(min_length=1, description="搜索问题或关键词")],
    count: Annotated[int, Query(ge=1, le=20)] = 10,
    search_db: Literal["all", "realtime", "static"] = "all",
    filter_expr: Annotated[str | None, Query(alias="filter", description='可留空，例如 host=="python.org"')] = None,
) -> GlobalSearchResponse:
    query = query.strip()
    if not query:
        raise HTTPException(422, "查询关键词不能为空")
    return search_web(query, count, filter_expr, search_db)


@app.get("/zhihu/hot-list", tags=["知乎热榜"], response_model=HotListResponse, summary="获取当前知乎热榜",
         dependencies=[Depends(current_user)])
def zhihu_hot_list(limit: Annotated[int, Query(description="默认 30；范围 1–30，越界按 30 处理")] = 30):
    return get_hot_list(limit)


@app.get("/zhihu/question-recommendations", tags=["知乎问题发现"], response_model=QuestionRecommendations, summary="推荐适合回答的知乎问题",
         dependencies=[Depends(current_user)])
def zhihu_question_recommendations(
    query: Annotated[str | None, Query(description="主题关键词。省略时按后端 Access Secret 所属知乎账号的画像推荐")] = None,
    count: Annotated[int, Query(ge=1, le=20, description="最多返回的问题数")] = 5,
):
    return recommend_questions(query, count)


def read_profile(connection: sqlite3.Connection, user_id: str) -> ProfileResponse:
    row = connection.execute("SELECT * FROM user_profiles WHERE user_id = ?", (user_id,)).fetchone()
    if row is None:
        return ProfileResponse(basic_info={}, interests=[], updated_at=None)
    return ProfileResponse(
        basic_info=json.loads(row["basic_info"]), interests=json.loads(row["interests"]), updated_at=row["updated_at"]
    )


@app.get("/me/profile", tags=["用户画像"], response_model=ProfileResponse, summary="获取我的画像")
def get_profile(user_id: str = Depends(current_user)) -> ProfileResponse:
    with closing(connect_database()) as connection:
        return read_profile(connection, user_id)


@app.patch("/me/profile", tags=["用户画像"], response_model=ProfileResponse, summary="修改我的画像")
def patch_profile(patch: ProfilePatch, user_id: str = Depends(current_user)) -> ProfileResponse:
    if patch.basic_info is None and patch.interests is None:
        raise HTTPException(status_code=422, detail="请提供 basic_info 或 interests")
    with closing(connect_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        profile = read_profile(connection, user_id)
        basic_info = patch.basic_info if patch.basic_info is not None else profile.basic_info
        interests = patch.interests if patch.interests is not None else profile.interests
        connection.execute(
            """
            INSERT INTO user_profiles (user_id, basic_info, interests, updated_at)
            VALUES (?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            ON CONFLICT(user_id) DO UPDATE SET basic_info=excluded.basic_info,
                interests=excluded.interests, updated_at=excluded.updated_at
            """,
            (user_id, json.dumps(basic_info, ensure_ascii=False), json.dumps(interests, ensure_ascii=False)),
        )
        return read_profile(connection, user_id)


@app.put("/me/memory-consent", tags=["长期记忆授权"], response_model=MemoryConsentResponse, summary="设置长期记忆授权")
def set_memory_consent(change: MemoryConsentRequest, user_id: str = Depends(current_user)) -> MemoryConsentResponse:
    with closing(connect_database()) as connection, connection:
        row = connection.execute(
            """
            UPDATE devices SET consent_updated_at = CASE
                WHEN consent_updated_at IS NULL OR memory_consent <> ? THEN strftime('%Y-%m-%dT%H:%M:%fZ','now')
                ELSE consent_updated_at END, memory_consent = ?
            WHERE user_id = ? RETURNING memory_consent, consent_updated_at
            """,
            (change.consent, change.consent, user_id),
        ).fetchone()
    return MemoryConsentResponse(consent=bool(row["memory_consent"]), updated_at=row["consent_updated_at"])


@lru_cache(maxsize=1)
def load_speech_model():
    import whisper

    return whisper.load_model(str(SPEECH_MODEL_PATH), device="cpu")


def recognize_recording(audio_file: UploadFile) -> tuple[str, str, int]:
    import av
    import numpy as np

    audio_file.file.seek(0)
    with av.open(audio_file.file, mode="r") as source:
        if not source.streams.audio:
            raise ValueError("No audio stream found")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
        samples = [
            part.to_ndarray().ravel()
            for frame in source.decode(audio=0)
            for part in resampler.resample(frame)
        ]
        samples.extend(part.to_ndarray().ravel() for part in resampler.resample(None))
    if not samples:
        return "", "", 0
    audio = np.concatenate(samples)
    duration_ms = round(len(audio) * 1000 / 16000)
    if duration_ms > MAX_AUDIO_DURATION_MS:
        raise HTTPException(status_code=413, detail="录音不能超过 60 秒，请分段录制")
    if not audio.any():
        return "", "", duration_ms
    with SPEECH_MODEL_LOCK:
        result = load_speech_model().transcribe(
            audio, task="transcribe", language="zh", fp16=False, temperature=0.0,
            beam_size=3, condition_on_previous_text=False,
        )
    return result["text"].strip(), result["language"], duration_ms


@app.post(
    "/speech/transcribe",
    tags=["语音处理"],
    response_model=SpeechTranscriptionResponse,
    summary="单独转写录音",
    description="用于预览或检查录音转写。需要对话回复时可直接调用 POST /chat/voice-messages。",
)
def transcribe_speech(
    audio_file: SpeechRecording,
    _user_id: Annotated[str, Depends(current_user)],
    session_id: SpeechSession = None,
) -> SpeechTranscriptionResponse:
    return transcribe_recording(audio_file, allow_simulated=True)


def _inspect_audio_duration_ms(audio_file: UploadFile) -> int:
    """校验音频可读并返回时长（毫秒），兼容 WAV / WebM / OGG / MP4 / M4A 等浏览器录音格式。"""
    import av

    audio_file.file.seek(0)
    head = audio_file.file.read(12)
    audio_file.file.seek(0)

    # PCM WAV 走严格校验，确保坏/截断 WAV 能及时报 422
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        try:
            with wave.open(audio_file.file, "rb") as recording:
                frame_count = recording.getnframes()
                sample_rate = recording.getframerate()
                bytes_per_frame = recording.getsampwidth() * recording.getnchannels()
                expected_bytes = frame_count * bytes_per_frame
                if sample_rate <= 0 or not 0 < expected_bytes <= (audio_file.size or MAX_AUDIO_BYTES):
                    raise ValueError("Invalid WAV sample rate or data size")
                if len(recording.readframes(frame_count)) != expected_bytes:
                    raise ValueError("Truncated WAV data")
                return round(frame_count * 1000 / sample_rate)
        except (wave.Error, EOFError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="请上传完整的 PCM WAV 或常见浏览器录音格式（WebM/OGG/MP4/M4A）") from exc

    # 其他常见浏览器录音格式（WebM / Opus / OGG / MP4 / M4A / MP3）通过 PyAV 自动解封装校验
    try:
        with av.open(audio_file.file, mode="r") as container:
            if not container.streams.audio:
                raise ValueError("No audio stream")
            stream = container.streams.audio[0]
            if container.duration is not None and container.duration > 0:
                return round(container.duration / 1000)
            if stream.duration is not None and stream.time_base is not None:
                return round(float(stream.duration * stream.time_base) * 1000)
            # WebM 等流式录制可能未写容器头 duration，解码计数兜底
            resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
            total_samples = 0
            for frame in container.decode(audio=0):
                for part in resampler.resample(frame):
                    total_samples += part.samples
            for part in resampler.resample(None):
                total_samples += part.samples
            if total_samples <= 0:
                raise ValueError("Empty audio stream")
            return round(total_samples * 1000 / 16000)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail="无法解析录音文件，请上传完整的 WAV/WebM/OGG/MP4/M4A 音频") from exc
    finally:
        audio_file.file.seek(0)


def transcribe_recording(
    audio_file: UploadFile, *, allow_simulated: bool = False
) -> SpeechTranscriptionResponse:
    audio_file.file.seek(0, os.SEEK_END)
    size = audio_file.file.tell()
    audio_file.file.seek(0)
    if not size:
        raise HTTPException(status_code=422, detail="请上传非空的录音文件")
    if size > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="录音文件不能超过 10 MiB")

    duration_ms = _inspect_audio_duration_ms(audio_file)
    if duration_ms > MAX_AUDIO_DURATION_MS:
        raise HTTPException(status_code=413, detail="录音不能超过 60 秒，请分段录制")

    provider = os.getenv("TOY_SPEECH_PROVIDER", "local").strip().lower()
    if provider == "xfyun":
        from xfyun_speech import transcribe
        text, duration_ms = transcribe(audio_file)
        return SpeechTranscriptionResponse(text=text, duration_ms=duration_ms,
                                           simulated=False, language="zh", provider="xfyun")
    if provider != "local":
        raise HTTPException(503, "语音识别服务配置不正确，请检查 TOY_SPEECH_PROVIDER")
    if not SPEECH_MODEL_PATH.is_file():
        if allow_simulated:
            return SpeechTranscriptionResponse(
                text="你好看山，请给我一个放松的小建议。",
                duration_ms=duration_ms,
                simulated=True,
            )
        raise HTTPException(status_code=503, detail="本地语音识别模型尚未安装")

    try:
        text, language, decoded_ms = recognize_recording(audio_file)
        if decoded_ms > 0:
            duration_ms = decoded_ms
    except HTTPException:
        raise
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="本地语音识别失败，请检查模型安装或重试") from exc
    if not text:
        raise HTTPException(status_code=422, detail="没有识别到清晰的语音，请重新录制")
    if language == "zh":
        text = simplified_chinese.convert(text)
    return SpeechTranscriptionResponse(text=text, duration_ms=duration_ms, simulated=False, language=language)


def generate_chat_reply(messages: list[dict[str, str]]) -> tuple[str, bool]:
    url = os.getenv("TOY_CHAT_COMPLETIONS_URL", "").strip()
    model = os.getenv("TOY_CHAT_MODEL", "").strip()
    api_key = os.getenv("TOY_CHAT_API_KEY", "").strip()
    if not any((url, model, api_key)):
        return "我在这里听着。愿意跟我说说，哪一件事最让你在意吗？", True
    if not all((url, model, api_key)):
        raise HTTPException(status_code=503, detail="模型配置不完整，请核对接口地址、模型和 API Key")

    try:
        endpoint = httpx.URL(url)
        headers = {"Authorization": f"Bearer {api_key}"}
        if (
            endpoint.scheme == "https"
            and endpoint.host == "developer.zhihu.com"
            and endpoint.path == "/v1/chat/completions"
        ):
            headers["X-Request-Timestamp"] = str(int(time()))
        transport = httpx.HTTPTransport(proxy=os.getenv("TOY_CHAT_PROXY") or None, retries=1)
        with httpx.Client(transport=transport, timeout=httpx.Timeout(30.0, connect=8.0)) as client:
            result = client.post(
                endpoint,
                headers=headers,
                json={"model": model, "messages": messages, "stream": False},
            )
        result.raise_for_status()
        reply = result.json()["choices"][0]["message"]["content"]
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="对话模型响应超时，请重试") from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            detail = "模型服务拒绝鉴权，请检查 API Key 和模型权限"
        elif status == 429:
            detail = "模型服务限流或额度不足，请稍后重试"
        else:
            detail = "模型服务调用失败，请检查接口地址和模型名称"
        raise HTTPException(status_code=502, detail=detail) from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise HTTPException(status_code=502, detail="无法连接到对话模型服务") from exc
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="模型服务的返回格式不符合预期") from exc
    if not isinstance(reply, str) or not reply.strip():
        raise HTTPException(status_code=502, detail="模型没有返回可用的文字，请重试")
    return reply.strip(), False


@app.post(
    "/chat/messages",
    tags=["知乎直答"],
    response_model=ChatMessageResponse,
    summary="发送文字消息",
    responses={409: {"description": "消息编号冲突或当前会话正在生成回复"}},
)
def send_chat_message(
    message: ChatMessageRequest,
    request: Request,
    user_id: str = Depends(current_user),
) -> ChatMessageResponse:
    replies: dict[tuple[str, str], RecentChatReply] = request.app.state.chat_replies
    in_flight: dict[tuple[str, str], tuple[str, str]] = request.app.state.chat_in_flight
    key = (user_id, message.client_message_id)
    session_id = message.session_id or uuid4().hex
    session_key = (user_id, session_id)
    with request.app.state.chat_lock:
        now = monotonic()
        expired = [item_key for item_key, item in replies.items() if item.expires_at <= now]
        for item_key in expired:
            del replies[item_key]

        previous = replies.get(key)
        if previous is not None:
            different_session = (
                message.session_id is not None and message.session_id != previous.response.session_id
            )
            if message.text != previous.text or different_session:
                raise HTTPException(status_code=409, detail="请为新消息使用新的 client_message_id")
            return previous.response

        if key in in_flight or session_key in in_flight.values():
            raise HTTPException(status_code=409, detail="当前会话正在生成回复，请稍后重试")

        history = [
            item for (owner, _), item in replies.items()
            if owner == user_id and item.response.session_id == session_id and not item.response.simulated
        ][-4:]
        in_flight[key] = session_key

    try:
        persona_instruction = (
            "【回答要求】你现在是陪伴掌机里的“刘看山”，正在通过极小的掌机气泡陪伴用户聊天。"
            "请务必只用 1~2 句温暖、自然、口语化的简体中文回应（总字数控制在 45 字以内），"
            "不要用 Markdown 加粗/列表/分点，不要长篇说教，也不要纠正语音识别里的同音错别字。"
            "先共情安抚，最多轻轻问一个小问题或轻声陪着对方。"
        )
        model_messages = [{"role": "system", "content": persona_instruction}]
        for item in history:
            model_messages.append({"role": "user", "content": item.text})
            model_messages.append({"role": "assistant", "content": item.response.reply})
        # 知乎直答部分模型对 system 角色权重较弱，把简短风格约束紧贴用户输入确保掌机气泡短小温柔
        user_prompt = f"{persona_instruction}\n\n用户刚刚对你说：{message.text}\n\n请直接以刘看山的口吻回复："
        model_messages.append({"role": "user", "content": user_prompt})
        reply, simulated = generate_chat_reply(model_messages)
        # 已有至少 1 轮历史或本句较长（像是在倾诉）时提示前端可以引导摇一摇
        suggest_shake = len(history) >= 1 or len(message.text) >= 12
        response = ChatMessageResponse(
            message_id=uuid4().hex,
            session_id=session_id,
            reply=reply,
            emotion="unknown",
            session_summary=message.text[:120],
            suggest_shake=suggest_shake,
            zhihu_suggestion=None,
            simulated=simulated,
        )
        with request.app.state.chat_lock:
            # 对话仅在内存中暂存三分钟，限制联调服务保留的记录数量。
            if len(replies) >= 512:
                del replies[next(iter(replies))]
            replies[key] = RecentChatReply(monotonic() + 180, message.text, response)
        return response
    finally:
        with request.app.state.chat_lock:
            del in_flight[key]


@app.post("/chat/voice-messages", tags=["知乎直答"], response_model=VoiceChatResponse, summary="发送录音并获取对话回复")
def send_voice_message(
    request: Request,
    audio_file: SpeechRecording,
    client_message_id: Annotated[ChatIdentifier, Form()],
    user_id: Annotated[str, Depends(current_user)],
    session_id: SpeechSession = None,
) -> VoiceChatResponse:
    transcription = transcribe_recording(audio_file)
    if len(transcription.text) > MAX_CHAT_TEXT_LENGTH:
        raise HTTPException(status_code=422, detail="转写文字太长，请分成几段录音")
    message = ChatMessageRequest(
        client_message_id=client_message_id, session_id=session_id, text=transcription.text
    )
    chat = send_chat_message(message, request, user_id)
    return VoiceChatResponse(transcription=transcription, chat=chat)


@app.post("/speech/synthesize", tags=["语音处理"], response_model=SpeechSynthesisResponse, summary="将回复文字合成为语音")
def synthesize_speech(
    message: SpeechSynthesisRequest, request: Request, user_id: str = Depends(current_user)
) -> SpeechSynthesisResponse:
    from windows_tts import synthesize_wav

    if not SYNTHESIS_SLOTS.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="语音合成繁忙，请稍后重试", headers={"Retry-After": "2"})
    try:
        audio = synthesize_wav(message.text, message.voice_id)
        with wave.open(BytesIO(audio), "rb") as wav:
            duration_ms = round(wav.getnframes() * 1000 / wav.getframerate())
        if duration_ms <= 0:
            raise ValueError("Empty synthesized audio")
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="语音合成超时，请重试") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="本机语音合成不可用，请检查 Windows 普通话语音包和所选音色") from exc
    except (wave.Error, EOFError, ValueError, ZeroDivisionError) as exc:
        raise HTTPException(status_code=502, detail="合成引擎没有生成有效的 WAV 音频") from exc
    finally:
        SYNTHESIS_SLOTS.release()

    link_token = secrets.token_urlsafe(32)
    now = int(time())
    with closing(connect_database()) as connection, connection:
        connection.execute("DELETE FROM speech_audio WHERE expires_at <= ?", (now,))
        connection.execute(
            "INSERT INTO speech_audio (link_hash, expires_at, wav) VALUES (?, ?, ?)",
            (digest(link_token), now + AUDIO_LINK_LIFETIME_SECONDS, audio),
        )
    return SpeechSynthesisResponse(
        audio_url=str(request.url_for("play_speech_audio", link_token=link_token)), duration_ms=duration_ms
    )


@app.get(
    "/speech/audio/{link_token}.wav",
    tags=["语音处理"], summary="播放合成语音", response_class=Response,
    responses={200: {"content": {"audio/wav": {}}}, 404: {"description": "音频链接无效或已过期"}},
)
def play_speech_audio(link_token: str) -> Response:
    with closing(connect_database()) as connection:
        row = connection.execute(
            "SELECT wav FROM speech_audio WHERE link_hash = ? AND expires_at > ?",
            (digest(link_token), int(time())),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="音频链接无效或已过期，请重新合成")
    return Response(content=row["wav"], media_type="audio/wav", headers={"Cache-Control": "private, no-store"})


def count_unread_messages(connection: sqlite3.Connection, user_id: str) -> int:
    return connection.execute(
        "SELECT COUNT(*) FROM messages WHERE recipient_user_id = ? AND read_at IS NULL",
        (user_id,),
    ).fetchone()[0]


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


@app.post("/cards/{card_id}/cheer", tags=["助力与来信"], response_model=CheerResponse, summary="长按为卡片作者加油",
          responses={404: {"description": "卡片没有已关联的收件人"}, 409: {"description": "操作编号已用于其他卡片或给自己加油"}})
def cheer_for_card(card_id: str, action: CheerRequest, user_id: str = Depends(current_user)) -> CheerResponse:
    with closing(connect_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute(
            "SELECT card_id, message_id FROM card_cheers WHERE sender_user_id = ? AND client_action_id = ?",
            (user_id, action.client_action_id),
        ).fetchone()
        if previous is not None:
            if previous["card_id"] != card_id:
                raise HTTPException(409, "这个操作编号已经用于另一张卡片")
            return CheerResponse(delivered=True, message_id=previous["message_id"])

        card = connection.execute("SELECT author_user_id FROM card_authors WHERE card_id = ?", (card_id,)).fetchone()
        if card is None:
            raise HTTPException(404, "这张卡片还没有关联可收信的玩具用户")
        if card["author_user_id"] == user_id:
            raise HTTPException(409, "这是你自己的卡片")
        message_id = uuid4().hex
        connection.execute(
            "INSERT INTO messages (message_id, recipient_user_id, type, title, content) VALUES (?, ?, 'support', ?, ?)",
            (message_id, card["author_user_id"], "有人为你加油", "有人看到了你的分享，给你送来了一份鼓励。"),
        )
        connection.execute(
            "INSERT INTO card_cheers (sender_user_id, client_action_id, card_id, message_id) VALUES (?, ?, ?, ?)",
            (user_id, action.client_action_id, card_id, message_id),
        )
    return CheerResponse(delivered=True, message_id=message_id)


@app.get("/messages", tags=["助力与来信"], response_model=MessageListResponse, summary="获取来信列表")
def list_messages(
    unread_only: bool = False,
    limit: int = Query(default=20, ge=1, le=100),
    user_id: str = Depends(current_user),
) -> MessageListResponse:
    with closing(connect_database()) as connection, connection:
        # 列表和未读总数从数据库的同一个快照读取。
        connection.execute("BEGIN")
        rows = connection.execute(
            """
            SELECT message_id, type, title, content, created_at, read_at IS NOT NULL AS is_read
            FROM messages
            WHERE recipient_user_id = ? AND (? = 0 OR read_at IS NULL)
            ORDER BY created_at DESC, message_id DESC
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


def provision_device(device_id: str) -> str:
    activation_code = secrets.token_urlsafe(24)
    with closing(connect_database()) as connection, connection:
        connection.execute(
            """
            INSERT INTO devices (device_id, user_id, activation_code_hash)
            VALUES (?, ?, ?)
            """,
            (device_id, uuid4().hex, digest(activation_code)),
        )
    return activation_code


def seed_test_message(device_id: str, *, new_message: bool = False) -> bool:
    with closing(connect_database()) as connection, connection:
        device = connection.execute(
            "SELECT user_id FROM devices WHERE device_id = ?", (device_id,)
        ).fetchone()
        if device is None:
            raise LookupError(f"找不到设备 {device_id}，请先登记设备")

        user_id = device["user_id"]
        message_id = f"test-support-{uuid4().hex}" if new_message else f"test-support-{user_id}"
        result = connection.execute(
            """
            INSERT INTO messages (message_id, recipient_user_id, type, title, content)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(message_id) DO NOTHING
            """,
            (
                message_id,
                user_id,
                "support",
                "你收到了一封测试来信",
                "这是一封模拟的助力来信，用来验证收件箱和首页未读提醒。",
            ),
        )
        return result.rowcount == 1


def seed_test_card(device_id: str) -> str:
    card_id = f"demo-card-{device_id}"
    with closing(connect_database()) as connection, connection:
        device = connection.execute("SELECT user_id FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        if device is None:
            raise LookupError(f"找不到设备 {device_id}，请先登记设备")
        connection.execute(
            "INSERT INTO card_authors (card_id, author_user_id) VALUES (?, ?) ON CONFLICT(card_id) DO NOTHING",
            (card_id, device["user_id"]),
        )
    return card_id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="准备本地联调所需的设备和来信")
    parser.add_argument("device_id", help="设备编号，例如 DEMO-A")
    message_options = parser.add_mutually_exclusive_group()
    message_options.add_argument("--seed-test-card", action="store_true", help="准备一张以该设备用户为作者的助力测试卡")
    message_options.add_argument(
        "--seed-test-message", action="store_true", help="添加一封固定的测试来信（可重复运行）"
    )
    message_options.add_argument(
        "--new-test-message", action="store_true", help="每次给设备对应的用户添加一封新测试来信"
    )
    args = parser.parse_args()
    if not 1 <= len(args.device_id.strip()) <= 64 or args.device_id != args.device_id.strip():
        parser.error("设备编号应为 1–64 个字符，首尾不留空格")
    initialize_database()
    if args.seed_test_card:
        try:
            print(f"助力测试卡 card_id = {seed_test_card(args.device_id)}")
        except LookupError as exc:
            parser.error(str(exc))
        raise SystemExit(0)
    if args.seed_test_message or args.new_test_message:
        try:
            inserted = seed_test_message(args.device_id, new_message=args.new_test_message)
        except LookupError as exc:
            parser.error(str(exc))
        if inserted:
            print(f"已给 {args.device_id} 对应的用户添加一封未读测试来信")
        else:
            print(f"{args.device_id} 对应的用户已有测试来信")
        raise SystemExit(0)

    try:
        code = provision_device(args.device_id)
    except sqlite3.IntegrityError:
        parser.error("该设备编号已登记，请使用新的测试编号")
    print(f"设备编号 {args.device_id}\n激活码 {code}")
