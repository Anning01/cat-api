import json
from decimal import Decimal
from urllib.parse import urlsplit

import httpx
import pytest
from openai import APIStatusError

from auth.models import PlatformCallReceipt
from models.usage_record import ModelUsageRecord
from services.billing.catalog import VIDEO_PRICING
from services.platform.catalog import model_catalog
from services.platform.model_aliases import ensure_model_alias
from services.video.sd25 import PRESETS
from test.test_sdk_contract import sdk_api


@pytest.mark.parametrize("kind,tier,seconds,price", [
    ("jm_sd_25", "720p", 4, "1.40"), ("jm_sd_25", "1080p", 4, "3.20"), ("jm_sd_25", "4k", 4, "6"),
    ("jm_sd_25_flash", "480p", 4, "0.68"), ("jm_sd_25_flash", "720p", 4, "1"),
    ("sd25_full", "720p", 5, "3"),
])
async def test_sd25_public_lifecycle(sdk_api, monkeypatch, kind, tier, seconds, price):
    sdk, _, (_, _, channel) = sdk_api
    preset = PRESETS[kind]
    channel.model, channel.name = preset["model"], "private channel description"
    channel.video_model_type, channel.api_protocol = kind, preset["protocol"]
    channel.pricing = VIDEO_PRICING[kind]
    await channel.save()
    alias = await ensure_model_alias(channel)
    flat = kind == "sd25_full"
    first, last = "https://refs.example/one.jpg", "https://refs.example/two.jpg"
    refs = ([{"type": "audio", "url": "https://refs.example/a.mp3"}] if flat else [
        {"type": "image", "role": "first_frame", "url": first}, {"type": "image", "role": "last_frame", "url": last}])
    path = "/v1/videos/generations" if flat else "/v1/video/generations"
    posts = []
    async def dispatch(req):
        if req.url.host == "cdn.example":
            assert "Authorization" not in req.headers and "cookie" not in req.headers
            return httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})
        assert req.url.host == "vendor.example"
        assert req.headers["Authorization"] == "Bearer upstream-fixture"
        if req.method == "POST":
            assert req.url.path == path
            data = json.loads(req.content)
            assert data["model"] == (preset["model"] if flat else f'{preset["model"]}-{tier}')
            assert data["duration"] == seconds
            if flat:
                assert req.headers["Idempotency-Key"]
                assert data["prompt"] == "音频1" and data["audio"] == [refs[0]["url"]]
            else:
                assert data["start_frame"] == [first] and data["end_frame"] == [last]
                assert data["generate_audio"] and data["ratio"] == "16:9"
            posts.append(data)
            return httpx.Response(202, json={("id" if flat else "task_id"): "private-task", "status": "queued"})
        if req.url.path == "/protected/movie":
            return httpx.Response(302, headers={"Location": "https://cdn.example/movie?private=one"})
        assert req.url.path == ("/v1/videos/private-task" if flat else path + "/private-task")
        return httpx.Response(200, json={"status": "succeeded", "download_url": "/protected/movie",
            "result_url": "https://cdn.example/movie?private=one"})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **opts: original(**opts, transport=httpx.MockTransport(dispatch)))
    async def destination(url):
        return url, {}, {}
    monkeypatch.setattr("services.platform.video_downloads.public_destination", destination)
    extra = {"references": refs, "resolution": tier, "aspect_ratio": "16:9"}
    if tier == "4k":
        extra = {"references": refs, "size": "3840x2160"}
    opts = dict(model=alias, prompt="@音频1", extra_body=extra, extra_headers={"Idempotency-Key": "one"})
    job = await sdk.videos.create(**opts)
    complete = await sdk.videos.retrieve(job.id)
    assert complete.status == "completed" and complete.seconds == str(seconds)
    link = complete.metadata["url"]
    assert urlsplit(link).netloc == "platform.example"
    replay = await sdk.videos.create(**opts)
    assert replay.id == job.id and urlsplit(replay.metadata["url"]).netloc == "platform.example"
    assert len(posts) == 1
    assert (await sdk._client.get(link)).content == b"mp4"
    assert (await sdk._client.get(link.replace("sig=", "sig=0"))).status_code in (403, 422)
    record = await ModelUsageRecord.get()
    assert record.cost == Decimal(price) and record.model == alias
    surfaces = str([await model_catalog(), job.to_dict(), complete.to_dict(), replay.to_dict(), record.model_name,
                    (await sdk.models.list()).to_dict()])
    for secret in ("catcode", "quetoken", "O-sd2.5", "vendor.example", "cdn.example", "private channel", "private-task", "upstream-fixture"):
        assert secret not in surfaces


@pytest.mark.parametrize("status,expected", [(400, "rejected"), (503, "review")])
async def test_errors_hide_private_response(sdk_api, monkeypatch, status, expected):
    sdk, _, (_, _, channel) = sdk_api
    channel.video_model_type, channel.api_protocol = "sd25_full", "sd25_flat"
    channel.pricing = VIDEO_PRICING["sd25_full"]
    await channel.save()
    original = httpx.AsyncClient
    response = httpx.Response(status, json={"error": {"message": "vendor.example upstream-fixture"}})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(**kw, transport=httpx.MockTransport(lambda _: response)))
    with pytest.raises(APIStatusError) as exc:
        await sdk.videos.create(model=f"nv-{channel.id}", prompt="pan")
    receipt = await PlatformCallReceipt.get()
    assert receipt.state == expected
    assert "vendor.example" not in str(exc.value) and "upstream-fixture" not in str(exc.value)
    assert not await ModelUsageRecord.all().exists()


async def test_reference_seconds_measured_and_rounded_once(monkeypatch):
    from types import SimpleNamespace
    from services.video import sd25_references
    from services.video.capabilities import capabilities_for
    from services.platform.videos import measured, video_cost
    measured_streams = []
    async def download(client, url, path, limit):
        path.write_bytes(b"clip")
    def probe(path):
        measured_streams.append(path.read_bytes())
        return Decimal("2.25")
    monkeypatch.setattr(sd25_references, "download", download)
    monkeypatch.setattr(sd25_references, "duration", probe)
    client = httpx.AsyncClient
    def upload(req):
        assert req.url.path == "/v1/assets/uploads" and b"clip" in req.content
        return httpx.Response(200, json={"url": "https://cdn.example/uploaded"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(upload)))
    uploaded, seconds = await sd25_references.prepare_metered_videos(["a", "b"],
        SimpleNamespace(base_url="https://video.example/v1", api_key="fixture"), capabilities_for("jm_sd_25"))
    assert len(uploaded) == len(measured_streams) == 2 and seconds == 4.5
    pricing = VIDEO_PRICING["jm_sd_25"]
    usage = measured({"duration": 4, "resolution": "720p", "has_video_reference": True, "input_image_count": 0,
                      "measured_reference_seconds": seconds}, {}, pricing)
    assert video_cost(usage, pricing) == Decimal("3.15")
