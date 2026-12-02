"""Server-side routes for the three public SD 2.5 video variants."""
import re
from urllib.parse import quote

import httpx

from services.platform.images import media_url
from services.video.base import BaseVideoGenerator, VideoProviderError
from utils.enums import TaskStatusEnum

# Served only by the administrator configuration endpoint.
PRESETS = {
    "jm_sd_25": {"baseUrl": "https://relay.quetoken.top/v1", "model": "jm-sd-2.5", "protocol": "sd25_metered"},
    "jm_sd_25_flash": {"baseUrl": "https://relay.quetoken.top/v1", "model": "jm-sd-2.5-flash", "protocol": "sd25_metered"},
    "sd25_full": {"baseUrl": "https://video.catcode.top/v1", "model": "O-sd2.5-满血全参特价", "protocol": "sd25_flat"},
}


class SD25Generator(BaseVideoGenerator):
    @property
    def flat(self):
        return self.config.api_protocol == "sd25_flat"

    async def _request(self, method, path, **options):
        submitting = method == "POST"
        root = self.config.base_url.rstrip("/").removesuffix("/v1") + "/v1"
        headers = {"Authorization": "Bearer " + self.config.api_key, **options.pop("headers", {})}
        try:
            async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
                response = await client.request(method, root + path, headers=headers, **options)
        except httpx.HTTPError as exc:
            unsent = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
            raise VideoProviderError("视频服务连接失败", submission_uncertain=submitting and not unsent) from None
        if not response.is_success:
            uncertain = submitting and (response.status_code >= 500 or response.status_code == 408)
            raise VideoProviderError("视频服务暂不可用" if uncertain else "视频请求未获受理", submission_uncertain=uncertain)
        try:
            data = response.json()
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
        raise VideoProviderError("视频服务回执无效", submission_uncertain=submitting)

    async def submit(self, prompt, negative_prompt="", subjects=None, duration=5, aspect_ratio="16:9", **kwargs):
        aliases = {"图": "image", "图片": "image", "视频": "video", "音频": "audio"}
        prompt = re.sub(r"\[(图片|图|视频|音频)(\d+)\]|@\{?(图片|图|视频|音频)(\d+)\}?",
                        lambda m: f"@{aliases[m[1] or m[3]]}{m[2] or m[4]}", prompt)
        resolution = kwargs["resolution"]
        payload = {"model": self.config.model, "prompt": prompt, "duration": duration}
        if self.flat:
            labels = {"image": "图片", "video": "视频", "audio": "音频"}
            payload.update(prompt=re.sub(r"@(image|video|audio)(\d+)", lambda m: labels[m[1]] + m[2], prompt),
                           resolution=resolution, aspect_ratio=aspect_ratio)
            fields = {"reference_images": "images", "reference_videos": "videos", "reference_audios": "audio"}
            path, key = "/videos/generations", "id"
            headers = {"Idempotency-Key": str(kwargs["platform_request_key"])}
        else:
            payload.update(model=f"{self.config.model}-{resolution}", ratio=aspect_ratio,
                           generate_audio=kwargs.get("generate_audio") is not False)
            fields = {"reference_images": "images", "reference_videos": "reference_videos",
                      "reference_audios": "reference_audios"}
            for argument, field in (("first_frame_url", "start_frame"), ("last_frame_url", "end_frame")):
                if kwargs.get(argument):
                    payload[field] = [kwargs[argument]]
            path, key, headers = "/video/generations", "task_id", {}
        for argument, field in fields.items():
            if kwargs.get(argument):
                payload[field] = kwargs[argument]
        data = await self._request("POST", path, headers=headers, json=payload)
        identifier = data.get(key)
        if not isinstance(identifier, str) or not identifier.strip():
            raise VideoProviderError("视频服务缺少任务编号", submission_uncertain=True)
        return identifier.strip()

    async def query(self, external_task_id):
        path = "/videos/" if self.flat else "/video/generations/"
        data = await self._request("GET", path + quote(external_task_id, safe=""))
        status = data.get("status")
        if status == "succeeded":
            source = data.get("download_url") if self.flat else data.get("result_url") or data.get("url")
            protected = self.flat and isinstance(source, str) and source.startswith("/")
            if protected:
                if source.startswith("//") or "\\" in source or "#" in source:
                    raise VideoProviderError("成片地址无效")
                origin = httpx.URL(self.config.base_url)
                source = str(origin.copy_with(path="/", query=None, fragment=None).join(source))
                if httpx.URL(source).netloc != origin.netloc:
                    raise VideoProviderError("成片地址无效")
            try:
                url = media_url(source)
            except ValueError:
                raise VideoProviderError("成片地址无效") from None
            return self._build_result(TaskStatusEnum.completed, progress=100, url=url, authenticated_download=protected)
        if status in ("failed", "cancelled"):
            return self._build_result(TaskStatusEnum.failed, error={"message": "视频生成失败"})
        states = {"queued": TaskStatusEnum.queued, "processing": TaskStatusEnum.running}
        if self.flat:
            states.update(created=TaskStatusEnum.queued, submitting=TaskStatusEnum.running)
        if status not in states:
            raise VideoProviderError("视频任务状态无效")
        progress = data.get("progress")
        return self._build_result(states[status], progress=progress if type(progress) is int and 0 <= progress <= 100 else 0)
