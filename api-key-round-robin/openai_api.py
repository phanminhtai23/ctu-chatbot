import json
from collections import OrderedDict
from collections.abc import AsyncIterator
from time import monotonic

import httpx
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field


class OpenAIRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str | None = None


class ChatRequest(OpenAIRequest):
    messages: list[dict] = Field(min_length=1)
    stream: bool = False


class EmbeddingsRequest(OpenAIRequest):
    input: str | list[str]


def openai_error(status: int, reason: str, message: str, retry_after: int | None = None) -> JSONResponse:
    code = {
        "INVALID_PROXY_KEY": "invalid_api_key",
        "MODEL_NOT_CONFIGURED": "model_not_found",
        "PROXY_KEYS_UNAVAILABLE": "rate_limit_exceeded",
    }.get(reason, reason.lower())
    error_type = {
        401: "authentication_error",
        429: "rate_limit_error",
    }.get(status, "server_error" if status >= 500 else "invalid_request_error")
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    return JSONResponse(
        {"error": {"message": message, "type": error_type, "param": None, "code": code}},
        status_code=status, headers=headers,
    )


def tool_calls(message: object):
    calls = message.get("tool_calls") if isinstance(message, dict) else None
    if isinstance(calls, list):
        yield from (call for call in calls if isinstance(call, dict))


class ToolSignatures:
    """Keep Gemini tool signatures for clients that replay only standard OpenAI fields."""

    def __init__(self, capacity: int = 4096, ttl: int = 3600):
        self._entries: OrderedDict[tuple[str, str, str], tuple[float, str]] = OrderedDict()
        self._capacity = capacity
        self._ttl = ttl

    def restore(self, scope: tuple[str, str], messages: list[dict]) -> None:
        now = monotonic()
        for message in messages:
            if message.get("role") != "assistant":
                continue
            for call in tool_calls(message):
                call_id = call.get("id")
                entry = self._entries.get((*scope, call_id)) if isinstance(call_id, str) else None
                if entry is None or entry[0] <= now:
                    continue
                extra = call.setdefault("extra_content", {})
                google = extra.setdefault("google", {}) if isinstance(extra, dict) else None
                if isinstance(google, dict):
                    google.setdefault("thought_signature", entry[1])

    def remember(self, scope: tuple[str, str], reply: object, ids: dict[tuple[int, int], str] | None = None) -> None:
        choices = reply.get("choices") if isinstance(reply, dict) else None
        if not isinstance(choices, list):
            return
        for position, choice in enumerate(choices):
            if not isinstance(choice, dict):
                continue
            message = choice.get("delta") if ids is not None else choice.get("message")
            for index, call in enumerate(tool_calls(message)):
                call_id = call.get("id")
                if ids is not None:
                    slot = (choice.get("index", position), call.get("index", index))
                    if isinstance(call_id, str):
                        ids[slot] = call_id
                    else:
                        call_id = ids.get(slot)
                extra = call.get("extra_content")
                google = extra.get("google") if isinstance(extra, dict) else None
                signature = google.get("thought_signature") if isinstance(google, dict) else None
                if not isinstance(call_id, str) or not isinstance(signature, str) or not signature:
                    continue
                key = (*scope, call_id)
                self._entries[key] = (monotonic() + self._ttl, signature)
                self._entries.move_to_end(key)
                if len(self._entries) > self._capacity:
                    self._entries.popitem(last=False)

    async def observe_stream(self, response: httpx.Response, scope: tuple[str, str]) -> AsyncIterator[bytes]:
        data: list[str] = []
        ids: dict[tuple[int, int], str] = {}
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
            elif not line and data:
                event = "\n".join(data)
                data.clear()
                if event != "[DONE]":
                    try:
                        reply = json.loads(event)
                    except ValueError:
                        pass
                    else:
                        self.remember(scope, reply, ids)
            yield line.encode("utf-8") + b"\n"
