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
        name="MiniMax H3 标准渠道", api_protocol="h3_standard", model="private-model", video_model_type="minimax_h3",
        base_url="https://vendor.example/v1", api_key="upstream-fixture", task_type=4, task_types=[4],
        is_active=True, concurrency=2, pricing={"type":"video","billing_unit":"second","prices":{"768p":0.04,"1080p":0.05}},
    ), scope="official")


async def test_catalog_submit_replay_and_settle(sdk_api, model):
    sdk, state, _ = sdk_api
    alias = "minimax-h3-standard"
    row = next(r for r in (await sdk.models.list()).data if r.id == alias)
    assert "private-model" not in row.model_dump_json()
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
    assert body == {"model":"private-model","prompt":"pan","duration":30,"aspect_ratio":"16:9",
                    "resolution":"768p","client_task_id":task.id}
    receipt = await PlatformCallReceipt.get(public_id=task.id)
    assert receipt.video_hold == Decimal("1.20")
    state.failure = (200, b'{"status":"completed","video_url":"https://cdn.example/out.mp4"}', {})
    assert (await sdk.videos.retrieve(task.id)).status == "completed"
    assert state.seen[-1].url.path == "/v1/videos/provider-video"
    result = (await sdk._client.get(f"https://platform.example/v1/requests/{task.id}", headers=sdk.auth_headers)).json()
    assert result["settlement"]["amount"] == "1.200000"


@pytest.mark.parametrize("mode", ["reference", "keyframes"])
async def test_local_large_files_and_multipart_overhead(sdk_api, model, monkeypatch, tmp_path, mode):
    from auth.models import User
    from config import settings
    from services.platform import local_media, temporary_media
    from services.video import h3_standard
    sdk, state, _ = sdk_api
    monkeypatch.setattr(settings, "OSS_PROVIDER", "local")
    monkeypatch.setattr(settings, "PUBLIC_API_BASE_URL", "https://platform.example")
    monkeypatch.setattr(local_media, "directory", lambda: tmp_path)
    user = await User.get(username="sdk-client")
    roles = ["reference", "reference"] if mode == "reference" else ["first_frame","last_frame"]
    refs = []
    size = 9 * 1024**2
    for letter, role in zip("AB", roles):
        lease, _, _ = await temporary_media.reserve(user.id, temporary_media.UploadSpec(
            byte_length=size, content_md5="AAAAAAAAAAAAAAAAAAAAAA==", content_type="image/png"))
        path = local_media.path_for(lease.object_key, lease.expires_epoch)
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(letter.encode() * size)
        refs.append({"type":"image","role":role,"url":temporary_media.REF + lease.object_key})
    options = dict(model=model.public_alias, prompt="@image1", extra_body={"references":refs})
    await sdk.videos.create(**options)
    wire = state.seen[-1]
    assert wire.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert wire.content.index(b"A"*100) < wire.content.index(b"B"*100)
    assert b"<Picture 1>" in wire.content
    assert wire.content.count(b'name="images"; filename=') == (2 if mode=="reference" else 0)
    if mode=="keyframes":
        assert b'name="first_frame"; filename=' in wire.content and b'name="last_frame"; filename=' in wire.content
    monkeypatch.setattr(h3_standard, "REQUEST_LIMIT", 2 * size)
    with pytest.raises(APIStatusError) as exc:
        await sdk.videos.create(**options)
    assert "MiB" in str(exc.value) and len(state.seen) == 1


