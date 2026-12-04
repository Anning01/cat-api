import json
from decimal import Decimal

import pytest
from openai import APIStatusError

from auth.models import PlatformCallReceipt
from controllers.config import ai_model_config_controller
from schemas.config import AiModelConfigCreate
from test.test_sdk_contract import sdk_api


@pytest.fixture
async def model():
    return await ai_model_config_controller.create(AiModelConfigCreate(
        name="WeNew H3", api_protocol="wenew", model="h3_video", video_model_type="minimax_h3",
        base_url="https://vendor.example/v1", api_key="upstream-fixture", task_type=4, task_types=[4],
        is_active=True, concurrency=2, pricing={"type":"video","billing_unit":"second","prices":{"768p":0.04,"1080p":0.05}},
    ), scope="official")


async def test_catalog_submit_replay_and_settle(sdk_api, model):
    sdk, state, _ = sdk_api
    alias = "minimax-h3-standard"
    row = next(r for r in (await sdk.models.list()).data if r.id == alias)
    assert "wenew" not in row.model_dump_json().lower()
    caps = row.model_extra["video_capabilities"]
    assert caps["resolutions"] == ["768p", "1080p"] and caps["duration_max_by_resolution"] == {"1080p":15}
    for invalid in ({"resolution":"1080p", "duration":16}, {"references":[{"type":"audio","url":"https://cdn.example/a.wav"}]}):
        with pytest.raises(APIStatusError):
            await sdk.videos.create(model=alias, prompt="pan", extra_body=invalid)
    assert not state.seen
    options = dict(model=alias, prompt="pan", seconds="30", extra_headers={"Idempotency-Key":"one-order"})
    task = await sdk.videos.create(**options)
    assert (await sdk.videos.create(**options)).id == task.id
    assert len(state.seen) == 1
    body = json.loads(state.seen[0].content)
    assert body == {"model":"h3_video","prompt":"pan","duration":30,"aspect_ratio":"16:9",
                    "resolution":"768p","client_task_id":task.id}
    receipt = await PlatformCallReceipt.get(public_id=task.id)
    assert receipt.video_hold == Decimal("1.20")
    state.failure = (200, b'{"status":"completed","video_url":"https://cdn.example/out.mp4"}', {})
    assert (await sdk.videos.retrieve(task.id)).status == "completed"
    assert state.seen[-1].url.path == "/v1/videos/provider-video"
    result = (await sdk._client.get(f"https://platform.example/v1/requests/{task.id}", headers=sdk.auth_headers)).json()
    assert result["settlement"]["amount"] == "1.200000"


@pytest.mark.parametrize("mode", ["reference", "keyframes"])
async def test_large_files_and_multipart_overhead(sdk_api, model, monkeypatch, mode):
    from services.video import wenew
    sdk, state, _ = sdk_api
    async def download(client, url, path, limit, *, label):
        content = url.rsplit("/", 1)[-1].encode() * (7 * 1024**2)
        assert len(content) <= limit
        path.write_bytes(content)
        return "image/png"
    monkeypatch.setattr("services.video.sd25_references.download", download)
    roles = ["reference", "reference"] if mode == "reference" else ["first_frame","last_frame"]
    refs = [{"type":"image", "role":role, "url":"https://cdn.example/"+letter} for role, letter in zip(roles, "AB")]
    options = dict(model=model.public_alias, prompt="@image1", extra_body={"references":refs})
    await sdk.videos.create(**options)
    wire = state.seen[-1]
    assert wire.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert wire.content.index(b"A"*100) < wire.content.index(b"B"*100)
    assert b"<Picture 1>" in wire.content
    assert wire.content.count(b'name="images"; filename=') == (2 if mode=="reference" else 0)
    if mode=="keyframes":
        assert b'name="first_frame"; filename=' in wire.content and b'name="last_frame"; filename=' in wire.content
    monkeypatch.setattr(wenew, "REQUEST_LIMIT", 14 * 1024**2)
    with pytest.raises(APIStatusError) as exc:
        await sdk.videos.create(**options)
    assert "MiB" in str(exc.value) and len(state.seen) == 1


async def test_audio_total_and_small_json_inputs(sdk_api, model, monkeypatch):
    import wave
    sdk, state, _ = sdk_api
    async def download(client, url, path, limit, *, label):
        if url.endswith(".png"):
            path.write_bytes(b"tiny")
            return "image/png"
        with wave.open(str(path), "wb") as output:
            output.setparams((1, 1, 8000, 0, "NONE", "NONE"))
            output.writeframes(bytes(8 * 8000))
        return "audio/wav"
    monkeypatch.setattr("services.video.sd25_references.download", download)
    refs = [{"type":"image", "url":"https://cdn.example/i.png"}, {"type":"audio", "url":"https://cdn.example/a.wav"}]
    options = dict(model=model.public_alias, prompt="@image1 @audio1", extra_body={"references":refs,"resolution":"1080p","duration":15})
    task = await sdk.videos.create(**options)
    body = json.loads(state.seen[-1].content)
    assert body["images"] == ["data:image/png;base64,dGlueQ=="]
    assert body["audios"][0].startswith("data:audio/wav;base64,") and body["prompt"] == "<Picture 1> <Audio 1>"
    assert (await PlatformCallReceipt.get(public_id=task.id)).video_hold == Decimal("0.75")
    refs.append({"type":"audio", "url":"https://cdn.example/b.wav"})
    with pytest.raises(APIStatusError) as exc:
        await sdk.videos.create(**options)
    assert "15 秒" in str(exc.value) and len(state.seen) == 1
