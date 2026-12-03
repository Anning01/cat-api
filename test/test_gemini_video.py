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
