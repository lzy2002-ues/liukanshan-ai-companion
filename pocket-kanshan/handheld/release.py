"""New handheld endpoints over the deployed service's existing device identities."""

import asyncio
import base64
import os
from contextlib import closing
from io import BytesIO
from time import monotonic
from types import SimpleNamespace
from typing import Annotated

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from shake_core.errors import ApiError
from shake_core.matching import Matcher
from shake_core.schemas import valid_zhihu_url
from shake_core.topics import THEMES, question_context
from shake_core.util import canonical_url
from shake_core.zhihu import ZhihuClient

ZHIDA_CHAT_URL = "https://developer.zhihu.com/v1/chat/completions"


def create_provider():
    secret = os.getenv("ZHIHU_ACCESS_SECRET", "").strip()
    return ZhihuClient(SimpleNamespace(zhihu_access_secret=SecretStr(secret) if secret else None))


def previously_sent_to_zhida(state, user_id, text):
    """Reuse only the caller's recent utterance already processed by the same provider."""
    if not text or os.getenv("TOY_CHAT_COMPLETIONS_URL", "").strip() != ZHIDA_CHAT_URL:
        return False
    with state.chat_lock:
        now = monotonic()
        return any(
            owner == user_id and item.expires_at > now and item.text.strip() == text
            and not item.response.simulated
            for (owner, _), item in state.chat_replies.items()
        )


def initialize_tables(db):
    # Additive tables keep the original device and message databases compatible.
    db.execute("""
        CREATE TABLE IF NOT EXISTS zhihu_shake_seen (
            user_id TEXT NOT NULL REFERENCES devices(user_id),
            url TEXT NOT NULL,
            PRIMARY KEY (user_id, url)
        )
    """)


class MatchTopic(BaseModel):
    text: str = Field(default="", max_length=4000)


class OriginalQrRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, AfterValidator(valid_zhihu_url)]


class DeviceZhihuSeen:
    def __init__(self, connect_database, user_id):
        self.connect_database = connect_database
        self.user_id = user_id

    def load_urls(self):
        with closing(self.connect_database()) as db:
            rows = db.execute("SELECT url FROM zhihu_shake_seen WHERE user_id=?", (self.user_id,))
            return {("url", row["url"]) for row in rows}

    async def seen(self):
        return await run_in_threadpool(self.load_urls)

    def record(self, url, build_card):
        with closing(self.connect_database()) as db, db:
            result = db.execute(
                "INSERT OR IGNORE INTO zhihu_shake_seen VALUES (?,?)",
                (self.user_id, canonical_url(url)),
            )
            if result.rowcount == 1:
                # Commit the encounter and the card used by the existing cheer API together.
                return build_card(db)
            return None


class RequestSizeLimit:
    """Enforce the limits on new JSON routes before decoding the request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or scope["method"] != "POST"
                or scope["path"] not in {
                    "/encounters/cheer", "/encounters/original-qr", "/device/speech/pcm"
                }):
            await self.app(scope, receive, send)
            return

        async def reject():
            await JSONResponse({"detail": "请求内容过长。"}, status_code=413)(scope, receive, send)

        limit = 16 * 1024
        length = Headers(scope=scope).get("content-length")
        if length is not None and (not length.isascii() or not length.isdecimal()
                                   or len(length) > 10 or int(length) > limit):
            await reject()
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > limit:
                await reject()
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        async def bounded_receive():
            nonlocal body
            if body is not None:
                message = {"type": "http.request", "body": bytes(body), "more_body": False}
                body = None
                return message
            return await receive()

        await self.app(scope, bounded_receive, send)


def create_router(connect_database, current_user, build_card):
    router = APIRouter(tags=["掌机联调"])
    from handheld.speech_stream import create_speech_router
    router.include_router(create_speech_router(current_user))

    @router.post("/encounters/match")
    async def match_zhihu(topic: MatchTopic, request: Request, user_id: str = Depends(current_user)):
        seen = DeviceZhihuSeen(connect_database, user_id)
        provider = request.app.state.shake_zhihu
        text = topic.text.strip()
        context = question_context(text)
        mode = "dialogue" if text else "hot_list"
        keywords = [THEMES[tag] for tag in context["tags"]] if text else ["知乎热榜"]
        keyword_unavailable = False
        try:
            async with asyncio.timeout(8 if text else 6):
                matcher = Matcher(seen, provider)
                card = None
                if previously_sent_to_zhida(request.app.state, user_id, text):
                    try:
                        # The original utterance goes to Zhida, and only validated terms go to search.
                        async with asyncio.timeout(5):
                            card = await matcher.match(context, public_question=text)
                    except (ApiError, TimeoutError):
                        keyword_unavailable = True
                if card is None:
                    card = await matcher.match(context, search_only=bool(text))
                if card:
                    url = card["zhihu_content"]["url"]
                    summary = card["summary"]
                    if not text and card.get("content_type") in {"zhihu_question", "zhihu_article"}:
                        try:
                            async with asyncio.timeout(2):
                                summary = await provider.hot_summary(card)
                        except (ApiError, TimeoutError):
                            pass
                    result = {**card, "summary": summary,
                              "zhihu_content": {**card["zhihu_content"], "url": canonical_url(url)}}

                    def persist(connection):
                        return build_card(connection, user_id, result, mode, keywords)

                    saved = await run_in_threadpool(seen.record, url, persist)
                    if saved is not None:
                        return {"mode": mode, "keywords": keywords, "search_count": 1, "card": saved, "reason": ""}
        except (ApiError, TimeoutError) as exc:
            raise HTTPException(503, "知乎内容暂时不可用，请稍后再试。") from exc
        if keyword_unavailable and not context["tags"]:
            reason = "知乎直答提词或知乎搜索暂时不可用，请稍后再试。"
        elif text:
            reason = "暂时没有找到与刚才话题相关的知乎内容。"
        else:
            reason = "暂时没有合适的知乎内容，可以稍后再试。"
        return {"mode": mode, "keywords": keywords, "search_count": 0, "card": None, "reason": reason}

    @router.post("/encounters/random")
    async def random_hot_encounter(request: Request, user_id: str = Depends(current_user)):
        return await match_zhihu(MatchTopic(), request, user_id)

    @router.post("/encounters/original-qr")
    def original_post_qr(body: OriginalQrRequest, user_id: str = Depends(current_user)):
        url = canonical_url(body.url)
        with closing(connect_database()) as db:
            if db.execute(
                "SELECT 1 FROM zhihu_shake_seen WHERE user_id=? AND url=?", (user_id, url)
            ).fetchone() is None:
                raise HTTPException(404, "这篇帖子还没有匹配记录，请先摇一摇。")
        # Encode the verified canonical URL locally; never fetch arbitrary URLs or expose identity.
        image = BytesIO()
        qrcode.make(url).save(image, format="PNG")
        return {"image_data_url": "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()}

    return router
