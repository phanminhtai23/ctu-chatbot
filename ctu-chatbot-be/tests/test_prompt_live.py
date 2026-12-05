"""Prompt theo từng tài liệu và số tín chỉ ít nhất cần đạt, chạy với Gemini thật qua proxy local.

CHỈ chạy ở máy local: CTU_RUN_LIVE_GPA=1 và `pytest -m live tests/test_prompt_live.py`. CI chạy `-m "not live"` và không
đặt biến này nên không bao giờ gọi LLM.
"""

import json
import os
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.core.config import settings
from app.services.chat.graph import build_chat_graph
from app.services.llm.gemini import GeminiClient
from app.services.rag.chunker import split_into_articles
from app.services.rag.store import Hit, default_source_path
from tests.answer_checks import normalize
from tests.live_gemini import ThrottledAfcLLM

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.getenv("CTU_RUN_LIVE_GPA") != "1" or bool(os.getenv("CI")), reason="Chạy local với CTU_RUN_LIVE_GPA=1"),
]

VECTOR_DOCS = Path(__file__).resolve().parents[2] / "vector-docs"
DORM = "noi-quy-ky-tuc-xa-2016"
FACTS = "Đã học 110 chỉ đã tính luôn 15 chỉ điều kiện, tổng chương trình đào tạo gồm 151 chỉ tính luôn 15 chỉ đk, hiện tại đc 3,4"
LOWER_RANKS = re.compile(r"loại (?:khá|trung bình)|hạng (?:khá|trung bình)")


class Documents:
    """Quy chế theo từng Điều; tuyến khác lấy nguyên văn tài liệu. Điểm 0,6 (dưới ngưỡng) để bước phân loại chạy thật."""

    def __init__(self):
        chunks = split_into_articles(default_source_path().read_text(encoding="utf-8"))
        self.hits = {c.article: Hit(c.article, c.title, c.chapter, c.text, score=0.6) for c in chunks}
        node = next(n for n in json.loads((VECTOR_DOCS / "routes.json").read_text(encoding="utf-8"))["nodes"] if n["id"] == DORM)
        source = VECTOR_DOCS / node["source"]
        self.dorm = Hit(1, node["label"], "", source.read_text(encoding="utf-8")[:24000], score=0.6)
        self.dorm_collection = node["collection"]

    def retrieve(self, _question, collection=None):
        return [self.dorm] if collection == self.dorm_collection else self.retrieve_articles((22, 24, 34, 17))

    def retrieve_articles(self, articles):
        return [self.hits[a] for a in articles]


@pytest.fixture(autouse=True)
def _real_catalog(_isolated_settings, _isolated_documents, monkeypatch):
    # conftest cô lập danh mục tuyến; bộ này cần danh mục thật (chỉ đọc) và bước phân loại tuyến có web.
    monkeypatch.setattr(settings, "vector_docs_dir", str(VECTOR_DOCS))
    monkeypatch.setattr(settings, "web_search_enabled", True)


@pytest.fixture(scope="module")
def graph():
    assert urlsplit(settings.proxy_llm_url).hostname in {"localhost", "127.0.0.1", "::1"}, "Chỉ chạy qua proxy local"
    assert settings.proxy_llm_key, "Cần PROXY_LLM_KEY để chạy bộ test live"
    return build_chat_graph(
        ThrottledAfcLLM(GeminiClient.from_settings()), InMemorySaver(), Documents(), decision_llm=GeminiClient.for_decisions()
    )


@pytest.fixture
def chat(graph):
    thread = str(uuid.uuid4())

    def say(question, routes=None):
        config = {"configurable": {"thread_id": thread, "allowed_routes": routes}}
        reply = graph.invoke({"messages": [HumanMessage(content=question)]}, config)["messages"][-1]
        return reply, normalize(str(reply.content))

    return say


def test_reported_conversation_gives_only_the_highest_rank_and_minimum_credits(chat):
    first, _ = chat("Tôi muốn tính điểm tbctl để coi loại tốt nghiệp")
    assert first.additional_kwargs["route"] == "agent" and "?" in first.content
    reply, answer = chat(FACTS)
    assert "tối đa là 3,58" in answer and "loại giỏi" in answer, answer
    assert "| C+ | 7 | 10 | 20 |" in reply.content and "| D | 24 | 29 | 36 |" in reply.content, reply.content
    assert not LOWER_RANKS.search(answer), answer


