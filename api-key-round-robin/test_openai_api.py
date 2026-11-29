import asyncio
import json
import socket
from contextlib import AsyncExitStack
from threading import Thread
from time import monotonic, sleep

import anyio
import httpx
import pytest
import uvicorn

from config import load_config
from server import create_app
from test_proxy import AUTH, CONFIG, client_for

CHAT = "/v1/chat/completions"
MESSAGES = [{"role": "user", "content": "Say hello."}]
TOOL_CALL = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "get_total", "arguments": '{"quantity":2}'},
}
SIGNATURE = {"google": {"thought_signature": "fake-thought-signature"}}


def completion(*, message=None, finish="stop"):
    return {
        "id": "chatcmpl-test", "object": "chat.completion", "created": 1, "model": "chat-a",
        "choices": [{"index": 0, "message": message or {"role": "assistant", "content": "Hello"}, "finish_reason": finish}],
    }


def stream_event(delta, finish=None):
    return "data: " + json.dumps({
        "id": "chatcmpl-test", "object": "chat.completion.chunk", "created": 1, "model": "chat-a",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }) + "\n\n"


def sse(*events):
    return httpx.Response(200, text="".join(events) + "data: [DONE]\n\n", headers={"Content-Type": "text/event-stream"})


def test_discovers_models_and_passes_openai_options_to_gemini():
    def upstream(request):
        assert request.url.path == "/v1beta/openai/chat/completions"
        assert request.headers["Authorization"] == "Bearer fake-generation-a"
        assert "x-goog-api-key" not in request.headers
        body = json.loads(request.content)
        assert body == {"model": "chat-a", "messages": MESSAGES, "stream": False, "max_completion_tokens": 64,
                        "temperature": 0.25, "response_format": {"type": "json_object"}}
        return httpx.Response(200, json=completion())

    with client_for(upstream) as client:
        denied = client.get("/v1/models")
        assert denied.status_code == 401 and denied.json()["error"]["code"] == "invalid_api_key"
        models = client.get("/v1/models", headers=AUTH).json()
        assert models["object"] == "list"
        assert [model["id"] for model in models["data"]] == ["chat-a", "chat-b", "vision-a", "embedding-a"]
        assert client.get("/v1/models/chat-a", headers=AUTH).json()["object"] == "model"
        bad_model = client.get("/v1/models/no-such-model", headers=AUTH)
        assert bad_model.status_code == 404 and bad_model.json()["error"]["code"] == "model_not_found"
        body = {"messages": MESSAGES, "max_completion_tokens": 64, "temperature": 0.25,
                "response_format": {"type": "json_object"}}
        assert client.post(CHAT, headers=AUTH, json=body).json() == completion()


def test_decision_alias_and_embeddings_use_their_own_keys():
    def upstream(request):
        payload = json.loads(request.content)
        if request.url.path.endswith("/embeddings"):
            assert request.headers["Authorization"] == "Bearer fake-embedding"
            assert payload == {"model": "embedding-a", "input": ["one", "two"], "dimensions": 2, "encoding_format": "float"}
            return httpx.Response(200, json={"object": "list", "model": "embedding-a", "usage": {"total_tokens": 2},
                                           "data": [{"object": "embedding", "index": 0, "embedding": [0.0, 1.0]}]})
        assert payload["model"] == "real-decision-model"
        assert request.headers["Authorization"] == "Bearer fake-decision"
        return httpx.Response(200, json=completion())

    with client_for(upstream, DECISION_MODEL="decision", DECISION_UPSTREAM_MODEL="real-decision-model",
                    DECISION_MODEL_API_KEY_20="fake-decision") as client:
        assert client.post(CHAT, headers=AUTH, json={"model": "decision", "messages": MESSAGES}).status_code == 200
        result = client.post("/v1/embeddings", headers=AUTH, json={
            "model": "models/embedding-a", "input": ["one", "two"], "dimensions": 2, "encoding_format": "float",
        })
        assert result.json()["data"][0]["embedding"] == [0.0, 1.0]
        assert client.post(CHAT, headers=AUTH, json={"model": "embedding-a", "messages": MESSAGES}).status_code == 404


def test_native_and_openai_share_cooldowns_and_return_openai_errors(caplog):
    calls = []

    def upstream(request):
        native = request.headers.get("x-goog-api-key")
        calls.append(native or request.headers["Authorization"])
        return httpx.Response(429, headers={"Retry-After": "27"}, json={"error": {"message": calls[-1]}})

    with client_for(upstream) as client:
        assert client.post("/gemini", headers=AUTH, json={"prompt": "test"}).status_code == 429
        blocked = client.post(CHAT, headers=AUTH, json={"model": "chat-a", "messages": MESSAGES})
        assert calls == ["fake-generation-a", "fake-generation-b"]
        assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "27"
        assert blocked.json()["error"]["type"] == "rate_limit_error"
        assert blocked.json()["error"]["code"] == "rate_limit_exceeded"
        invalid = client.post(CHAT, headers=AUTH, json={"messages": {"test": "secret-input"}})
        assert invalid.status_code == 400 and "secret-input" not in invalid.text
    assert "fake-generation-a" not in blocked.text and "fake-generation-a" not in caplog.text


