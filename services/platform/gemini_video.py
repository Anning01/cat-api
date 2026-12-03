"""Responses video analysis on an explicitly configured Gemini native upstream."""
import json
import mimetypes
import time
from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException
from openai import APIStatusError


def media_part(part):
    kind = part.get("type")
    field = {"input_file": "file_url", "input_video": "video_url", "input_image": "image_url"}.get(kind)
    url = part.get(field) if field else None
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    mime = mimetypes.guess_type(urlsplit(url).path)[0]
    if not mime and kind == "input_video":
        mime = "video/mp4"
    return {"fileUri": url, "mimeType": mime} if mime else None


def use_native_video(config, params):
    if (config.processing_options or {}).get("video_input_protocol") != "gemini_native":
        return False
    messages = params.get("input")
    if not isinstance(messages, list):
        return False
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            for part in content:
                media = media_part(part) if isinstance(part, dict) else None
                if media and media["mimeType"].startswith("video/"):
                    return True
    return False


def native_request(params):
    allowed = {"model", "instructions", "input", "stream", "text", "reasoning", "max_output_tokens",
               "temperature", "top_p", "store"}
    if params.keys() - allowed or params.get("store"):
        raise HTTPException(422, "当前 Gemini 视频分析请求包含未支持的 Responses 参数")
    contents = []
    system = [{"text": params["instructions"]}] if params.get("instructions") else []
    for message in params["input"]:
        if not isinstance(message, dict) or message.get("type", "message") != "message":
            raise HTTPException(422, "Gemini 视频分析需要消息输入")
        role, content = message.get("role"), message.get("content")
        if isinstance(content, str):
            content = [{"type": "input_text", "text": content}]
        if role not in {"user", "assistant", "developer", "system"} or not isinstance(content, list):
            raise HTTPException(422, "Gemini 视频分析消息无效")
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in {"input_text", "output_text", "text"} and isinstance(part.get("text"), str):
                parts.append({"text": part["text"]})
            elif isinstance(part, dict) and (media := media_part(part)):
                parts.append({"fileData": media})
            else:
                raise HTTPException(422, "Gemini 视频分析需要文字或可识别类型的 HTTPS 媒体引用")
        if role in {"developer", "system"}:
            system.extend(parts)
        else:
            contents.append({"role": "model" if role == "assistant" else "user", "parts": parts})
    generation = {dst: params[src] for src, dst in (("max_output_tokens", "maxOutputTokens"),
                  ("temperature", "temperature"), ("top_p", "topP")) if src in params}
    fmt = (params.get("text") or {}).get("format") or {}
    if not isinstance(fmt, dict):
        raise HTTPException(422, "视频分析输出格式无效")
    if fmt.get("type") in {"json_schema", "json_object"}:
        generation["responseMimeType"] = "application/json"
        if fmt["type"] == "json_schema":
            if not isinstance(fmt.get("schema"), dict):
                raise HTTPException(422, "视频分析需要有效的 JSON Schema")
            generation["responseJsonSchema"] = fmt["schema"]
    elif fmt.get("type") not in (None, "text"):
        raise HTTPException(422, "不支持的视频分析输出格式")
    effort = (params.get("reasoning") or {}).get("effort")
    if effort and not isinstance(effort, str):
        raise HTTPException(422, "视频分析推理强度无效")
    if effort:
        generation["thinkingConfig"] = {"thinkingLevel": ("minimal" if effort == "none" else effort).upper()}
    body = {"contents": contents, "generationConfig": generation}
    if system:
        body["systemInstruction"] = {"parts": system}
    return body


def usage(raw):
    if not isinstance(raw, dict):
        return None
    prompt = raw.get("promptTokenCount")
    answer = raw.get("candidatesTokenCount")
    thinking = raw.get("thoughtsTokenCount", 0)
    if any(type(count) is not int or count < 0 for count in (prompt, answer, thinking)):
        return None
    return {"input_tokens": prompt, "output_tokens": answer + thinking, "total_tokens": prompt + answer + thinking,
            "input_tokens_details": {"cached_tokens": raw.get("cachedContentTokenCount", 0)},
            "output_tokens_details": {"reasoning_tokens": thinking}}


