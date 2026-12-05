"""RAG kiểm thử không cần mạng: chunker, ChromaDB (embedding giả) và việc đồ thị đưa ngữ cảnh cho LLM."""

import hashlib
import logging
import re
import uuid

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver

from app import main
from app.core.config import settings
from app.services.chat import route_catalog
from app.services.chat.graph import SYSTEM_PROMPT, build_agent_prompt, build_chat_graph
from app.services.ingest import storage
from app.services.rag.chunker import split_into_articles
from app.services.rag.store import Retriever, VectorStore, default_chroma_path, default_source_path, ensure_index
from tests.fakes import FakeLLM, ScriptedAgent
from tests.rag_cases import ARTICLE_CASES, FORMULA_CASES

SOURCE = default_source_path()
pytestmark = pytest.mark.skipif(not SOURCE.exists(), reason=f"thiếu file nguồn {SOURCE}")


class HashEmbedder:
    """Embedding giả: túi từ băm vào 256 chiều. Đủ để kiểm tra cơ chế lưu/truy xuất, không đánh giá chất lượng."""

    DIM = 256

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.DIM
        for word in re.findall(r"\w+", text.lower()):
            v[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.DIM] += 1.0
        norm = sum(x * x for x in v) ** 0.5 or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


@pytest.fixture(scope="module")
def chunks():
    return split_into_articles(SOURCE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def store(chunks):
    s = VectorStore(HashEmbedder())
    s.index(chunks)
    return s


# ---- chunker ----


def test_each_article_is_one_chunk_36_in_total(chunks):
    assert [c.article for c in chunks] == list(range(1, 37))
    assert len({c.id for c in chunks}) == 36


def test_chunks_carry_chapter_and_heading(chunks):
    by_article = {c.article: c for c in chunks}
    assert by_article[1].chapter.startswith("Chương I.")
    assert by_article[14].chapter.startswith("Chương II.")
    assert by_article[24].chapter.startswith("Chương III.")
    assert by_article[32].chapter.startswith("Chương IV.")
    assert by_article[14].title == "Số tín chỉ đăng ký trong một học kỳ"
    assert "Điều 14. Số tín chỉ đăng ký trong một học kỳ" in by_article[14].text


def test_chunks_do_not_leak_into_each_other(chunks):
    for chunk in chunks:
        other_headings = re.findall(r"^### Điều (\d+)\.", chunk.text, flags=re.M)
        assert other_headings == [], f"Điều {chunk.article} chứa tiêu đề Điều khác: {other_headings}"
        assert "## Chương" not in chunk.text.replace(chunk.chapter, "")


def test_tables_and_formula_stay_inside_their_article(chunks):
    by_article = {c.article: c for c in chunks}
    assert "| 9,0 – 10,0 | A | 4,0 |" in by_article[22].text  # bảng quy đổi điểm
    assert "\\sum" in by_article[24].text and "ĐTBCHK" in by_article[24].text  # công thức
    assert "Từ 106 đến 141" in by_article[30].text  # bảng xếp trình độ năm
    assert "07:00 – 07:50" in by_article[19].text  # thời khóa biểu
    assert "| 4 năm | 8 năm |" in by_article[5].text


def test_every_article_fits_in_one_embedding_call(chunks):
    # gemini-embedding-2 nhận tối đa 8192 token; tiếng Việt ~ 2-3 ký tự/token là ước lượng rất thận trọng.
    assert max(len(c.text) for c in chunks) < 8192 * 2


def test_editorial_note_is_not_indexed(chunks):
    assert all("không ghi" not in c.text.lower() or c.article != 19 or "*(Các ô" not in c.text for c in chunks)
    assert "*(Các ô" not in "\n".join(c.text for c in chunks)


# ---- ChromaDB ----


def test_index_and_fetch_article_by_number(store):
    assert store.count() == 36
    hit = store.get_article(24)
    assert hit.article == 24 and "ĐTBCHK" in hit.text
    assert store.get_article(99) is None


def test_search_returns_scored_hits(store):
    hits = store.search("Điều kiện nhận học bổng khuyến khích học tập", 3)
    assert len(hits) == 3
    assert hits[0].score >= hits[1].score >= hits[2].score
    assert 9 in [h.article for h in hits]


def test_reindexing_replaces_instead_of_duplicating(chunks):
    s = VectorStore(HashEmbedder())
    s.index(chunks)
    s.index(chunks[:5])
    assert s.count() == 5


def test_persistent_store_survives_reopen(tmp_path, chunks):
    path = tmp_path / "chroma"
    VectorStore(HashEmbedder(), path=path, collection="test-col").index(chunks, source_hash="abc")
    reopened = VectorStore(HashEmbedder(), path=path, collection="test-col")
    assert reopened.count() == 36
    assert reopened.source_hash == "abc"


def test_ensure_index_skips_work_when_source_unchanged(tmp_path):
    class CountingEmbedder(HashEmbedder):
        calls = 0

        def embed_documents(self, texts):
            CountingEmbedder.calls += 1
            return super().embed_documents(texts)

    s = VectorStore(CountingEmbedder(), path=tmp_path / "c", collection="test-col")
    assert ensure_index(s, SOURCE) == 36
    assert ensure_index(s, SOURCE) == 36
    assert CountingEmbedder.calls == 1  # lần hai không gọi embedding nữa


def test_ensure_index_rebuilds_when_source_changes(tmp_path):
    s = VectorStore(HashEmbedder(), path=tmp_path / "c", collection="test-col")
    ensure_index(s, SOURCE)
    edited = tmp_path / "edited.md"
    edited.write_text(SOURCE.read_text(encoding="utf-8").split("### Điều 3.")[0], encoding="utf-8")
    assert ensure_index(s, edited) == 2


def test_prod_rag_startup_reports_indexed_documents(monkeypatch, caplog, chunks):
    monkeypatch.setattr(settings, "env", "prod")
    monkeypatch.setattr(main.GeminiEmbedder, "from_settings", HashEmbedder)
    catalog = route_catalog.load_config()
    for collection, label, enabled in [
        ("dormitory-2016", "Nội quy ký túc xá", True),
        ("pending-index", "Tài liệu mới", True),
        ("archived-index", "Tuyến đã tắt", False),
    ]:
        catalog["nodes"].append({
            "id": collection, "label": label, "kind": "document", "prompt": label,
            "collection": collection, "source": f"documents/{collection}/clean.md",
        })
        catalog["edges"].append({"from": "router", "to": collection, "enabled": enabled})
    route_catalog.save_config(catalog)

    VectorStore(HashEmbedder(), path=default_chroma_path(), collection="dormitory-2016").index(chunks[:4])
    VectorStore(HashEmbedder(), path=default_chroma_path(), collection="archived-index").index(chunks[:3])
    with caplog.at_level(logging.INFO, logger="app"):
        retriever = main.build_retriever()

    assert retriever is not None
    assert "RAG sẵn sàng: 2 tài liệu, 40 Điều trong ChromaDB" in caplog.text
    assert "Quy chế học vụ - 3266/QĐ-ĐHCT (08/2024) | 36 Điều | collection=qd3266" in caplog.text
    assert "Nội quy ký túc xá | 4 Điều | collection=dormitory-2016" in caplog.text
    assert "Tài liệu mới | 0 Điều | collection=pending-index | chưa có chỉ mục" in caplog.text
    assert "Tuyến đã tắt" not in caplog.text
    assert "pending-index" not in retriever.store.collection_names()


def test_rag_startup_names_active_uploaded_document(monkeypatch, caplog, chunks):
    monkeypatch.setattr(main.GeminiEmbedder, "from_settings", HashEmbedder)
    version = "test-version"
    collection = storage.collection_name(version)
    storage.write_active({"version": version, "collection": collection, "filename": "quy-che-moi.pdf", "articles": 99})
    VectorStore(HashEmbedder(), path=default_chroma_path()).index(chunks)
    VectorStore(HashEmbedder(), path=default_chroma_path(), collection=collection).index(chunks[:2])

    with caplog.at_level(logging.INFO, logger="app"):
        retriever = main.build_retriever()

    assert retriever.store.collection_name == collection
    assert "RAG sẵn sàng: 1 tài liệu, 2 Điều trong ChromaDB" in caplog.text
    assert f"quy-che-moi.pdf | 2 Điều | collection={collection}" in caplog.text


# ---- Retriever ----


def test_explicit_article_mention_is_always_retrieved(store):
    hits = Retriever(store, top_k=3).retrieve("Điều 30 nói gì vậy?")
    assert hits[0].article == 30 and hits[0].explicit
    assert len(hits) == 4  # 1 điều nêu thẳng + top_k điều giống nhất


def test_retriever_does_not_duplicate_articles(store):
    hits = Retriever(store, top_k=5).retrieve("Điều 24 và Điều 24 tính ĐTBCHK thế nào")
    articles = [h.article for h in hits]
    assert len(articles) == len(set(articles))


def test_unknown_article_number_is_ignored(store):
    hits = Retriever(store, top_k=3).retrieve("Điều 99 quy định gì?")
    assert len(hits) == 3 and not any(h.explicit for h in hits)


# ---- đồ thị chat + công cụ tra cứu tài liệu ----

SEARCH_14 = [[{"name": "search_documents", "args": {"query": "Điều 14 tối đa bao nhiêu tín chỉ", "document": "regulation"}}]]


def _ask(graph, text, thread=None):
    config = {"configurable": {"thread_id": thread or str(uuid.uuid4())}}
    return graph.invoke({"messages": [HumanMessage(content=text)]}, config)


def test_search_tool_returns_real_articles_and_the_answer_cites_them(store, monkeypatch):
    monkeypatch.setattr(route_catalog, "load_config", lambda: route_catalog.DEFAULT_CONFIG)
    llm = ScriptedAgent(rounds=SEARCH_14, answer="Theo Điều 14, tối đa 20 TC. {results}")
    graph = build_chat_graph(llm, InMemorySaver(), Retriever(store, top_k=2))
    result = _ask(graph, "Theo Điều 14, tối đa bao nhiêu tín chỉ?")

    reply = result["messages"][-1]
    assert "Sinh viên được đăng ký tối đa 20 TC/HK" in reply.content  # nguyên văn Điều 14 từ công cụ
    assert reply.additional_kwargs["sources"][0]["article"] == 14
    assert 14 in [r["article"] for r in reply.additional_kwargs["retrieved"]]


def test_graph_works_without_retriever_and_without_tools():
    llm = FakeLLM()
    graph = build_chat_graph(llm, InMemorySaver())
    result = _ask(graph, "Xin chào")
    assert "(không có tài liệu nào đang bật)" in llm.calls[0][0].content
    assert result["messages"][-1].additional_kwargs["sources"] == []


def test_retrieval_failure_is_reported_to_the_model_without_breaking_the_chat(monkeypatch):
    class BrokenRetriever:
        def retrieve(self, question, collection=None):
            raise RuntimeError("embedding 429")

    monkeypatch.setattr(route_catalog, "load_config", lambda: route_catalog.DEFAULT_CONFIG)
    graph = build_chat_graph(ScriptedAgent(rounds=SEARCH_14, answer="{results}"), InMemorySaver(), BrokenRetriever())
    result = _ask(graph, "Điều 14?")
    assert result["messages"][-1].content == "LỖI: chưa tra cứu được tài liệu lúc này."


# ---- prompt ----


def test_system_prompt_asks_for_cute_easy_answers_and_plain_formulas():
    prompt = build_agent_prompt([])
    for needle in ("dễ thương", "dễ hiểu", "emoji", "KHÔNG dùng LaTeX", "tính từng bước", "KHÔNG bịa"):
        assert needle in prompt
    assert "Always reply in English" in prompt  # luật ngôn ngữ cũ vẫn còn
    assert "" not in SYSTEM_PROMPT  #  trong chuỗi thường là lỗi escape (rac)


# ---- bộ câu hỏi ----


def test_question_bank_covers_every_article():
    covered = {case.article for case in ARTICLE_CASES}
    assert covered == set(range(1, 37)), f"thiếu Điều: {sorted(set(range(1, 37)) - covered)}"


def test_question_bank_has_many_formula_cases():
    assert len(FORMULA_CASES) >= 20
    assert {case.article for case in FORMULA_CASES} >= {5, 8, 18, 19, 22, 24, 25, 28, 30, 34}


# ---- tham chiếu (sources) ----


def test_cited_sources_only_lists_articles_the_answer_mentions(store):
    from app.services.rag.citations import cited_sources

    hits = Retriever(store, top_k=5).retrieve("Mỗi học kỳ đăng ký tối đa bao nhiêu tín chỉ")
    answer = "Theo Điều 14, tối đa 20 TC. Xem thêm Điều 14 và Điều 99 (không có trong ngữ cảnh)."
    sources = cited_sources(answer, hits + [h for h in [store.get_article(14)] if h])
    assert [s["article"] for s in sources] == [14]
    assert sources[0]["title"] == "Số tín chỉ đăng ký trong một học kỳ"


def test_cited_sources_is_empty_when_answer_cites_nothing(store):
    from app.services.rag.citations import cited_sources

    assert cited_sources("Mình chưa thấy quy định này nhé.", Retriever(store).retrieve("học phí")) == []


def test_message_api_returns_sources_for_the_assistant_reply(client, auth_headers, store, monkeypatch):
    from app.api.deps import get_chat_graph
    from app.main import app

    monkeypatch.setattr(route_catalog, "load_config", lambda: route_catalog.DEFAULT_CONFIG)
    llm = ScriptedAgent(rounds=SEARCH_14, answer="Theo Điều 14, tối đa 20 TC.")
    graph = build_chat_graph(llm, InMemorySaver(), Retriever(store, top_k=3))
    app.dependency_overrides[get_chat_graph] = lambda: graph

    conv_id = client.post("/api/v1/conversations", headers=auth_headers).json()["id"]
    res = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        headers=auth_headers,
        json={"content": "Theo Điều 14 thì tối đa bao nhiêu tín chỉ?"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["user_message"]["sources"] == []
    assert body["assistant_message"]["sources"] == [
        {"article": 14, "title": "Số tín chỉ đăng ký trong một học kỳ", "url": None, "n": None, "document_url": None}
    ]

    # mở lại cuộc trò chuyện (đọc từ checkpoint) vẫn còn tham chiếu
    history = client.get(f"/api/v1/conversations/{conv_id}", headers=auth_headers).json()["messages"]
    assert history[-1]["sources"][0]["article"] == 14


def test_old_messages_with_unmentioned_sources_are_filtered_on_read():
    from langchain_core.messages import AIMessage

    from app.services.chat.service import to_chat_message

    legacy = AIMessage(
        content="Chào bạn! Mình có thể giúp gì cho bạn?",
        id="m1",
        additional_kwargs={"sources": [{"article": 4, "title": "Kế hoạch học tập"}, {"article": 1, "title": "Phạm vi"}]},
    )
    assert to_chat_message(legacy).sources == []

    cited = AIMessage(
        content="Theo Điều 14, tối đa 20 TC.",
        id="m2",
        additional_kwargs={"sources": [{"article": 14, "title": "Số tín chỉ"}, {"article": 4, "title": "Kế hoạch"}]},
    )
    assert [s["article"] for s in to_chat_message(cited).sources] == [14]
