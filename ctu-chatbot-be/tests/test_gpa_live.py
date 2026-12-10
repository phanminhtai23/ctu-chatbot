"""Chat GPA với proxy Gemini local. Chạy bằng CTU_RUN_LIVE_GPA=1 và pytest -m live."""

import logging
import os
import re
import uuid
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.core.config import settings
from app.services.chat.graph import build_chat_graph
from app.services.llm.gemini import GeminiClient
from app.services.rag.chunker import split_into_articles
from app.services.rag.store import Hit, default_source_path
from tests.answer_checks import assert_case, normalize
from tests.live_gemini import ThrottledAfcLLM
from tests.rag_cases_gpa import GPA_CHAT_CASES, GPA_CORRECTION, GPA_FIRST_TURN, GPA_LIVE_EXTRA_CASES, GPA_PROJECTION_REMAINDER

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.getenv("CTU_RUN_LIVE_GPA") != "1", reason="Chạy local với CTU_RUN_LIVE_GPA=1"),
]


class GpaRegulations:
    """Cấp các Điều liên quan từ văn bản thật, cố định ngữ cảnh để đo chất lượng tính điểm."""

    def __init__(self):
        chunks = split_into_articles(default_source_path().read_text(encoding="utf-8"))
        self.hits = {
            chunk.article: Hit(chunk.article, chunk.title, chunk.chapter, chunk.text, score=0.8) for chunk in chunks
        }

    def retrieve(self, _question):
        return self.retrieve_articles((22, 24, 34, 17))

    def retrieve_articles(self, articles):
        return [self.hits[article] for article in articles]


@pytest.fixture(scope="module")
def chat_graph_live():
    assert urlsplit(settings.proxy_llm_url).hostname in {"localhost", "127.0.0.1", "::1"}, (
        "PROXY_LLM_URL phải trỏ vào proxy ở máy local"
    )
    assert settings.proxy_llm_key, "Cần PROXY_LLM_KEY để chạy bộ test live"
    return build_chat_graph(
        ThrottledAfcLLM(GeminiClient.from_settings()), InMemorySaver(), GpaRegulations(),
        decision_llm=GeminiClient.for_decisions(),
    )


@pytest.fixture
def chat(chat_graph_live, caplog):
    caplog.set_level(logging.INFO, logger="app.llm")
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    def say(question: str, *, live: bool):
        caplog.clear()
        reply = chat_graph_live.invoke({"messages": [HumanMessage(content=question)]}, config)["messages"][-1]
        requests = [record.getMessage() for record in caplog.records if record.name == "app.llm"]
        if live:
            assert any(
                re.search(r" step=(?:trich_so_lieu|tra_loi) .* status=200$", request) for request in requests
            ), f"Không nhận được phản hồi Gemini cho lượt tính điểm: {requests}\n{reply.content}"
        else:
            assert not requests, f"Lượt dự phóng gọi Gemini: {requests}\n{reply.content}"
        assert reply.additional_kwargs["route"] == "agent", str(reply.content)
        return reply

    return say


@pytest.mark.parametrize("case", GPA_LIVE_EXTRA_CASES + GPA_CHAT_CASES, ids=lambda case: case.id)
def test_grade_results_with_live_gemini(chat, case):
    reply = chat(case.question, live=True)
    if case.article:
        assert case.article in [source["article"] for source in reply.additional_kwargs["retrieved"]]
    assert_case(case, str(reply.content))


def test_live_gemini_recomputes_both_averages_after_grade_correction(chat):
    for case in (GPA_FIRST_TURN, GPA_CORRECTION):
        assert_case(case, str(chat(case.question, live=True).content))


