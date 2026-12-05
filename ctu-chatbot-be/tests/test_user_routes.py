"""Người dùng chọn tài liệu / nguồn muốn hỏi (mặc định: tất cả)."""

import pytest
from langchain_core.messages import AIMessageChunk, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.core.config import settings
from app.services.chat import graph as graph_module
from app.services.chat.graph import build_chat_graph
from app.services.rag.store import Hit
from tests.fakes import ScriptedAgent

HIT = Hit(article=14, title="Cảnh báo học tập", chapter="", text="Điều 14. Cảnh báo học tập ...", score=0.5)


class Retriever:
    def retrieve(self, q, **_):
        return [HIT]


def _ask(monkeypatch, allowed):
    monkeypatch.setattr(settings, "web_search_enabled", True)
    llm = ScriptedAgent()
    graph = build_chat_graph(llm, InMemorySaver(), Retriever())
    configurable = {"thread_id": "t", **({"allowed_routes": allowed} if allowed else {})}
    graph.invoke({"messages": [HumanMessage(content="Học phí một tín chỉ năm nay là bao nhiêu?")]}, {"configurable": configurable})
    return llm.systems[0], llm.tool_names[0]


def test_default_offers_every_document_and_the_web(monkeypatch):
    prompt, tools = _ask(monkeypatch, None)
    assert '- id "regulation"' in prompt and "web_search" in tools


def test_chosen_routes_hide_the_others(monkeypatch):
    prompt, tools = _ask(monkeypatch, ["regulation"])
    assert '- id "regulation"' in prompt and "web_search" not in tools


def test_stale_selection_falls_back_to_all_routes(monkeypatch):
    prompt, tools = _ask(monkeypatch, ["da-bi-xoa"])
    assert '- id "regulation"' in prompt and "web_search" in tools


def test_user_can_save_and_clear_route_choice(client, auth_headers):
    assert client.get("/api/v1/me", headers=auth_headers).json()["document_routes"] is None
    saved = client.patch("/api/v1/me", headers=auth_headers, json={"document_routes": ["regulation", "regulation", "external"]})
    assert saved.status_code == 200 and saved.json()["document_routes"] == ["regulation", "external"]
    assert client.get("/api/v1/me", headers=auth_headers).json()["document_routes"] == ["regulation", "external"]
    assert client.patch("/api/v1/me", headers=auth_headers, json={"name": "Bạn"}).json()["document_routes"] == ["regulation", "external"]
    cleared = client.patch("/api/v1/me", headers=auth_headers, json={"document_routes": None})
    assert cleared.json()["document_routes"] is None


@pytest.mark.parametrize("bad", [[], ["Không Hợp Lệ"], ["a"] * 0 + ["x"]])
def test_route_choice_is_validated(client, auth_headers, bad):
    assert client.patch("/api/v1/me", headers=auth_headers, json={"document_routes": bad}).status_code == 422


def test_selectable_routes_lists_documents_and_web(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "web_search_enabled", True)
    routes = client.get("/api/v1/documents/catalog/routes", headers=auth_headers).json()
    kinds = {r["id"]: r["kind"] for r in routes}
    assert kinds.get("regulation") == "document" and kinds.get("external") == "web"
    assert "smalltalk" not in kinds and "offtopic" not in kinds
    assert client.get("/api/v1/documents/catalog/routes").status_code == 401


def test_public_catalog_summary_counts_enabled_documents(client):
    summary = client.get("/api/v1/documents/catalog/summary")  # không cần đăng nhập
    assert summary.status_code == 200
    body = summary.json()
    assert body["count"] == len(body["documents"]) >= 1
    assert any(doc["id"] == "regulation" for doc in body["documents"])
    assert set(body["documents"][0]) == {"id", "label", "decision_no", "description", "official_url"}
