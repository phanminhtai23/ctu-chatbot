import json
import logging
import warnings
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app import main
from app.core.config import settings
from app.services.chat import gatekeeper
from app.services.llm import gemini as gemini_module
from app.services.llm import proxy as proxy_module
from app.services.llm.gemini import GeminiClient, LLMError, LLMNotConfigured, LLMUnavailable

BASE_URL = "http://proxy.test/gemini"
MESSAGES = [HumanMessage("xin chào")]


@pytest.mark.parametrize("model", ["gemini-3.5-flash-lite", "models/gemini-3.6-flash-001", "gemini-3.5-flash"])
def test_gemini_request_only_sets_temperature_for_supported_models(model):
    client = GeminiClient("test-token", model, 5, BASE_URL)
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        request = client._client._prepare_request(MESSAGES)
    expected = 0.2 if model == "gemini-3.5-flash" else None
    assert request["config"].temperature == expected
    assert not any("fixed sampling defaults" in str(item.message) for item in captured)


def test_invoke_passes_proxy_token_and_model(monkeypatch):
    constructor = gemini_module.ChatGoogleGenerativeAI

    def respond(request):
        assert str(request.url) == f"{BASE_URL}/v1beta/models/my-model:generateContent"
        assert request.headers["x-goog-api-key"] == "test-token"
        assert json.loads(request.content)["contents"][0]["parts"][0]["text"] == "xin chào"
        return httpx.Response(200, json={
            "candidates": [{"content": {"role": "model", "parts": [{"text": "Xin chào!"}]}, "finishReason": "STOP"}],
        })

    def build(**kwargs):
        kwargs["client_args"]["transport"] = httpx.MockTransport(respond)
        return constructor(**kwargs)

    monkeypatch.setattr(gemini_module, "ChatGoogleGenerativeAI", build)
    client = GeminiClient("test-token", "my-model", 5, BASE_URL)
    assert client.invoke(MESSAGES).content == "Xin chào!"


@pytest.mark.parametrize("status, error", [(401, LLMNotConfigured), (429, LLMUnavailable), (502, LLMError)])
def test_preserves_proxy_error_status_without_retry(monkeypatch, status, error):
    constructor = gemini_module.ChatGoogleGenerativeAI
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, headers={"Retry-After": "27"}, json={"error": {"code": status}})

    def build(**kwargs):
        kwargs["client_args"]["transport"] = httpx.MockTransport(respond)
        return constructor(**kwargs)

    monkeypatch.setattr(gemini_module, "ChatGoogleGenerativeAI", build)
    with pytest.raises(error) as caught:
        GeminiClient("test-token", "my-model", 5, BASE_URL).invoke(MESSAGES)
    assert len(calls) == 1
    if status == 429:
        assert caught.value.retry_after == 27


def test_missing_proxy_credentials():
    client = GeminiClient("", "my-model", 5, BASE_URL)
    with pytest.raises(LLMNotConfigured):
        client.invoke(MESSAGES)
    with pytest.raises(LLMNotConfigured):
        list(client.stream(MESSAGES))


def test_decision_model_uses_decisions_api_for_classification(monkeypatch):
    monkeypatch.setattr(settings, "proxy_llm_url", "http://proxy.test")
    monkeypatch.setattr(settings, "proxy_llm_key", "test-token")
    monkeypatch.setattr(settings, "decision_model", "gemini-decision-1")
    constructor = httpx.Client

    def respond(request):
        assert request.url == "http://proxy.test/gemini/decision"
        assert request.headers["Authorization"] == "Bearer test-token"
        body = json.loads(request.content)
        assert body["model"] == "gemini-decision-1"
        assert "Học phí" in body["input"]
        choice = body["questions"]["route"]
        assert choice["type"] == "choice" and set(choice["criteria"]) == set(gatekeeper.CATEGORIES)
        return httpx.Response(200, json={"answers": {"route": {"choice": "offtopic"}}})

    monkeypatch.setattr(gemini_module.httpx, "Client", lambda **opts: constructor(transport=httpx.MockTransport(respond), **opts))
    client = GeminiClient.for_decisions()
    assert gatekeeper.classify(client, [HumanMessage("Học phí năm nay bao nhiêu?")]) == "offtopic"


def test_prod_startup_discovers_proxy_routes_and_checks_models(monkeypatch, caplog):
    monkeypatch.setattr(settings, "env", "prod")
    monkeypatch.setattr(settings, "proxy_llm_url", "http://proxy.test")
    monkeypatch.setattr(settings, "proxy_llm_key", "stub-proxy-token")
    monkeypatch.setattr(settings, "llm_model", "chat-test")
    monkeypatch.setattr(settings, "embedding_model", "models/embedding-test")
    monkeypatch.setattr(settings, "decision_model", "missing-decision")
    monkeypatch.setattr(settings, "document_ingest_enabled", False)
    monkeypatch.setattr(settings, "document_catalog_edit_enabled", False)

    pool = Mock()
    saver = InMemorySaver()
    monkeypatch.setattr(saver, "setup", lambda: None, raising=False)
    monkeypatch.setattr(main, "ConnectionPool", lambda **_: pool)
    monkeypatch.setattr(main, "PostgresSaver", lambda _: saver)
    monkeypatch.setattr(main, "build_retriever", lambda: None)

    def respond(request):
        assert request.url == "http://proxy.test/routes"
        assert request.headers["Authorization"] == "Bearer stub-proxy-token"
        return httpx.Response(200, json={"routes": [
            {"path": path, "models": [model], "default_model": model, "key_count": keys,
             "rpm_per_project": 15, "rpd_per_project": 500}
            for path, model, keys in [
                ("/gemini", "chat-test", 3),
                ("/gemini/embedding", "embedding-test", 2),
                ("/gemini/decision", "decision-test", 1),
            ]
        ]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        monkeypatch.setattr(proxy_module.httpx, "get", http.get)
        with caplog.at_level(logging.INFO, logger="app.llm"), TestClient(FastAPI(lifespan=main.lifespan)):
            pass
        assert proxy_module.gemini_capacity("chat-test") == (3, 15, 500)

    assert any(record.levelno == logging.INFO and "kết nối thành công | routes=3" in record.message
               for record in caplog.records)
    assert "route=/gemini/embedding | models=embedding-test | default=embedding-test | keys=2" in caplog.text
    assert "chưa đăng ký model=missing-decision trên route=/gemini/decision" in caplog.text
    assert "stub-proxy-token" not in caplog.text
    pool.close.assert_called_once()


@pytest.mark.parametrize("failure, expected", [
    (401, "GET /routes trả HTTP 401"),
    (200, "GET /routes trả cấu hình không hợp lệ"),
    (None, "không kết nối được GET /routes (ConnectError)"),
])
def test_proxy_discovery_handles_unavailable_or_invalid_response(monkeypatch, caplog, failure, expected):
    monkeypatch.setattr(settings, "proxy_llm_url", "http://proxy.test")
    monkeypatch.setattr(settings, "proxy_llm_key", "stub-proxy-token")

    def respond(request):
        if failure is None:
            raise httpx.ConnectError("stub-proxy-token", request=request)
        return httpx.Response(failure, json={"error": "stub-proxy-token"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        monkeypatch.setattr(proxy_module.httpx, "get", http.get)
        proxy_module.log_proxy_routes()
        assert proxy_module.gemini_capacity("chat-test") == (0, 0, 0)

    assert expected in caplog.text and "stub-proxy-token" not in caplog.text