def test_live_projection_confirms_completed_credits_before_program_total(chat):
    first = chat(
        "tôi đã học 50 chỉ, tổng chuongw trình gồm 151 chỉ, hiện được 3.2 tbctl thì có cơ hội tốt nghiệp xuất sắc không",
        live=True,
    )
    first_answer = normalize(str(first.content))
    assert not first.additional_kwargs["tools"], first_answer
    assert "50" in first_answer and "?" in first_answer and "151" not in first_answer, first_answer
    assert "điều kiện" in first_answer and re.search(r"\bf\b", first_answer), first_answer
    assert re.search(r"điểm m|miễn học", first_answer), first_answer

    second = chat("KHÔNG", live=True)
    second_answer = normalize(str(second.content))
    assert not second.additional_kwargs["tools"], second_answer
    assert "151" in second_answer and "điều kiện" in second_answer and "?" in second_answer, second_answer
    assert "môn bị f" not in second_answer and "điểm m" not in second_answer, second_answer

    final = chat("151 chỉ bao gồm 15 tín chỉ học phần điều kiện.", live=True)
    calculations = [tool["result"] for tool in final.additional_kwargs["tools"] if tool["name"] == "project_gpa"]
    assert calculations, final.content
    assert any("50 × 3,20" in result and "136 − 50 = 86" in result for result in calculations), calculations
    final_answer = normalize(str(final.content))
    assert all(number in final_answer for number in ("86", "3,71", "3,83")), final_answer


def test_live_grade_plan_uses_calculated_credit_mix(chat):
    reply = chat(
        "ĐTBCTL của mình là 3,40 trên 85 tín chỉ tính điểm đã học. Chương trình có tổng 136 tín chỉ tính điểm. "
        "Muốn đạt 3,60 thì cần ít nhất bao nhiêu tín chỉ điểm A nếu các tín chỉ còn lại đều B+?",
        live=True,
    )
    plans = [tool["result"] for tool in reply.additional_kwargs["tools"] if tool["name"] == "plan_gpa_grades"]
    assert any("45 tín chỉ A và 6 tín chỉ B+" in plan for plan in plans), reply.content
    answer = normalize(str(reply.content))
    assert re.search(r"\b45\b", answer) and re.search(r"\b6\b", answer), answer


def assert_projection(reply, *, done, total, maximum, remaining=None, rank=None, possible=None, needed=None):
    answer = normalize(str(reply.content))
    assert reply.additional_kwargs["sources"], answer
    assert re.search(rf"tối đa là {re.escape(maximum)}(?!\d|[,.]\d)", answer), answer
    assert f"{done} đã học trên {total} của chương trình" in answer, answer
    if remaining is not None:
        assert f"{remaining} tín chỉ còn lại tính điểm" in answer, answer
    if rank is not None:
        verdict = "có thể" if possible else "không thể"
        assert f"bạn {verdict} đạt ngưỡng" in answer and f"của loại {rank}" in answer, answer
    if needed is not None:
        assert re.search(rf"điểm trung bình tối thiểu ở phần còn lại: (?:≈ )?{re.escape(needed)}/4,00", answer), answer


@pytest.mark.parametrize(
    "done,total,current,rank,maximum,possible,needed",
    [
        (80, 100, "3,50", "xuất sắc", "3,60", True, "4,00"),
        (90, 100, "3,50", "xuất sắc", "3,55", False, None),
        (84, 120, "3,10", "giỏi", "3,37", True, "3,4333"),
        (120, 120, "3,59", "xuất sắc", "3,59", False, None),
    ],
    ids=["exact-cutoff", "below-cutoff", "different-target", "no-credits-left"],
)
def test_projection_uses_confirmed_credits_and_target(chat, done, total, current, rank, maximum, possible, needed):
    reply = chat(
        f"Chương trình {total} tín chỉ, đã học {done} tín chỉ, cả hai đều là tín chỉ tính điểm. "
        f"ĐTBCTL hiện tại {current}. Em có thể tốt nghiệp loại {rank} không?",
        live=False,
    )
    assert_projection(
        reply, done=done, total=total, maximum=maximum, remaining=total - done or None,
        rank=rank, possible=possible, needed=needed,
    )


