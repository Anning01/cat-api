"""MiniMax H3 standard channel, using the asynchronous Videos API."""
import asyncio
import base64
from contextlib import ExitStack
from decimal import Decimal, InvalidOperation
import json
import mimetypes
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

import httpx

from services.oss.temporary import suppress_signed_queries
from services.video.base import VideoProviderError
from services.video.capabilities import validate_selection
from services.video.unified import UnifiedVideoGenerator
from utils.enums import TaskStatusEnum


JSON_LIMIT = 16 * 1024**2
REQUEST_LIMIT = 256 * 1024**2


def audio_seconds(path):
    try:
        result = subprocess.run([
            "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-format_whitelist",
            "wav,mp3,mov,aac,ogg,flac", "-select_streams", "a:0",
            "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(path),
        ], check=True, timeout=20, capture_output=True)
        probe = json.loads(result.stdout)
        seconds = Decimal(probe["format"]["duration"])
        if probe.get("streams") and seconds.is_finite() and seconds > 0:
            return seconds
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, InvalidOperation):
        pass
    raise VideoProviderError("无法读取参考音频时长")


class WeNewH3Generator(UnifiedVideoGenerator):
    async def submit(self, prompt, duration=4, aspect_ratio="16:9", **kwargs):
        from services.video.sd25_references import download
        mode = kwargs.get("generation_mode", "reference")
        selection = validate_selection("minimax_h3", api_protocol="wenew", generation_mode=mode,
            resolution=kwargs.get("resolution"), duration=duration, aspect_ratio=aspect_ratio,
            output_format=kwargs.get("output_format"), generate_audio=kwargs.get("generate_audio"),
            return_last_frame=kwargs.get("return_last_frame"))
        images = kwargs.get("reference_images") or []
        audios = kwargs.get("reference_audios") or []
        first, last = kwargs.get("first_frame_url"), kwargs.get("last_frame_url")
        if kwargs.get("reference_videos") or len(images) > 9 or len(audios) > 3 or (audios and not images):
            raise VideoProviderError("最多支持 9 张参考图和 3 段配图音频，不支持参考视频")
        if mode == "keyframes":
            if images or audios or not (first and last):
                raise VideoProviderError("首尾帧须成对提供，不能混用普通参考素材")
            media = [("first_frame", first), ("last_frame", last)]
        else:
            if first or last:
                raise VideoProviderError("首尾帧须使用首尾帧模式")
            media = [("images", url) for url in images] + [("audios", url) for url in audios]
        prompt = re.sub(r"@(image|audio)(\d+)", lambda m: f"<{'Picture' if m[1]=='image' else 'Audio'} {m[2]}>", prompt)
        if not prompt.strip() or len(prompt) > 20000:
            raise VideoProviderError("视频提示词须为 1–20000 个字符")
        fields = {"model": self.config.model, "prompt": prompt, "duration": selection.duration,
                  "resolution": selection.resolution, "aspect_ratio": aspect_ratio,
                  "client_task_id": str(kwargs["platform_request_key"])}
        assets = []
        binary_size = 0
        encoded_size = 0
        seconds = Decimal(0)
        suppress_signed_queries()
        with TemporaryDirectory(prefix="h3-media-") as tmp, ExitStack() as streams:
            try:
                async with httpx.AsyncClient(timeout=45, trust_env=False) as storage:
                    for index, (field, url) in enumerate(media):
                        path = Path(tmp) / str(index)
                        audio = field == "audios"
                        limit = min(50_000_000 if audio else 99_999_999, REQUEST_LIMIT - binary_size)
                        mime = await download(storage, url, path, limit, label="参考素材")
                        if mime in {"application/octet-stream", ""}:
                            mime = mimetypes.guess_type(httpx.URL(url).path)[0] or ""
                        if not (mime.startswith("audio/") if audio else mime in {"image/png", "image/jpeg", "image/webp"}):
                            raise VideoProviderError("参考素材格式与类型不符")
                        size = path.stat().st_size
                        if not 0 < size <= limit:
                            raise VideoProviderError("参考素材为空或超过大小限制")
                        if audio:
                            seconds += await asyncio.to_thread(audio_seconds, path)
                            if seconds > 15:
                                raise VideoProviderError("参考音频总时长不能超过 15 秒")
                        binary_size += size
                        encoded_size += 4 * ((size + 2) // 3)
                        assets.append((field, mime, path))
            except (OSError, TimeoutError, httpx.HTTPError, ValueError, KeyError):
                raise VideoProviderError("无法读取参考素材，请检查文件地址") from None

            payload = fields.copy()
            if encoded_size <= JSON_LIMIT:
                for field, mime, path in assets:
                    value = f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")
                    if field in {"images", "audios"}:
                        payload.setdefault(field, []).append(value)
                    else:
                        payload[field] = value
                encoded_size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
            if encoded_size > JSON_LIMIT:
                files = [(field, (path.name + (mimetypes.guess_extension(mime) or ".bin"),
                                  streams.enter_context(path.open("rb")), mime)) for field, mime, path in assets]
                result = await self._request("POST", payload=fields, files=files, max_body_bytes=REQUEST_LIMIT)
            else:
                result = await self._request("POST", payload=payload, max_body_bytes=JSON_LIMIT)
        if result.get("error"):
            raise VideoProviderError("视频渠道拒绝了提交")
        task = result.get("id")
        if not isinstance(task, str) or not task.strip():
            raise VideoProviderError("视频提交结果待核对", submission_uncertain=True)
        return task.strip()

    async def query(self, external_task_id, *, refresh=False):
        from services.platform.images import media_url
        data = await self._request("GET", task_id=external_task_id)
        status = data.get("status")
        if status == "completed":
            metadata = data.get("metadata") or {}
            try:
                url = media_url(data.get("url") or data.get("video_url") or metadata.get("url"))
            except (ValueError, AttributeError):
                raise VideoProviderError("视频任务已完成但未返回有效成片地址") from None
            return self._build_result(TaskStatusEnum.completed, progress=100, url=url, duration=metadata.get("duration"))
        if status == "failed":
            return self._build_result(TaskStatusEnum.failed, error=data.get("error") or "视频生成失败")
        if status in {"queued", "in_progress"}:
            state = TaskStatusEnum.queued if status == "queued" else TaskStatusEnum.running
            return self._build_result(state, progress=data.get("progress") or 0)
        raise VideoProviderError("视频任务状态待核对")