@pytest.mark.parametrize("rank,possible", [("xuất sắc", False), ("giỏi", True)])
def test_asked_rank_is_answered_without_lower_ranks(chat, rank, possible):
    reply, answer = chat(f"{FACTS}. Mình có thể tốt nghiệp loại {rank} không?")
    verdict = "có thể" if possible else "không thể"
    assert f"bạn {verdict} đạt ngưỡng" in answer and f"loại {rank}" in answer, answer
    assert "loại giỏi" in answer and "| C+ | 7 | 10 | 20 |" in reply.content, reply.content
    assert not LOWER_RANKS.search(answer), answer


def test_follow_up_explanation_keeps_the_computed_numbers(chat):
    chat(FACTS)
    _, answer = chat("Vì sao với 3,4 và 110 chỉ như vậy mình không thể đạt loại xuất sắc?")
    assert "3,58" in answer and ("3,60" in answer or "3,6" in answer), answer


def test_english_question_is_answered_in_english_with_the_same_numbers(chat):
    reply, _ = chat(
        "My program has 136 graded credits. I have completed 95 graded credits with a cumulative GPA of 3.4 on the 4.0 scale. "
        "Both numbers already exclude condition courses. What is the highest graduation rank I can get?"
    )
    text = str(reply.content)
    assert re.search(r"3[.,]58", text), text
    assert re.search(r"\b(?:you|your|credits)\b", text), text
    assert not re.search(r"tín chỉ|điểm|bạn", text), text
    assert re.search(r"C\+\D+7\D+10\D+20", text), text


def test_english_question_about_a_specific_rank_is_not_answered_in_vietnamese(chat):
    reply, _ = chat(
        "My program has 136 graded credits. I have completed 95 graded credits with a cumulative GPA of 3.4, both without condition "
        "courses. Can I graduate with the Excellent rank (3.60)?"
    )
    text = str(reply.content)
    assert re.search(r"3[.,]58", text) and not re.search(r"tín chỉ|điểm|bạn", text), text


@pytest.mark.parametrize("follow_ups", [
    ["Nộp bằng tiếng anh như nào", "Nộp chứng chỉ tiếng anh thay thế", "Nộp chứng chỉ tiếng anh thay thế thì làm thế nào"],
    ["Điều kiện tốt nghiệp là gì?"],
])
def test_topic_change_after_a_projection_does_not_repeat_it(chat, follow_ups):
    chat("Chương trình 151 tín chỉ, mình đã học 100 tín chỉ với ĐTBCTL 3,2. Cả hai đều là tín chỉ tính điểm. Mình có thể tốt nghiệp loại xuất sắc không?")
    for question in follow_ups:
        reply, answer = chat(question)
        assert "3,47" not in answer and "TC A ít nhất" not in reply.content, reply.content
        assert re.search(r"chứng chỉ|tiếng anh|ngoại ngữ|điều kiện|phòng đào tạo", answer), answer


def test_dormitory_document_is_not_mixed_with_the_academic_regulation(chat):
    reply, answer = chat("Ký túc xá có cho nấu ăn trong phòng không?", routes=[DORM])
    assert reply.additional_kwargs["route"] == "agent", reply.content
    searched = {(s.get("args") or {}).get("document") for s in reply.additional_kwargs["trace"] if s.get("tool") == "search_documents"}
    assert searched - {"", None} <= {DORM}, searched
    assert "nấu" in answer, answer
    assert "3266" not in answer and "đtbctl" not in answer, answer


def test_assistant_introduces_the_enabled_sources(chat):
    reply, answer = chat("Bạn hỗ trợ được những tài liệu nào vậy, kể ra cho mình với?")
    # Gatekeeper có thể xếp vào smalltalk (câu trả lời cố định) hoặc để Agent liệt kê tài liệu đang bật.
    assert reply.additional_kwargs["route"] in {"smalltalk", "agent"}, reply.content
    assert "quy chế" in answer, answer
    assert "liên thông" not in answer, answer  # tuyến đang tắt