async def test_large_oss_upload_is_url_only(sdk_api, model, monkeypatch):
    from config import settings
    from services.oss.temporary import TemporaryBucket
    sdk, state, _ = sdk_api
    monkeypatch.setattr(settings, "OSS_PROVIDER", "aliyun")
    monkeypatch.setattr("services.platform.temporary_media.bucket_config",
                        lambda: TemporaryBucket("example", "cn-hangzhou", "test-access", "test-key"))
    ticket = await sdk._client.post("https://platform.example/v1/media/uploads", headers=sdk.auth_headers,
        json={"byte_length":21*1024**2, "content_type":"image/png","content_md5":"AAAAAAAAAAAAAAAAAAAAAA=="})
    assert ticket.status_code == 200
    assert ".aliyuncs.com/" in ticket.json()["upload_url"]
    refs = [{"type":"image","url":ticket.json()["media_ref"]},{"type":"audio","url":"https://cdn.example/a.wav"}]
    task = await sdk.videos.create(model=model.public_alias, prompt="@image1 @audio1",
        extra_body={"references":refs,"resolution":"1080p","duration":15})
    assert len(state.seen) == 1 and len(state.seen[0].content) < 2048
    body = json.loads(state.seen[0].content)
    assert body["images"][0].startswith("https://example.oss-cn-hangzhou.aliyuncs.com/")
    assert body["audios"] == ["https://cdn.example/a.wav"] and body["prompt"] == "<Picture 1> <Audio 1>"
    assert (await PlatformCallReceipt.get(public_id=task.id)).video_hold == Decimal("0.75")
    with pytest.raises(APIStatusError):
        await sdk.videos.create(model=model.public_alias, prompt="pan",extra_body={
            "references":[{"type":"image","url":"data:image/png;base64,AA=="}]})
    assert len(state.seen) == 1


async def test_private_channel_responses_and_legacy_storage(sdk_api, model, monkeypatch):
    from api.config import _mask_official_key
    from auth.deps import AuthContext
    from config import settings
    from models.config import AiModelConfig
    from schemas.config import AiModelConfigOut
    from services.platform.catalog import model_catalog
    from services.platform.videos import digest, route_hash
    from tortoise import Tortoise
    sdk, state, _ = sdk_api
    monkeypatch.setattr(settings, "H3_STORAGE_PROTOCOL", "private-route")
    await AiModelConfig.filter(id=model.id).update(api_protocol="h3_standard")
    db = Tortoise.get_connection("default")
    _, raw = await db.execute_query("SELECT api_protocol FROM ai_model_configs WHERE id=?", [model.id])
    assert raw[0]["api_protocol"] == "private-route"
    stored = await AiModelConfig.get(id=model.id)
    assert stored.api_protocol == "h3_standard"
    assert route_hash(stored) == digest([model.base_url,"private-route",model.model,model.video_model_type])
    assert await AiModelConfig.filter(api_protocol="h3_standard", id=model.id).exists()
    row = next(x for x in await model_catalog() if x["id"] == f"nv-{model.id}")
    assert row["video_capabilities"]["resolutions"] == ["768p","1080p"]
    admin = _mask_official_key(AiModelConfigOut.model_validate(stored), AuthContext(user=None))
    assert admin.api_protocol == "h3_standard" and not any((admin.api_key,admin.base_url,admin.model))
    with pytest.raises(APIStatusError) as guessed:
        await sdk.videos.create(model="private-model",prompt="pan")
    assert guessed.value.status_code == 404 and not state.seen
    state.failure = (401,b'{"error":{"message":"private-route auth failed"}}',{"x-route":"private-route","x-request-id":"private-trace"})
    with pytest.raises(APIStatusError) as upstream:
        await sdk.videos.create(model=model.public_alias,prompt="pan")
    assert upstream.value.status_code == 401 and "private" not in str(upstream.value)
    headers = upstream.value.response.headers
    assert headers["x-request-id"] == headers["x-cat-request-id"] and "x-route" not in headers
    state.failure = None
    task = await sdk.videos.create(model=model.public_alias, prompt="pan")
    state.failure = (200,b'{"status":"completed","url":"https://private.example/file?signature=x"}',{})
    result = await sdk.videos.retrieve(task.id)
    assert result.model_extra["metadata"]["url"].startswith("https://platform.example/v1/videos/"+task.id+"/file?")
    assert "private.example" not in result.model_dump_json()
