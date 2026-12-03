import json

import httpx
import pytest
from openai import APIStatusError

from auth.models import BalanceTransaction, PlatformCallReceipt
from services.platform.gemini_video import use_native_video
from test.test_sdk_contract import sdk_api


def messages():
    return [{"role": "user", "content": [
        {"type": "input_text", "text": "Describe the clip"},
        {"type": "input_file", "file_url": "https://cdn.example/a.mp4?signature=test"},
    ]}]


def chunk(text, reason=None):
    candidate = {"content": {"parts": [{"text": text}]}}
    if reason:
        candidate["finishReason"] = reason
    return {"responseId": "native-response", "candidates": [candidate], "usageMetadata": {
        "promptTokenCount": 20, "cachedContentTokenCount": 7, "candidatesTokenCount": 4, "thoughtsTokenCount": 2}}


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_video_responses_delivers_content_and_counts_final_usage_once(sdk_api, monkeypatch, stream):
    sdk, _, models = sdk_api
    model = models[0]
    model.processing_options = {"video_input_protocol": "gemini_native"}
    model.reasoning_effort = "high"
    await model.save()
    sent = []
    original = httpx.AsyncClient.__init__

    def dispatch(req):
        sent.append(req)
        assert req.url.path.endswith(":streamGenerateContent" if stream else ":generateContent")
        body = json.loads(req.content)
        assert body["systemInstruction"]["parts"] == [{"text": "Inspect both objects"}]
        assert body["contents"][0]["parts"][1] == {"fileData": {
            "mimeType": "video/mp4", "fileUri": messages()[0]["content"][1]["file_url"]}}
        assert body["generationConfig"] == {"responseMimeType": "application/json", "thinkingConfig": {"thinkingLevel": "HIGH"}}
        if stream:
            wire = "".join("data: " + json.dumps(c) + "\r\n\r\n" for c in [chunk("yellow"), chunk(" rectangle", "STOP")])
            return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=chunk("yellow rectangle", "STOP"))

    def init(client, *args, **kw):
        original(client, *args, **{**kw, "transport": httpx.MockTransport(dispatch)})
    monkeypatch.setattr(httpx.AsyncClient, "__init__", init)
    result = await sdk.responses.create(model=model.model, instructions="Inspect both objects", input=messages(),
                                        text={"format": {"type": "json_object"}}, stream=stream)
    if stream:
        events = [event async for event in result]
        assert events[0].type == "response.created"
        assert "".join(event.delta for event in events if event.type == "response.output_text.delta") == "yellow rectangle"
        result = events[-1].response
    assert result.status == "completed" and result.output_text == "yellow rectangle"
    assert result.usage.input_tokens == 20 and result.usage.output_tokens == 6
    receipt = await PlatformCallReceipt.get(provider_id="native-response")
    assert receipt.state == "completed" and receipt.usage["cache_read_tokens"] == 7
    assert await BalanceTransaction.filter(usage_record_id=receipt.usage_record_id, type="consume").count() == 1
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_video_transport_scope_and_unsupported_options(sdk_api):
    sdk, _, models = sdk_api
    model = models[0]
    assert not use_native_video(model, {"input": messages()})
    model.processing_options = {"video_input_protocol": "gemini_native"}
    await model.save()
    assert not use_native_video(model, {"input": "hello"})
    with pytest.raises(APIStatusError) as exc:
        await sdk.responses.create(model=model.model, input=messages(), tools=[{"type": "web_search"}])
    assert exc.value.status_code == 422
    assert (await PlatformCallReceipt.get()).state == "rejected"


def test_only_final_native_usage_is_billable_and_truncated_text_is_incomplete():
    from services.platform.gemini_video import VideoResult
    result = VideoResult("model", "request-id")
    result.read(chunk("part"))
    with pytest.raises(ValueError, match="Missing Gemini video result"):
        result.response(final=True)
    last = chunk(" two", "MAX_TOKENS")
    del last["usageMetadata"]
    result.read(last)
    final = result.response(final=True)
    assert final["usage"] is None
    assert final["status"] == "incomplete"
    assert final["output"][0]["content"][0]["text"] == "part two"


