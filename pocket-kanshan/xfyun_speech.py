"""讯飞语音听写，服务端签名和录音上传。"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
from email.utils import formatdate
from time import perf_counter
from urllib.parse import urlencode

import av
from fastapi import HTTPException, UploadFile
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException


def pcm_recording(recording: UploadFile) -> bytes:
    recording.file.seek(0)
    try:
        parts = []
        size = 0
        with av.open(recording.file, mode="r") as source:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in source.decode(audio=0):
                for chunk in resampler.resample(frame):
                    part = chunk.to_ndarray().astype("<i2", copy=False).tobytes()
                    parts.append(part)
                    size += len(part)
                    if size > 16000 * 2 * 60:
                        raise HTTPException(413, "录音不能超过 60 秒")
            for chunk in resampler.resample(None):
                parts.append(chunk.to_ndarray().astype("<i2", copy=False).tobytes())
        return b"".join(parts)
    except HTTPException:
        raise
    except (av.error.FFmpegError, ValueError) as exc:
        raise HTTPException(422, "录音格式无法解析，请重新录音") from exc
    finally:
        recording.file.seek(0)


async def recognize(pcm: bytes, app_id: str, api_key: str, api_secret: str) -> str:
    host = "iat-api.xfyun.cn"
    date = formatdate(usegmt=True)
    signature = hmac.new(api_secret.encode(), f"host: {host}\ndate: {date}\nGET /v2/iat HTTP/1.1".encode(), hashlib.sha256).digest()
    authorization = base64.b64encode(
        f'api_key="{api_key}", algorithm="hmac-sha256", headers="host date request-line", signature="{base64.b64encode(signature).decode()}"'.encode()
    ).decode()
    url = "wss://" + host + "/v2/iat?" + urlencode({"host": host, "date": date, "authorization": authorization})
    # Signed URLs contain credentials. Never include upstream exceptions in client messages.
    async with connect(url, proxy=os.getenv("XFYUN_PROXY") or None, open_timeout=10,
                       close_timeout=3, max_size=1024 * 1024) as ws:
        async def send_audio():
            for offset in range(0, len(pcm), 1280):
                packet = {"data": {"status": 0 if offset == 0 else 1, "format": "audio/L16;rate=16000",
                                   "encoding": "raw", "audio": base64.b64encode(pcm[offset:offset+1280]).decode()}}
                if offset == 0:
                    packet["common"] = {"app_id": app_id}
                    packet["business"] = {"language": "zh_cn", "domain": "iat", "accent": "mandarin",
                                          "dwa": "wpgs", "eos": 10000, "ptt": 1}
                await ws.send(json.dumps(packet))
                await asyncio.sleep(.04)
            await ws.send(json.dumps({"data": {"status": 2, "format": "audio/L16;rate=16000", "encoding": "raw", "audio": ""}}))

        async def read_text():
            segments = {}
            async for message in ws:
                packet = json.loads(message)
                code = packet["code"]
                if code:
                    if code in {11200, 11201, 10110}:
                        detail = "讯飞语音听写未开通、未授权或额度不足，请查看控制台。"
                    else:
                        detail = "讯飞识别失败，请检查服务配置和额度。"
                    raise HTTPException(502, f"{detail}（错误码 {code}）")
                data = packet.get("data", {})
                result = data.get("result")
                if result is not None:
                    if result.get("pgs") == "rpl":
                        start, end = result["rg"]
                        for number in list(segments):
                            if start <= number <= end:
                                del segments[number]
                    segments[result["sn"]] = "".join(word["cw"][0]["w"] for word in result.get("ws", []) if word.get("cw"))
                if data.get("status") == 2:
                    return "".join(segments[n] for n in sorted(segments)).strip()
            raise HTTPException(502, "讯飞识别连接提前结束，请重新录音")

        sender = asyncio.create_task(send_audio())
        reader = asyncio.create_task(read_text())
        try:
            async def finish():
                done, _ = await asyncio.wait([sender, reader], return_when=asyncio.FIRST_COMPLETED)
                if reader in done:
                    return await reader
                await sender
                return await reader
            return await asyncio.wait_for(finish(), timeout=90)
        finally:
            sender.cancel()
            reader.cancel()
            await asyncio.gather(sender, reader, return_exceptions=True)


def transcribe(recording: UploadFile) -> tuple[str, int]:
    app_id, api_key, api_secret = (os.getenv(name, "").strip() for name in (
        "XFYUN_APP_ID", "XFYUN_API_KEY", "XFYUN_API_SECRET"))
    if not all((app_id, api_key, api_secret)):
        raise HTTPException(503, "请在后端配置讯飞 APPID、APIKey 和 APISecret")
    pcm = pcm_recording(recording)
    if not pcm or not any(pcm):
        raise HTTPException(422, "没有识别到语音，请重新录音")
    if len(pcm) > 60 * 32000:
        raise HTTPException(413, "录音不能超过 60 秒")
    try:
        text = asyncio.run(recognize(pcm, app_id, api_key, api_secret))
    except HTTPException:
        raise
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise HTTPException(504, "讯飞语音识别超时，请稍后重试") from exc
    except (OSError, WebSocketException, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "无法完成讯飞识别，请检查网络、密钥和语音听写服务权限") from exc
    if not text:
        raise HTTPException(422, "没有识别到清晰的语音，请重新录音")
    return text, round(len(pcm) / 32)


async def recognize_stream(audio_chunks, *, on_ready, on_partial) -> str:
    """Forward incremental PCM without accumulating a recording or waiting for finish."""
    app_id, api_key, api_secret = (os.getenv(name, "").strip() for name in (
        "XFYUN_APP_ID", "XFYUN_API_KEY", "XFYUN_API_SECRET"))
    if not all((app_id, api_key, api_secret)):
        raise HTTPException(503, "讯飞语音识别尚未配置")
    host = "iat-api.xfyun.cn"
    date = formatdate(usegmt=True)
    signature = hmac.new(api_secret.encode(),
                        f"host: {host}\ndate: {date}\nGET /v2/iat HTTP/1.1".encode(),
                        hashlib.sha256).digest()
    authorization = base64.b64encode(
        f'api_key="{api_key}", algorithm="hmac-sha256", headers="host date request-line", '
        f'signature="{base64.b64encode(signature).decode()}"'.encode()
    ).decode()
    url = "wss://" + host + "/v2/iat?" + urlencode({
        "host": host, "date": date, "authorization": authorization,
    })
    async with connect(url, proxy=os.getenv("XFYUN_PROXY") or None, open_timeout=10,
                       close_timeout=3, max_size=1024 * 1024) as upstream:
        # ready means upstream is connected, so capture need not buffer while connecting.
        await on_ready()
        audio_finished = False

        async def send_audio():
            nonlocal audio_finished
            first = True
            next_at = perf_counter()

            async def pace_until(deadline):
                # Windows' event-loop clock can wake early; sample pacing uses the high-res clock.
                while (delay := deadline - perf_counter()) > 0:
                    await asyncio.sleep(delay)

            async for frame in audio_chunks:
                for offset in range(0, len(frame), 1280):
                    chunk = frame[offset:offset + 1280]
                    await pace_until(next_at)
                    packet = {"data": {
                        "status": 0 if first else 1, "format": "audio/L16;rate=16000",
                        "encoding": "raw", "audio": base64.b64encode(chunk).decode(),
                    }}
                    if first:
                        packet["common"] = {"app_id": app_id}
                        packet["business"] = {
                            "language": "zh_cn", "domain": "iat", "accent": "mandarin",
                            "dwa": "wpgs", "eos": 10000, "ptt": 1,
                        }
                    await upstream.send(json.dumps(packet))
                    first = False
                    next_at = max(next_at, perf_counter()) + len(chunk) / 32000
            if first:
                raise HTTPException(422, "没有收到录音")
            await pace_until(next_at)
            audio_finished = True
            await upstream.send(json.dumps({"data": {
                "status": 2, "format": "audio/L16;rate=16000", "encoding": "raw", "audio": "",
            }}))

        async def read_text():
            segments, previous = {}, ""
            async for raw in upstream:
                try:
                    packet = json.loads(raw)
                    if not isinstance(packet, dict) or packet.get("code") != 0:
                        raise HTTPException(502, "讯飞语音识别失败")
                    data = packet.get("data", {})
                    if not isinstance(data, dict):
                        raise ValueError("invalid result")
                    result = data.get("result")
                    if result is not None:
                        if not isinstance(result, dict):
                            raise ValueError("invalid result")
                        sn = result.get("sn")
                        if not isinstance(sn, int) or isinstance(sn, bool) or not 0 <= sn <= 4096:
                            raise ValueError("invalid sequence")
                        if result.get("pgs") == "rpl":
                            start, end = result["rg"]
                            if (not isinstance(start, int) or not isinstance(end, int)
                                    or not 0 <= start <= end <= 4096):
                                raise ValueError("invalid replacement")
                            for number in list(segments):
                                if start <= number <= end:
                                    del segments[number]
                        words = result.get("ws", [])
                        if not isinstance(words, list) or len(words) > 1024:
                            raise ValueError("invalid words")
                        parts = []
                        for word in words:
                            choices = word.get("cw") if isinstance(word, dict) else None
                            if not isinstance(choices, list) or not choices:
                                raise ValueError("invalid word")
                            text = choices[0].get("w") if isinstance(choices[0], dict) else None
                            if not isinstance(text, str):
                                raise ValueError("invalid word")
                            parts.append(text)
                        segments[sn] = "".join(parts)
                        text = "".join(segments[n] for n in sorted(segments)).strip()
                        if len(text) > 4000:
                            raise ValueError("transcript too long")
                        if text and text != previous:
                            await on_partial(text)
                            previous = text
                    if data.get("status") == 2:
                        if not audio_finished:
                            raise HTTPException(502, "识别连接提前结束")
                        return "".join(segments[n] for n in sorted(segments)).strip()
                except (ValueError, KeyError, TypeError, RecursionError) as exc:
                    raise HTTPException(502, "讯飞识别响应无效") from exc
            raise HTTPException(502, "讯飞识别连接提前结束")

        sender = asyncio.create_task(send_audio())
        reader = asyncio.create_task(read_text())
        try:
            done, _ = await asyncio.wait([sender, reader], return_when=asyncio.FIRST_COMPLETED)
            if reader in done:
                result = await reader
                await sender
                return result
            await sender
            return await asyncio.wait_for(reader, 10)
        finally:
            sender.cancel()
            reader.cancel()
            await asyncio.gather(sender, reader, return_exceptions=True)