def test_rotates_keys_before_stream_starts():
    attempts = []

    def upstream(request):
        attempts.append(request.headers["Authorization"])
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "60"})
        return sse(stream_event({"role": "assistant", "content": "Hello"}, finish="stop"))

    with client_for(upstream) as client:
        response = client.post(CHAT, headers=AUTH, json={"messages": MESSAGES, "stream": True})
        assert response.status_code == 200
        assert response.text.count("Hello") == 1 and response.text.endswith("data: [DONE]\n\n")
    assert attempts == ["Bearer fake-generation-a", "Bearer fake-generation-b"]


@pytest.mark.parametrize("stream", [False, True])
def test_getting_tool_results_replays_gemini_signature(stream):
    def upstream(request):
        data = json.loads(request.content)
        if len(data["messages"]) == 3:
            assert data["messages"][1]["tool_calls"][0] == {**TOOL_CALL, "extra_content": SIGNATURE}
            assert data["messages"][2]["tool_call_id"] == "call_1"
            return httpx.Response(200, json=completion())
        assert data["tools"][0]["function"]["name"] == "get_total"
        if data.get("stream"):
            return sse(
                stream_event({"role": "assistant", "tool_calls": [{"index": 0, **TOOL_CALL}]}),
                stream_event({"tool_calls": [{"index": 0, "extra_content": SIGNATURE}]}, finish="tool_calls"),
            )
        return httpx.Response(200, json=completion(
            message={"role": "assistant", "content": None, "tool_calls": [{**TOOL_CALL, "extra_content": SIGNATURE}]},
            finish="tool_calls",
        ))

    with client_for(upstream) as client:
        tools = [{"type": "function", "function": {"name": "get_total", "parameters": {"type": "object"}}}]
        first = client.post(CHAT, headers=AUTH, json={"model": "chat-a", "messages": MESSAGES, "tools": tools, "stream": stream})
        assert first.status_code == 200
        assert "fake-thought-signature" in first.text
        if stream:
            assert first.headers["Content-Type"].startswith("text/event-stream")
            assert first.text.endswith("data: [DONE]\n\n")
        history = [
            *MESSAGES, {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
            {"role": "tool", "tool_call_id": "call_1", "content": "20"},
        ]
        assert client.post(CHAT, headers=AUTH, json={"model": "chat-a", "messages": history}).status_code == 200


def test_langchain_openai_client():
    langchain_openai = pytest.importorskip("langchain_openai")
    from langchain_core.messages import HumanMessage, ToolMessage
    from pydantic import BaseModel

    class Summary(BaseModel):
        summary: str

    def get_total(quantity: int) -> int:
        """Calculate the total for quantity items."""
        return 10 * quantity

    def upstream(request):
        body = json.loads(request.content)
        if body["model"] == "vision-a":
            assert request.headers["Authorization"] == "Bearer fake-ocr"
            return httpx.Response(200, json=completion(message={"role": "assistant", "content": "Verified"}))
        if body.get("response_format"):
            assert body["response_format"]["type"] == "json_schema"
            return httpx.Response(200, json=completion(message={"role": "assistant", "content": '{"summary":"hello"}'}))
        if body.get("tools"):
            if body["messages"][-1]["role"] == "tool":
                assert body["messages"][-2]["tool_calls"][0]["extra_content"] == SIGNATURE
                assert body["messages"][-1]["content"] == "20"
                return httpx.Response(200, json=completion())
            assert body["tools"][0]["function"]["name"] == "get_total"
            return httpx.Response(200, json=completion(
                message={"role": "assistant", "content": None, "tool_calls": [{**TOOL_CALL, "extra_content": SIGNATURE}]},
                finish="tool_calls",
            ))
        if body.get("stream"):
            return sse(stream_event({"role": "assistant", "content": "Hel"}), stream_event({"content": "lo"}, finish="stop"))
        return httpx.Response(200, json=completion())

    async def exercise(base_url):
        async with AsyncExitStack() as clients:
            def connect(name):
                model = langchain_openai.ChatOpenAI(
                    model=name, api_key="test-proxy-token", base_url=base_url,
                    use_responses_api=False, max_retries=0, timeout=5,
                )
                clients.callback(model.root_client.close)
                clients.push_async_callback(model.root_async_client.close)
                return model

            model = connect("chat-a")
            assert model.invoke("Hi").content == "Hello"
            assert (await model.ainvoke("Hi")).content == "Hello"
            assert "".join(chunk.content for chunk in model.stream("Hi")) == "Hello"
            assert "".join([chunk.content async for chunk in model.astream("Hi")]) == "Hello"
            assert model.with_structured_output(Summary, method="json_schema").invoke("Hi").summary == "hello"

            agent = model.bind_tools([get_total])
            history = [HumanMessage("Total for two items?")]
            action = await agent.ainvoke(history)
            call, = action.tool_calls
            result = get_total(**call["args"])
            history.extend([action, ToolMessage(content=str(result), tool_call_id=call["id"])])

            reviewer = connect("vision-a")
            answer, review = await asyncio.gather(agent.ainvoke(history), reviewer.ainvoke("Review the result."))
            assert (answer.content, review.content) == ("Hello", "Verified")

    config = load_config(CONFIG)
    app = create_app(config, transport=httpx.MockTransport(upstream))
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 5
            while not server.started and worker.is_alive() and monotonic() < deadline:
                sleep(0.01)
            assert server.started
            anyio.run(exercise, f"http://127.0.0.1:{listener.getsockname()[1]}/v1")
        finally:
            server.should_exit = True
            worker.join(timeout=5)
