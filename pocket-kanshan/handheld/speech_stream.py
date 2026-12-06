"""Authenticated PCM streaming; audio and transcripts are never stored or logged."""

import asyncio
import json
import os
from threading import BoundedSemaphore
from time import monotonic
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials
from starlette.concurrency import run_in_threadpool
from websockets.exceptions import WebSocketException

import xfyun_speech

DEMO_ORIGIN = "https://liukanshan-demo-359936-9-1328981399.sh.run.tcloudbase.com"
AUTH_TIMEOUT_SECONDS = 5
AUDIO_IDLE_SECONDS = 5
MAX_CAPTURE_WALL_SECONDS = 65
TOTAL_TIMEOUT_SECONDS = 85
MAX_FRAME_BYTES = 8192
MAX_AUDIO_BYTES = 60 * 16000 * 2
STREAM_SLOTS = BoundedSemaphore(4)


class StreamFault(Exception):
    def __init__(self, detail, code=1008):
        self.detail, self.code = detail, code


def origin_allowed(origin):
    # ESP32/nonbrowser clients omit Origin but must still authenticate the first frame.
    if origin is None:
        return True
    if not isinstance(origin, str) or len(origin) > 2048:
        return False
    try:
        parsed = urlsplit(origin)
        if (parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            return False
        parsed.port  # Reject malformed ports without trusting an arbitrary Host header.
        if parsed.scheme in {"http", "https"} and parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
            return True
        configured = os.getenv("HANDHELD_PHONE_ORIGIN", "").rstrip("/")
        trusted = {DEMO_ORIGIN}
        if configured.startswith("https://"):
            trusted.add(configured)
        return parsed.scheme == "https" and origin.rstrip("/") in trusted
    except ValueError:
        return False


def control_message(message, max_length):
    if message.get("type") == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    raw = message.get("text")
    if not isinstance(raw, str) or len(raw) > max_length:
        raise StreamFault("语音协议不正确，请重新开始录音。")
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, RecursionError) as exc:
        raise StreamFault("语音控制消息无效，请重新开始录音。") from exc
    if not isinstance(value, dict):
        raise StreamFault("语音控制消息无效，请重新开始录音。")
    return value


def create_speech_router(current_user):
    router = APIRouter(tags=["看山对话"])

    @router.websocket("/speech/stream")
    async def speech_stream(socket: WebSocket):
        if not origin_allowed(socket.headers.get("origin")):
            await socket.close(code=1008)
            return
        await socket.accept()
        acquired = False
        close_code = 1000
        state = {"bytes": 0, "ready_at": None, "finished": False, "idle_timer": None}

        async def fail(detail, code):
            nonlocal close_code
            close_code = code
            try:
                await socket.send_json({"type": "error", "detail": detail})
            except (WebSocketDisconnect, RuntimeError, OSError):
                pass

        try:
            async with asyncio.timeout(AUTH_TIMEOUT_SECONDS):
                start = control_message(await socket.receive(), 2048)
                token = start.get("token")
                if (set(start) != {"type", "token"} or start.get("type") != "start"
                        or not isinstance(token, str) or not 1 <= len(token) <= 512):
                    raise StreamFault("请先发送登录凭据再开始录音。")
                # Reuse the existing device-token verifier; a token never appears in a URL.
                await run_in_threadpool(current_user, HTTPAuthorizationCredentials(
                    scheme="Bearer", credentials=token
                ))
            if not STREAM_SLOTS.acquire(blocking=False):
                raise StreamFault("语音识别忙，请稍后再试。", 1013)
            acquired = True

            async def ready():
                state["ready_at"] = monotonic()
                idle_timer = state["idle_timer"]
                if idle_timer is not None and not idle_timer.expired():
                    idle_timer.reschedule(asyncio.get_running_loop().time() + AUDIO_IDLE_SECONDS)
                await socket.send_json({"type": "ready"})

            async def partial(text):
                await socket.send_json({"type": "partial", "text": text})

            # A small queue bounds PCM memory and lets disconnect cancel an in-flight cloud connect.
            audio_queue = asyncio.Queue(maxsize=8)

            async def receive_audio():
                while True:
                    timeout = 12
                    if state["ready_at"] is not None:
                        remaining = MAX_CAPTURE_WALL_SECONDS - (monotonic() - state["ready_at"])
                        if remaining <= 0:
                            raise StreamFault("录音不能超过 60 秒，请分段说话。", 1009)
                        timeout = min(AUDIO_IDLE_SECONDS, remaining)
                    async with asyncio.timeout(timeout) as idle_timer:
                        state["idle_timer"] = idle_timer
                        try:
                            message = await socket.receive()
                        finally:
                            state["idle_timer"] = None
                    if message.get("type") == "websocket.disconnect":
                        raise WebSocketDisconnect(message.get("code", 1000))
                    if state["ready_at"] is None:
                        raise StreamFault("请等语音服务就绪后再发送音频。")
                    data = message.get("bytes")
                    if data is not None:
                        if not data or len(data) > MAX_FRAME_BYTES or len(data) % 2:
                            raise StreamFault("音频帧须为不超过 8192 字节的 16 位 PCM。", 1009)
                        state["bytes"] += len(data)
                        if state["bytes"] > MAX_AUDIO_BYTES:
                            raise StreamFault("录音不能超过 60 秒，请分段说话。", 1009)
                        await audio_queue.put(data)
                        continue
                    finish = control_message(message, 512)
                    if finish != {"type": "finish"}:
                        raise StreamFault("录音中只接受 PCM 或结束消息。")
                    if not state["bytes"]:
                        raise StreamFault("没有收到录音，请重新录音。")
                    state["finished"] = True
                    await audio_queue.put(None)
                    return

            async def chunks():
                while True:
                    frame = await audio_queue.get()
                    if frame is None:
                        return
                    yield frame

            receiver = asyncio.create_task(receive_audio())
            recognition = asyncio.create_task(xfyun_speech.recognize_stream(
                chunks(), on_ready=ready, on_partial=partial
            ))
            try:
                async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS):
                    done, _ = await asyncio.wait(
                        [receiver, recognition], return_when=asyncio.FIRST_COMPLETED
                    )
                    if receiver in done:
                        await receiver  # A disconnect/error cancels cloud work before it can continue.
                        text = await recognition
                    else:
                        text = await recognition
                        await receiver
            finally:
                receiver.cancel()
                recognition.cancel()
                await asyncio.gather(receiver, recognition, return_exceptions=True)
            if not state["finished"] or not isinstance(text, str) or not text.strip():
                raise StreamFault("没有识别到清晰的语音，请重新录音。")
            await socket.send_json({
                "type": "final", "text": text.strip(),
                "duration_ms": round(state["bytes"] / 32), "provider": "xfyun",
            })
        except WebSocketDisconnect:
            return
        except StreamFault as exc:
            await fail(exc.detail, exc.code)
        except HTTPException as exc:
            detail = "请先登录后再录音。" if exc.status_code == 401 else "讯飞语音识别暂不可用，请稍后再试。"
            await fail(detail, 1008 if exc.status_code == 401 else 1011)
        except TimeoutError:
            await fail("语音连接等待超时，请重新录音。", 1008)
        except (OSError, WebSocketException, ValueError, KeyError, TypeError, RecursionError):
            # Upstream exceptions may include signed URLs; never echo their details or log them.
            await fail("无法完成讯飞识别，请稍后再试。", 1011)
        finally:
            if acquired:
                STREAM_SLOTS.release()
            try:
                await socket.close(code=close_code)
            except (WebSocketDisconnect, RuntimeError, OSError):
                pass

    return router
