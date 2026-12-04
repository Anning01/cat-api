"""Measure the exact MP4 sent for a metered reference-video order."""
import asyncio
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import httpx

from services.platform.video_downloads import public_destination
from services.video.base import VideoProviderError


def duration(path):
    try:
        result = subprocess.run([
            "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
            "-select_streams", "v:0", "-show_entries", "stream=codec_type:format=duration",
            "-of", "json", str(path),
        ], capture_output=True, check=True, timeout=20)
        data = json.loads(result.stdout)
        seconds = Decimal(data["format"]["duration"])
        if data.get("streams") and seconds.is_finite() and seconds > 0:
            return seconds
    except (subprocess.SubprocessError, OSError, KeyError, ValueError, InvalidOperation):
        pass
    raise VideoProviderError("无法读取参考 MP4 视频时长")


async def download(client, url, path, limit, *, label="参考视频"):
    for _ in range(4):
        destination, headers, extensions = await public_destination(url)
        async with client.stream("GET", destination, headers=headers, extensions=extensions) as response:
            if response.is_redirect:
                url = str(httpx.URL(url).join(response.headers["location"]))
                continue
            if response.status_code != 200:
                break
            size = 0
            with path.open("wb") as stream:
                async for chunk in response.aiter_bytes(65536):
                    size += len(chunk)
                    if size > limit:
                        raise VideoProviderError(f"单个{label}超过大小限制")
                    stream.write(chunk)
            return response.headers.get("content-type", "").split(";")[0].lower()
    raise VideoProviderError(f"无法读取{label}")


async def prepare_metered_videos(urls, config, caps):
    from services.oss.temporary import suppress_signed_queries
    suppress_signed_queries()
    prepared = []
    total = Decimal(0)
    upload_url = config.base_url.rstrip("/").removesuffix("/v1") + "/v1/assets/uploads"
    try:
        async with asyncio.timeout(180), httpx.AsyncClient(timeout=45, trust_env=False) as client:
            with TemporaryDirectory() as tmp:
                path = Path(tmp) / "reference.mp4"
                for url in urls:
                    await download(client, url, path, caps.reference_video_max_size_mb * 1024**2)
                    seconds = await asyncio.to_thread(duration, path)
                    total += seconds
                    if seconds < caps.reference_media_duration_min or total > caps.reference_video_total_duration_max:
                        raise VideoProviderError("参考视频时长超出模型限制")
                    # Upload the measured bytes so a mutable input URL cannot change the bill.
                    with path.open("rb") as source:
                        response = await client.post(upload_url, headers={"Authorization": "Bearer " + config.api_key},
                            files={"file": ("reference.mp4", source, "video/mp4")})
                    response.raise_for_status()
                    from services.platform.images import media_url
                    prepared.append(media_url(response.json()["url"]))
    except (httpx.HTTPError, TimeoutError, OSError, ValueError, KeyError, TypeError):
        raise VideoProviderError("无法准备参考视频") from None
    return prepared, float(total)
