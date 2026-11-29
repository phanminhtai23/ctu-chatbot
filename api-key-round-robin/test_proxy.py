import json
import logging
from threading import Event, Thread
from urllib.parse import parse_qs

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

import config as proxy_config
from config import load_config
from key_queue import GeminiKeyQueue
from server import UpstreamStream, create_app

AUTH = {"Authorization": "Bearer test-proxy-token"}
CONFIG = {
    "PROXY_LLM_KEY": "test-proxy-token",
    "GEMINI_API_KEY_20": "fake-generation-b",
    "GEMINI_API_KEY_2": "fake-generation-a",
    "GEMINI_API_KEY_100": "fake-generation-a",
    "GEMINI_MODELS": "models/chat-a, chat-b",
    "EMBEDDING_MODEL_API_KEY_20": "fake-embedding",
    "EMBEDDING_MODEL": "embedding-a",
    "PDF_OCR_MODEL_API_KEY_3": "fake-ocr",
    "PDF_OCR_MODEL": "vision-a",
}


def client_for(handler, **changes):
    config = load_config({**CONFIG, **changes})
    return TestClient(create_app(config, transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("host", ["", "192.0.2.10"])
def test_env_file_honors_numbered_keys_and_environment_precedence(monkeypatch, tmp_path, host):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "PROXY_LLM_KEY=test-proxy-token\nGEMINI_API_KEY_20=stub-b\n"
        f"GEMINI_API_KEY_2=stub-a\nGEMINI_MODEL=chat-test\nPORT=9123\nHOST={host}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(proxy_config, "ENV_FILE", env_file)
    monkeypatch.setattr(proxy_config.os, "environ", {"GEMINI_API_KEY_20": "stub-override", "ENV": "prod"})
    config = load_config()
    assert (config.host, config.port) == (host or "127.0.0.1", 9123)
    chat, embedding = config.routes
    assert chat.models == ("chat-test",)
    assert embedding.keys == chat.keys == ("stub-a", "stub-override")


def test_discovery_auth_and_safe_logs(caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")

    def handle(request):
        assert request.headers["x-goog-api-key"] == "fake-ocr"
        assert request.url.path == "/v1beta/models/vision-a:generateContent"
        return httpx.Response(200, json={"candidates": []})

    with client_for(handle) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/routes").status_code == 401
        routes = client.get("/routes", headers=AUTH).json()["routes"]
        assert [(route["path"], route["default_model"], route["key_count"]) for route in routes] == [
            ("/gemini", "chat-a", 2), ("/gemini/embedding", "embedding-a", 1), ("/gemini/pdf-ocr", "vision-a", 1),
        ]
        assert client.post("/gemini", headers=AUTH, json={"model": "unknown", "prompt": "test"}).status_code == 404
        assert client.post("/gemini/pdf-ocr", headers=AUTH, json={"prompt": "test"}).status_code == 200
    assert "model_routes=3" in caplog.text and "route=POST /gemini keys=2" in caplog.text
    assert "fake-" not in caplog.text and "test-proxy-token" not in caplog.text


@pytest.mark.parametrize("private_key", ["", "stub-decision-only"])
def test_decision_alias_maps_to_configured_upstream_model(private_key):
    def handle(request):
        assert request.url.path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
        assert request.headers["x-goog-api-key"] == (private_key or "fake-generation-a")
        return httpx.Response(200, json={"candidates": []})

    with client_for(handle, DECISION_MODEL="gemini-decision-1", DECISION_UPSTREAM_MODEL="gemini-3.5-flash-lite",
                    DECISION_MODEL_API_KEY_20=private_key) as client:
        routes = client.get("/routes", headers=AUTH).json()["routes"]
        decision = next(route for route in routes if route["path"] == "/gemini/decision")
        assert decision["models"] == ["gemini-decision-1"]
        assert decision["key_count"] == (1 if private_key else 2)
        response = client.post("/gemini/decision", headers=AUTH, json={"model": "gemini-decision-1", "prompt": "test"})
        assert response.status_code == 200


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_real_gemini_decision_uses_decisions_api_and_rotates_its_keys(env, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    request_body = {"model": "gemini-decision-1", "input": "How much is tuition?", "questions": {
        "route": {"type": "choice", "instructions": "Which route fits?", "criteria": {"external": "Tuition", "regulation": "Rules"}}
    }}
    keys = []

    def handle(request):
        assert request.url.path == "/v1beta/decisions"
        assert json.loads(request.content) == request_body
        keys.append(request.headers["x-goog-api-key"])
        if len(keys) == 1:
            return httpx.Response(429)
        return httpx.Response(200, json={"answers": {"route": {"type": "choice", "choice": "external"}}})

    with client_for(handle, ENV=env, DECISION_MODEL="gemini-decision-1", DECISION_MODEL_API_KEY_1="decision-first",
                    DECISION_MODEL_API_KEY_20="decision-second", DECISION_QUOTA_RPM_PER_PROJECT="200",
                    DECISION_QUOTA_RPD_PER_PROJECT="10000") as client:
        response = client.post("/gemini/decision", headers=AUTH, json=request_body)
        assert response.json()["answers"]["route"]["choice"] == "external"
        response = client.post("/v1/chat/completions", headers=AUTH, json={
            "model": "gemini-decision-1", "messages": [{"role": "user", "content": "test"}],
        })
        assert response.status_code == 404
    assert keys == ["decision-first", "decision-second"]
    assert any(
        record.levelno == logging.INFO
        and record.getMessage() == (
            "route=POST /gemini/decision keys=2 models=gemini-decision-1 "
            "default=gemini-decision-1 rpm_per_key=200 rpd_per_project=10000"
        )
        for record in caplog.records
    )


def test_rotates_after_rate_limit_and_keeps_separate_model_queues():
    calls = []

    def handle(request):
        key = request.headers["x-goog-api-key"]
        calls.append((request.url.path, key))
        if len(calls) == 1:
            return httpx.Response(429, json={"error": {"details": [{"retryDelay": "12.3s"}]}})
        return httpx.Response(200, json={"candidates": []})

    with client_for(handle) as client:
        for body in [{"prompt": "one"}, {"prompt": "two"}, {"model": "chat-b", "prompt": "three"}]:
            assert client.post("/gemini", headers=AUTH, json=body).status_code == 200
    assert [key for _, key in calls] == ["fake-generation-a", "fake-generation-b", "fake-generation-b", "fake-generation-a"]


def test_exhaustion_and_invalid_key_errors_hide_upstream_details():
    calls = []

    def handle(request):
        calls.append(request.headers["x-goog-api-key"])
        if len(calls) == 1:
            return httpx.Response(400, json={"error": {"details": [{"reason": "API_KEY_INVALID"}]}})
        return httpx.Response(429, headers={"Retry-After": "11"}, json={"error": {"message": calls[-1]}})

    with client_for(handle) as client:
        for _ in range(2):
            result = client.post("/gemini", headers=AUTH, json={"prompt": "test"})
            assert result.status_code == 429
            assert result.headers["Retry-After"] == "11"
            assert "PROXY_KEYS_UNAVAILABLE" in result.text and "fake-" not in result.text
    assert len(calls) == 2


def test_request_errors_do_not_rotate_or_expose_the_body():
    calls = []

    def handle(request):
        calls.append(request.headers["x-goog-api-key"])
        return httpx.Response(400, json={"error": {"message": request.headers["x-goog-api-key"]}})

    with client_for(handle) as client:
        response = client.post("/gemini", headers=AUTH, json={"prompt": "test"})
        assert response.status_code == 400 and "fake-" not in response.text
        response = client.post("/gemini", headers=AUTH, json={"prompt": {"value": "don't echo this"}})
        assert response.status_code == 422 and "don't echo this" not in response.text
    assert calls == ["fake-generation-a"]


def test_generation_config_schema_and_gemini_sse():
    def handle(request):
        payload = json.loads(request.content)
        assert payload["generationConfig"] == {
            "topP": 0.9, "maxOutputTokens": 128, "responseMimeType": "application/json",
            "responseJsonSchema": {"type": "object", "properties": {"answer": {"type": "string"}}},
        }
        assert payload["contents"] == [{"role": "user", "parts": [{"text": "test"}]}]
        assert payload["systemInstruction"] == {"parts": [{"text": "return JSON"}]}
        assert request.url.path == "/v1beta/models/chat-a:streamGenerateContent"
        assert parse_qs(request.url.query.decode()) == {"alt": ["sse"]}
        return httpx.Response(200, content='data: {"candidates": []}\n\n', headers={"Content-Type": "text/event-stream"})

    with client_for(handle) as client:
        response = client.post("/gemini", headers=AUTH, json={
            "model": "models/chat-a", "prompt": "test", "system_instruction": "return JSON", "stream": True,
            "config": {"top_p": 0.9, "maxOutputTokens": 128,
                       "response_json_schema": {"type": "object", "properties": {"answer": {"type": "string"}}}},
        })
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.text == 'data: {"candidates": []}\n\n'


def test_embedding_batch_order_dedicated_key_and_native_model_validation():
    def handle(request):
        assert request.headers["x-goog-api-key"] == "fake-embedding"
        assert request.url.path == "/v1beta/models/embedding-a:batchEmbedContents"
        batch = json.loads(request.content)["requests"]
        assert [entry["content"]["parts"][0]["text"] for entry in batch] == ["first", "second"]
        assert all(entry["model"] == "models/embedding-a" and entry["outputDimensionality"] == 2 for entry in batch)
        return httpx.Response(200, json={"embeddings": [{"values": [1, 0]}, {"values": [0, 1]}]})

    with client_for(handle) as client:
        response = client.post("/gemini/embedding", headers=AUTH, json={
            "texts": ["first", "second"], "output_dimensionality": 2,
        })
        assert response.json()["embeddings"] == [{"values": [1, 0]}, {"values": [0, 1]}]
        response = client.post(
            "/gemini/embedding/v1beta/models/embedding-a:batchEmbedContents",
            headers={"x-goog-api-key": "test-proxy-token"}, json={"requests": [{"model": "models/other"}]},
        )
        assert response.status_code == 422


@pytest.mark.parametrize("env, status", [("prod", 404), ("dev", 200)])
def test_docs_follow_environment(env, status):
    with client_for(lambda _request: pytest.fail("Unexpected upstream request"), ENV=env) as client:
        assert client.get("/docs").status_code == status


def test_stream_leases_key_until_response_finishes():
    opened, finish = Event(), Event()
    result = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            opened.set()
            yield b"data: {}\n\n"
            assert await anyio.to_thread.run_sync(finish.wait, 5)

    def handle(request):
        if request.url.path.endswith(":streamGenerateContent"):
            return httpx.Response(200, stream=Body())
        return httpx.Response(200, json={"candidates": []})

    with client_for(handle, GEMINI_API_KEY_20="") as client:
        worker = Thread(target=lambda: result.append(client.post("/gemini", headers=AUTH, json={"prompt": "test", "stream": True})))
        worker.start()
        try:
            assert opened.wait(5)
            assert client.post("/gemini", headers=AUTH, json={"prompt": "busy"}).status_code == 429
        finally:
            finish.set()
            worker.join(timeout=5)
        assert result[0].status_code == 200
        assert client.post("/gemini", headers=AUTH, json={"prompt": "ready"}).status_code == 200


def test_disconnect_releases_the_stream_lease_before_first_byte():
    queue = GeminiKeyQueue(("test-slot",), rpm=0)
    idx, _ = queue.take(set())
    response = httpx.Response(200, content=b"data: {}\n\n")

    async def disconnected():
        async def send(_message):
            raise OSError("connection closed")

        with pytest.raises(ClientDisconnect):
            await UpstreamStream(response, queue, idx)({"type": "http", "asgi": {"spec_version": "2.4"}}, None, send)

    anyio.run(disconnected)
    assert queue.take(set()) == (idx, "test-slot")


def test_rolling_minute_and_round_robin():
    now = 0
    queue = GeminiKeyQueue(("a", "b"), rpm=2, clock=lambda: now)
    for idx, key in [(0, "a"), (1, "b"), (0, "a"), (1, "b")]:
        assert queue.take(set()) == (idx, key)
        queue.release(idx)
        now += 5
    assert queue.take(set()) is None
    assert queue.seconds_until_available() == 40
    now = 60
    assert queue.take(set()) == (0, "a")