class VideoResult:
    def __init__(self, model, request_id):
        self.model = model
        self.id = str(request_id)
        self.item_id = "msg_" + self.id
        self.created = int(time.time())
        self.text = []
        self.reason = None
        self.usage = None
        self.sequence = 0

    def read(self, chunk):
        if chunk.get("error") or (chunk.get("promptFeedback") or {}).get("blockReason"):
            raise ValueError("Gemini video request failed")
        if chunk.get("responseId"):
            self.id = chunk["responseId"]
        candidates = chunk.get("candidates") or []
        candidate = candidates[0] if candidates else {}
        delta = "".join(p.get("text", "") for p in candidate.get("content", {}).get("parts", []) if not p.get("thought"))
        if delta:
            self.text.append(delta)
        if reason := candidate.get("finishReason"):
            if reason not in {"STOP", "MAX_TOKENS"}:
                raise ValueError("Gemini video generation did not complete")
            self.reason = reason
        if self.reason and (reason or chunk.get("usageMetadata")):
            self.usage = usage(chunk.get("usageMetadata"))
        return delta

    def part(self, text):
        return {"type": "output_text", "text": text, "annotations": []}

    def item(self, status, content):
        return {"id": self.item_id, "type": "message", "role": "assistant", "status": status, "content": content}

    def response(self, *, final):
        status, output = "in_progress", []
        if final:
            if not self.reason or (not self.text and self.reason == "STOP"):
                raise ValueError("Missing Gemini video result")
            status = "completed" if self.reason == "STOP" else "incomplete"
            output = [self.item(status, [self.part("".join(self.text))])]
        return {"object": "response", "id": self.id, "model": self.model, "created_at": self.created,
                "status": status, "output": output, "error": None, "usage": self.usage if final else None,
                "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None}

    def event(self, kind, **fields):
        data = {"type": kind, "sequence_number": self.sequence, **fields}
        self.sequence += 1
        return ("event: " + kind + "\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode()

    async def events(self, source):
        where = {"output_index": 0, "content_index": 0, "item_id": self.item_id}
        lines = []
        async for line in source.aiter_lines():
            if line.startswith("data:"):
                lines.append(line[5:].lstrip())
            if line or not lines:
                continue
            payload = "\n".join(lines)
            lines.clear()
            if payload == "[DONE]":
                break
            delta = self.read(json.loads(payload))
            if self.sequence == 0:
                yield self.event("response.created", response=self.response(final=False))
                yield self.event("response.output_item.added", output_index=0, item=self.item("in_progress", []))
                yield self.event("response.content_part.added", **where, part=self.part(""))
            if delta:
                yield self.event("response.output_text.delta", **where, delta=delta)
        result = self.response(final=True)
        item = result["output"][0]
        part = item["content"][0]
        yield self.event("response.output_text.done", **where, text=part["text"])
        yield self.event("response.content_part.done", **where, part=part)
        yield self.event("response.output_item.done", output_index=0, item=item)
        yield self.event("response." + result["status"], response=result)


class GeminiVideoClient:
    def __init__(self, config, timeout):
        self.config = config
        self.http = httpx.AsyncClient(timeout=timeout, headers={"Authorization": "Bearer " + config.api_key})
        self.upstream = None

    async def close(self):
        try:
            if self.upstream is not None:
                await self.upstream.aclose()
        finally:
            await self.http.aclose()

    async def create(self, body, streaming, receipt_id):
        config = self.config
        root = config.base_url.rstrip("/").removesuffix("/v1")
        method = "streamGenerateContent" if streaming else "generateContent"
        url = f"{root}/v1beta/models/{quote(config.model, safe='')}:{method}"
        request = self.http.build_request("POST", url, params={"alt": "sse"} if streaming else {}, json=body)
        response = self.upstream = await self.http.send(request, stream=streaming)
        if not response.is_success:
            # Native error bodies can echo temporary signed media URLs.
            safe = httpx.Response(response.status_code, request=request, json={"error": {"message": "Gemini 视频接口请求失败"}})
            raise APIStatusError("Gemini video request failed", response=safe, body=None)
        result = VideoResult(config.model, receipt_id)
        if streaming:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=result.events(response))
        result.read(response.json())
        return httpx.Response(200, json=result.response(final=True))