def test_projection_asks_scope_one_at_a_time_in_student_language(chat):
    first = normalize(str(chat(
        "Chương trình 151 tín chỉ, đã học 100 tín chỉ, ĐTBCTL hiện tại 3,40. Có thể đạt xuất sắc không?", live=False,
    ).content))
    assert "phần đã học (100 tín chỉ)" in first and "môn bị điểm f" in first and "học phần điều kiện" in first, first
    assert "151 tín chỉ" not in first and "tối đa" not in first, first

    second = normalize(str(chat("Có rồi", live=False).content))
    assert "100 tín chỉ" in second and "tên và số tín chỉ" in second, second
    assert "151 tín chỉ" not in second and "tối đa" not in second, second

    third = normalize(str(chat("15 chỉ k tính chỉ điều kiện đã tính vào 100 chỉ đó", live=False).content))
    assert "trong 151 tín chỉ của chương trình" in third and "học phần điều kiện" in third and "tối đa" not in third, third

    reply = chat("15 TÍN CHỈ", live=False)
    assert_projection(reply, done=85, total=136, maximum="3,63", remaining=51, rank="xuất sắc", possible=True, needed="3,9333")


def test_projection_does_not_copy_exclusions_between_scopes(chat):
    chat("Chương trình 120 tín chỉ, đã học 90 tín chỉ, ĐTBCTL 3,20. Em có thể đạt giỏi không?", live=False)
    second = normalize(str(chat("5 tín chỉ", live=False).content))
    assert "trong 120 tín chỉ của chương trình" in second and "tối đa" not in second, second
    reply = chat("Cả chương trình có 12 tín chỉ điều kiện", live=False)
    assert_projection(reply, done=85, total=108, maximum="3,37", remaining=23, rank="giỏi", possible=True, needed="3,20")


def test_projection_derives_completed_credits_from_remainder(chat):
    reply = chat(GPA_PROJECTION_REMAINDER.question, live=False)
    assert_projection(reply, done=72, total=96, maximum="3,63", remaining=24, rank="xuất sắc", possible=True, needed="3,90")


def test_projection_asks_only_for_program_condition_credits_when_total_includes_them(chat):
    first = normalize(str(chat(
        "ví dụ đã học 100 chỉ được 3,4 tbtl trogn tổng số 151 chương trình phải học thì có thể tố nghiệp xuất sắc không ? "
        "100 chỉ học đã bao gồm các tính chỉ điều kiện", live=True,
    ).content))
    assert "100 tín chỉ" in first and "tối đa" not in first, first

    for answer in ("tổng các học phần điều kiện là 15 chỉ", "151 là gồm học phần điều kiện"):
        clarification = normalize(str(chat(answer, live=False).content))
        assert "151 tín chỉ" in clarification and "bao nhiêu tín chỉ thuộc học phần điều kiện" in clarification, clarification
        assert "điểm m" not in clarification and "tối đa" not in clarification, clarification

    reply = chat("15 tín chỉ điều kiện", live=False)
    assert_projection(reply, done=85, total=136, maximum="3,63", remaining=51, rank="xuất sắc", possible=True, needed="3,9333")


def test_projection_calculates_letter_grade_mix_after_informal_credit_answers(chat):
    chat(
        "ví dụ đã học 100 chỉ được 3,4 tbtl trogn tổng số 151 chương trình phải học thì có thể tố nghiệp xuất sắc không ? "
        "100 chỉ học đã bao gồm các tính chỉ điều kiện", live=True,
    )
    clarification = normalize(str(chat("gồm có 15 chỉ điều kiện trong đó á, k có điểm M", live=False).content))
    assert "151 tín chỉ" in clarification and "tối đa" not in clarification, clarification

    reply = chat("gồm 15", live=False)
    assert_projection(reply, done=85, total=136, maximum="3,63", remaining=51, rank="xuất sắc", possible=True, needed="3,9333")
    assert "| B+ | 45 |" in reply.content and "| B | 48 |" in reply.content


def test_projection_can_continue_after_student_says_they_do_not_know(chat):
    chat("Chương trình 120 tín chỉ, đã học 90 tín chỉ, ĐTBCTL 3,25. Có thể đạt xuất sắc không?", live=False)
    unknown = normalize(str(chat("Mình không biết", live=False).content))
    assert "bảng điểm" in unknown and "tối đa" not in unknown, unknown
    next_question = normalize(str(chat("Không có", live=False).content))
    assert "trong 120 tín chỉ của chương trình" in next_question and "tối đa" not in next_question, next_question
    reply = chat("Không", live=False)
    assert_projection(reply, done=90, total=120, maximum="3,44", remaining=30, rank="xuất sắc", possible=False)
