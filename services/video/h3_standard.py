"""MiniMax H3 standard channel, using the asynchronous Videos API."""
import asyncio
from contextlib import ExitStack
from decimal import Decimal, InvalidOperation
import json
import mimetypes
import re
import subprocess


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


class StandardH3Generator(UnifiedVideoGenerator):
    async def submit(self, prompt, duration=4, aspect_ratio="16:9", **kwargs):
        from services.platform import local_media
        from services.platform.images import media_url
        mode = kwargs.get("generation_mode", "reference")
        selection = validate_selection("minimax_h3", api_protocol="h3_standard", generation_mode=mode,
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
        # The SDK sends leases or HTTPS URLs. For object storage, send only the signed URL,
        # even for large assets. The provider reads the original bytes and validates audio duration.
        leases = kwargs.get("media_leases") or {}
        local_files = []
        payload = fields.copy()
        total = 0
        audio_duration = Decimal(0)
        for field, url in media:
            try:
                media_url(url)
            except ValueError:
                raise VideoProviderError("请上传素材并使用 HTTPS 地址") from None
            if field in {"images", "audios"}:
                payload.setdefault(field, []).append(url)
            else:
                payload[field] = url
            lease = leases.get(url)
            if lease is None:
                continue
            audio = field == "audios"
            mime = mimetypes.guess_type(lease.object_key)[0] or ""
            allowed = mime.startswith("audio/") if audio else mime in {"image/png", "image/jpeg", "image/webp"}
            if not allowed:
                raise VideoProviderError("参考素材格式与类型不符")
            total += lease.byte_length
            limit = 50_000_000 if audio else 99_999_999
            if not 0 < lease.byte_length <= limit or total > REQUEST_LIMIT:
                raise VideoProviderError("参考素材超过大小限制")
            if lease.bucket == local_media.LOCAL_BUCKET:
                path = local_media.path_for(lease.object_key, lease.expires_epoch)
                if audio:
                    audio_duration += await asyncio.to_thread(audio_seconds, path)
                    if audio_duration > 15:
                        raise VideoProviderError("参考音频总时长不能超过 15 秒")
                local_files.append((field, mime, path, lease.byte_length))

        if total > JSON_LIMIT and len(local_files) == len(media):
            # Local-storage installations already hold these bytes. Stream the files once,
            # without a loopback download, Base64 expansion or changes to reference order.
            with ExitStack() as stack:
                files = []
                for field, mime, path, expected_size in local_files:
                    stream = stack.enter_context(path.open("rb"))
                    if stream.seek(0, 2) != expected_size:
                        raise VideoProviderError("参考素材大小与上传记录不符")
                    stream.seek(0)
                    files.append((field, (path.name, stream, mime)))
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
            return self._build_result(TaskStatusEnum.completed, progress=100, url=url, duration=metadata.get("duration") if isinstance(metadata, dict) and type(metadata.get("duration")) in (int,float) else None)
        if status == "failed":
            return self._build_result(TaskStatusEnum.failed, error="视频生成失败，请凭平台请求编号查询")
        if status in {"queued", "in_progress"}:
            state = TaskStatusEnum.queued if status == "queued" else TaskStatusEnum.running
            return self._build_result(state, progress=data["progress"] if type(data.get("progress")) is int and 0 <= data["progress"] <= 100 else 0)
        raise VideoProviderError("视频任务状态待核对")