@pytest.mark.parametrize("sizes", [(12_700_000,), (6_400_000, 6_300_000)])
async def test_owned_clips_stream_as_bytes_in_order_and_settle_once(sdk_api, monkeypatch, tmp_path, sizes):
    import base64
    import time
    from uuid import uuid4
    from auth.models import StudioMediaLease, User
    from config import settings
    from services.platform import local_media
    from services.platform.temporary_media import REF

    sdk, _, (model, *_) = sdk_api
    owner = await User.get(username="sdk-client")
    model.processing_options = {"video_input_protocol": "gemini_native"}
    await model.save()
    monkeypatch.setattr(settings, "STUDIO_TEMP_PATH", str(tmp_path / "media"))
    monkeypatch.setattr(settings, "PUBLIC_API_BASE_URL", "https://cat.example")
    clips, parts = [], [{"type": "input_text", "text": "Compare in order"}]
    for i, size in enumerate(sizes):
        clip = bytes([65 + i]) * size
        key = f"{local_media.PREFIX}{owner.id}/{uuid4().hex}.mp4"
        lease = await StudioMediaLease.create(object_key=key, account_user_id=owner.id, bucket=local_media.LOCAL_BUCKET,
            region="disk", byte_length=size, expires_epoch=int(time.time()) + 120)
        path = local_media.path_for(key, lease.expires_epoch)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(clip)
        clips.append(clip)
        parts.append({"type": "input_file", "file_url": REF + key})

    sent = []
    original = httpx.AsyncClient.__init__
    def dispatch(req):
        assert req.method == "POST" and req.url.host == "vendor.example"
        assert len(req.content) == int(req.headers["content-length"])
        body = json.loads(req.content)
        media = body["contents"][0]["parts"][1:]
        assert len(media) == len(clips)
        for part, clip in zip(media, clips):
            assert set(part) == {"inlineData"} and part["inlineData"]["mimeType"] == "video/mp4"
            assert base64.b64decode(part["inlineData"]["data"], validate=True) == clip
        sent.append(True)
        events = [chunk("``"), chunk('`json\n{"clips":'), chunk(str(len(clips)) + '}\n`'), chunk("``", "STOP")]
        return httpx.Response(200, content="".join("data: " + json.dumps(e) + "\n\n" for e in events),
                              headers={"content-type": "text/event-stream"})
    def init(client, *args, **kw):
        original(client, *args, **{**kw, "transport": httpx.MockTransport(dispatch)})
    monkeypatch.setattr(httpx.AsyncClient, "__init__", init)
    stream = await sdk.responses.create(model=model.model, input=[{"role":"user","content":parts}],
                                        text={"format":{"type":"json_object"}}, stream=True)
    events = [event async for event in stream]
    terminal = events[-1].response
    assert terminal.status == "completed" and json.loads(terminal.output_text) == {"clips": len(clips)}
    assert "".join(e.delta for e in events if e.type == "response.output_text.delta") == terminal.output_text
    assert terminal.usage.input_tokens == 20 and terminal.usage.output_tokens == 6
    receipt = await PlatformCallReceipt.get()
    assert receipt.state == "completed" and sent == [True]
    assert await BalanceTransaction.filter(usage_record_id=receipt.usage_record_id, type="consume").count() == 1


@pytest.mark.parametrize("case,status", [("owner",404),("expired",404),("aggregate",413),("mismatch",422),("redirect",502)])
async def test_oss_clip_failures_never_submit_generation(sdk_api, monkeypatch, case, status):
    import time
    from uuid import uuid4
    from auth.models import StudioMediaLease, User
    from services.oss.temporary import TemporaryBucket
    from services.platform import temporary_media
    from services.platform.gemini_video import MAX_VIDEO_BYTES

    sdk, _, (model, *_) = sdk_api
    owner = await User.get(username="sdk-client")
    model.processing_options = {"video_input_protocol":"gemini_native"}
    await model.save()
    bucket = TemporaryBucket("clip-fixture", "cn-hangzhou", "fixture", "fixture")
    monkeypatch.setattr(temporary_media, "bucket_config", lambda: bucket)
    account = owner.id + (1 if case == "owner" else 0)
    key = f"{temporary_media.PREFIX}{account}/{uuid4().hex}.mp4"
    await StudioMediaLease.create(object_key=key, bucket=bucket.bucket, region=bucket.region, account_user_id=account,
        byte_length=(MAX_VIDEO_BYTES // 2 + 1 if case == "aggregate" else 5),
        expires_epoch=int(time.time()) + (-1 if case == "expired" else 120))
    original = httpx.AsyncClient.__init__
    seen = []
    def dispatch(req):
        assert req.method == "GET" and req.url.host == "clip-fixture.oss-cn-hangzhou.aliyuncs.com"
        assert "authorization" not in req.headers
        seen.append(True)
        return httpx.Response(302, headers={"location":"https://unexpected.invalid"}) if case == "redirect" else httpx.Response(200, content=b"123456")
    def init(client, *args, **kw):
        original(client, *args, **{**kw, "transport": httpx.MockTransport(dispatch)})
    monkeypatch.setattr(httpx.AsyncClient, "__init__", init)
    part = {"type":"input_file","file_url":temporary_media.REF + key}
    with pytest.raises(APIStatusError) as exc:
        await sdk.responses.create(model=model.model, input=[{"role":"user","content":[part,part]}], stream=True)
    assert exc.value.status_code == status
    assert len(seen) == int(case in ("mismatch","redirect"))
    if case in ("owner","expired"):
        assert not await PlatformCallReceipt.exists()
    else:
        receipt = await PlatformCallReceipt.get()
        assert receipt.state == "rejected" and receipt.usage_record_id is None
        assert exc.value.response.headers["x-cat-request-id"] == str(receipt.public_id)
