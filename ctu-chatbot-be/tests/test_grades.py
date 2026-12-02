"""Phép tính ĐTBCTL / hạng tốt nghiệp / khả năng đạt mục tiêu: số học chính xác, không phụ thuộc LLM."""

import uuid
from dataclasses import asdict

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.services.chat.gpa_assist import build_gpa_report, build_report_from_extraction, looks_like_gpa_question, parse_facts
from app.services.chat.gpa_projection import GPA_PENDING_KEY, GPA_SCOPE_QUESTION, GpaReply, projection_answer
from app.services.chat.graph import build_chat_graph
from app.services.grades import GpaFacts, _letter_credit_options, analyze, format_projection, format_report, rank_of
from app.services.grades_courses import LETTER_POINTS


def check(**kwargs):
    result = analyze(GpaFacts(**kwargs))
    assert result is not None
    return result


# ---- hạng ----


@pytest.mark.parametrize(
    "gpa,expected",
    [(4.0, "xuất sắc"), (3.60, "xuất sắc"), (3.599, "xuất sắc"), (3.59, "giỏi"), (3.20, "giỏi"), (3.19, "khá"),
     (2.50, "khá"), (2.49, "trung bình"), (2.00, "trung bình"), (1.99, None), (0.0, None)],
)
def test_rank_boundaries_follow_article_34(gpa, expected):
    assert rank_of(gpa) == expected


# ---- ví dụ của sinh viên: 151 TC, đã học 100 TC, ĐTBCTL 3,2 ----


def test_cannot_reach_excellent_from_3_2_with_100_of_151_credits():
    r = check(total_credits=151, done_credits=100, current_gpa=3.2, target_rank="xuất sắc")
    assert r.remaining == 51
    assert r.points_now == pytest.approx(320)
    assert r.max_gpa == pytest.approx(524 / 151)  # 3,4702...
    assert round(r.max_gpa, 2) == 3.47
    assert r.max_rank == "giỏi"
    assert r.target.achievable is False
    assert r.target.needed_average == pytest.approx((3.6 * 151 - 320) / 51)  # 4,38 > 4
    assert r.target.needed_average > 4.0


def test_exactly_reaching_the_threshold_counts_as_possible():
    # 100 TC x 3,4 = 340; 51 TC toàn A -> 544/151 = 3,6026: đủ 3,60 (trường hợp mà LLM nhỏ từng nói "không thể")
    r = check(total_credits=151, done_credits=100, current_gpa=3.4, target_rank="xuất sắc")
    assert r.max_gpa == pytest.approx(544 / 151)
    assert r.target.achievable is True
    assert r.target.needed_average == pytest.approx((3.6 * 151 - 340) / 51)
    assert 3.99 < r.target.needed_average <= 4.0  # gần như phải toàn A


def test_credits_without_grade_points_change_the_answer():
    # 100 TC đã học gồm 30 TC điều kiện; tổng TC điều kiện của chương trình cũng 30 -> C = 70, T = 121
    r = check(total_credits=151, done_credits=100, current_gpa=3.5, target_rank="xuất sắc",
              excluded_done=30, excluded_total=30)
    assert (r.counted_done, r.counted_total, r.remaining) == (70, 121, 51)
    assert r.max_gpa == pytest.approx((70 * 3.5 + 51 * 4) / 121)  # 3,711
    assert r.target.needed_average == pytest.approx((3.6 * 121 - 70 * 3.5) / 51)  # 3,737
    assert r.target.achievable is True


def test_remaining_credits_unchanged_when_excluded_credits_are_all_done():
    r = check(total_credits=151, done_credits=100, current_gpa=3.0, excluded_done=10, excluded_total=10)
    assert r.remaining == 51  # (151-10) - (100-10)


def test_excluded_credits_not_yet_studied_increase_the_remaining_count_correctly():
    # tổng điều kiện 20 nhưng mới học 8 -> phần còn lại tính điểm = (151-20) - (100-8) = 39
    r = check(total_credits=151, done_credits=100, current_gpa=3.0, excluded_done=8, excluded_total=20)
    assert (r.counted_done, r.counted_total, r.remaining) == (92, 131, 39)


def test_graduation_floor_of_2_00_is_the_lowest_plan():
    r = check(total_credits=120, done_credits=100, current_gpa=1.5, target_rank="trung bình")
    assert r.target.threshold == 2.0
    assert r.max_gpa == pytest.approx((150 + 80) / 120)  # 1,92 < 2,00
    assert r.target.achievable is False


def test_all_credits_done_means_final_gpa_is_current():
    r = check(total_credits=120, done_credits=120, current_gpa=3.61, target_rank="xuất sắc")
    assert r.remaining == 0
    assert r.max_gpa == pytest.approx(3.61)
    assert r.target.achievable is True and r.target.needed_average is None


def test_numeric_target_is_supported():
    r = check(total_credits=100, done_credits=50, current_gpa=3.0, target_gpa=3.5)
    assert r.target.needed_average == pytest.approx((3.5 * 100 - 150) / 50)  # 4,0
    assert r.target.achievable is True  # đúng bằng 4,0: phải toàn A


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(total_credits=100, done_credits=120, current_gpa=3.0),  # học nhiều hơn tổng
        dict(total_credits=100, done_credits=50, current_gpa=4.5),  # điểm ngoài thang 4
        dict(total_credits=100, done_credits=50, current_gpa=-1),
        dict(total_credits=100, done_credits=50, current_gpa=3.0, excluded_done=60, excluded_total=10),
        dict(total_credits=0, done_credits=0, current_gpa=3.0),
    ],
)
def test_impossible_inputs_are_rejected(kwargs):
    assert analyze(GpaFacts(**kwargs)) is None


def test_report_has_two_decimals_and_clear_verdict():
    facts = GpaFacts(151, 100, 3.2, target_rank="xuất sắc")
    text = format_report(facts, analyze(facts))
    assert "TỐI ĐA = (320 + 51 x 4,0) / 151 = 3,47" in text
    assert "từ 3,60" in text and "từ 3,20" in text  # không phải 3,6 / 3,2
    assert "kết luận = KHÔNG THỂ" in text
    assert "GIẢ ĐỊNH" in text  # chưa biết số TC điều kiện -> phải nói rõ giả định và hỏi lại


def test_report_without_assumption_when_user_gave_excluded_credits():
    facts = GpaFacts(151, 100, 3.5, target_rank="xuất sắc", excluded_done=30, excluded_total=30)
    text = format_report(facts, analyze(facts))
    assert "GIẢ ĐỊNH" not in text
    assert "kết luận = CÓ THỂ" in text and "3,71" in text and "3,74" in text


def test_projection_lists_minimum_a_credits_for_each_grade():
    facts = GpaFacts(151, 100, 3.4, target_rank="xuất sắc", excluded_done=15, excluded_total=15)
    result = analyze(facts)
    assert result is not None
    reply = format_projection(facts, result)

    for row in ("| B+ | 45 |", "| B | 48 |", "| C+ | 49 |", "| C | 50 |", "| D+ | 50 |", "| D | 50 |"):
        assert row in reply
    assert "trước khi làm tròn" in reply
    assert "**Tối thiểu 45 tín chỉ A**" in reply
    assert reply.index("ĐTBCTL) tối đa là **3,63**") < reply.index("**≈ 3,9333/4,00**") < reply.index("Tín chỉ tính điểm theo Điều 24")


def test_projection_with_rounded_only_target_does_not_offer_unreachable_grade_mix():
    facts = GpaFacts(100, 81, 3.5, target_rank="xuất sắc", excluded_done=0, excluded_total=0)
    result = analyze(facts)
    assert result is not None and result.target.achievable
    reply = format_projection(facts, result)
    assert "chỉ chạm mốc sau khi làm tròn" in reply
    assert "điểm chữ để đạt mốc" not in reply and "tối thiểu ở phần còn lại:** **4,00/4,00**" in reply


@pytest.mark.parametrize("current,done,minimum,detail", [
    (3.5, 90, "4,50", "Vượt mức tối đa 4,00"),
    (4.0, 90, "1,00", "đều đạt từ D trở lên"),
])
def test_projection_always_reports_the_required_average_for_remaining_credits(current, done, minimum, detail):
    facts = GpaFacts(100, done, current, target_rank="xuất sắc", excluded_done=0, excluded_total=0)
    result = analyze(facts)
    assert result is not None
    reply = format_projection(facts, result)
    assert f"tối thiểu ở phần còn lại:** **{minimum}/4,00**" in reply and detail in reply


def test_projection_without_target_only_covers_the_highest_reachable_rank():
    facts = GpaFacts(151, 110, 3.4, excluded_done=15, excluded_total=15)
    result = analyze(facts)
    reply = format_projection(facts, result)
    assert "tối đa là **3,58**" in reply
    assert "cao nhất bạn còn có thể đạt về điểm: loại giỏi" in reply
    assert "≈ 2,7366/4,00" in reply and "đều đạt từ **B** trở lên là đủ" in reply
    assert "| Các tín chỉ khác đạt | TC A ít nhất | TC B+ ít nhất | TC B ít nhất |" in reply
    assert "| C+ | 7 | 10 | 20 |" in reply and "| D | 24 | 29 | 36 |" in reply
    for text in (reply, format_report(facts, result)):
        assert "loại khá" not in text.lower() and "loại trung bình" not in text.lower()
    assert "xuất sắc" not in reply


@pytest.mark.parametrize("rank,done,gpa,present,absent", [
    ("xuất sắc", 95, 3.4, ["không thể", "cao nhất bạn còn có thể đạt về điểm: loại giỏi", "| C+ | 7 | 10 | 20 |"], ["loại khá"]),
    ("xuất sắc", 85, 3.4, ["có thể", "| B+ | 45 |"], ["cao nhất bạn còn", "loại giỏi", "loại khá"]),
    ("khá", 85, 3.0, ["loại khá", "cao nhất bạn còn có thể đạt về điểm: loại"], ["loại trung bình"]),
])
def test_projection_covers_the_asked_rank_and_the_highest_one_only(rank, done, gpa, present, absent):
    facts = GpaFacts(136, done, gpa, target_rank=rank, excluded_done=0, excluded_total=0)
    reply = format_projection(facts, analyze(facts))
    assert all(text in reply for text in present)
    assert not any(text in reply for text in absent)


def test_projection_says_when_no_rank_is_reachable():
    facts = GpaFacts(100, 95, 1.5, excluded_done=0, excluded_total=0)
    reply = format_projection(facts, analyze(facts))
    assert "chưa chạm được mốc **2,00**" in reply
    assert "TỐI ĐA" in format_report(facts, analyze(facts))


@pytest.mark.parametrize("total,done,gpa", [(136, 95, 3.4), (120, 80, 3.0), (136, 85, 2.6), (140, 20, 3.1)])
def test_minimum_credit_table_is_the_true_minimum(total, done, gpa):
    result = analyze(GpaFacts(total, done, gpa, excluded_done=0, excluded_total=0))
    for plan in result.plans:
        if not plan.achievable or plan.guaranteed:
            continue
        table = [[c.strip() for c in l.strip("|").split("|")] for l in _letter_credit_options(result, plan.threshold).splitlines() if l.startswith("|")]
        letters = [h.split()[1] for h in table[0][1:]]
        assert table[2:]
        for rest, *cells in table[2:]:
            for high, cell in zip(letters, cells, strict=True):
                left = total - done
                ok = [
                    n for n in range(left + 1)
                    if LETTER_POINTS[high] > LETTER_POINTS[rest]
                    and done * gpa + n * LETTER_POINTS[high] + (left - n) * LETTER_POINTS[rest] >= plan.threshold * total - 1e-9
                ]
                assert cell == (str(min(ok)) if ok else "-"), (plan.rank, rest, high)


@pytest.mark.parametrize("question,direct", [
    ("Đã học 110 chỉ đã tính luôn 15 chỉ điều kiện, tổng 151 chỉ tính luôn 15 chỉ đk, hiện tại đc 3,4", True),
    ("Đã học 110 chỉ, ĐTBCTL 3,4, học cải thiện thì lên được bao nhiêu?", False),
    ("I finished 110 credits with GPA 3.4, what rank can I get?", False),
])
def test_projection_without_target_is_rendered_by_code_unless_explanation_is_needed(question, direct):
    raw = '{"total_credits": 151, "done_credits": 110, "current_gpa": 3.4, "excluded_done": 15, "excluded_total": 15}'
    report = build_report_from_extraction(raw, question=question)
    assert isinstance(report, GpaReply) is direct
    text = report.text if direct else report
    assert "| C+ | 7 | 10 | 20 |" in text


@pytest.mark.parametrize("extra,direct", [("", True), (', "f_credits": 10', False), (', "severe_discipline": true', False)])
def test_current_gpa_copied_as_final_gpa_does_not_hide_the_projection(extra, direct):
    raw = (
        '{"total_credits": 151, "done_credits": 110, "current_gpa": 3.4, "excluded_done": 15, "excluded_total": 15, '
        '"graduation": {"gpa": 3.4, "total_credits": 151' + extra + "}}"
    )
    report = build_report_from_extraction(raw, question="Đã học 110 chỉ, tổng 151 chỉ, hiện tại 3,4")
    assert isinstance(report, GpaReply) is direct


PROJECTION_QUESTION = (
    "Chương trình 151 tín chỉ, mình đã học 100 tín chỉ với ĐTBCTL 3,2. Cả hai đều là tín chỉ tính điểm. "
    "Mình có thể tốt nghiệp loại xuất sắc không?"
)
STALE_FACTS = (
    '{"total_credits": 151, "done_credits": 100, "current_gpa": 3.2, "target_rank": "xuất sắc", "excluded_done": 0, "excluded_total": 0}'
)


class _StaleLLM:
    """Giả model chép lại số liệu của lượt cũ, đúng như lỗi người dùng báo."""

    def __init__(self):
        self.calls = 0

    def stream(self, messages):
        self.calls += 1
        yield AIMessageChunk(content=STALE_FACTS)


@pytest.mark.parametrize("question", [
    "Nộp bằng tiếng anh như nào", "Nộp chứng chỉ tiếng anh thay thế", "Nộp chứng chỉ tiếng anh thay thế thì làm thế nào",
    "Chứng chỉ B1 có đủ để tốt nghiệp không", "TOEIC 600 thì được miễn mấy tín chỉ", "mình chỉ muốn hỏi lịch học",
    "Điều kiện tốt nghiệp là gì", "Học phí 1 tín chỉ bao nhiêu", "Mỗi học kỳ được đăng ký tối đa bao nhiêu tín chỉ",
    "Học bổng giỏi cần gì", "Điều 34 nói gì về tốt nghiệp", "???", "Đúng r", "Cảm ơn bạn", "Thủ tục xét tốt nghiệp thế nào",
])
def test_unrelated_question_after_a_projection_never_repeats_the_old_calculation(question):
    llm = _StaleLLM()
    history = [HumanMessage(content=PROJECTION_QUESTION), AIMessage(content="Không thể..."), HumanMessage(content=question)]
    report = build_gpa_report(llm, history)
    assert report == "" and llm.calls == 0, report


@pytest.mark.parametrize("question", ["Mình bị kỷ luật thì sao?", "Mình chưa từng bị cảnh báo học tập"])
def test_rule_question_without_numbers_does_not_bring_back_the_old_projection(question):
    history = [HumanMessage(content=PROJECTION_QUESTION), AIMessage(content="Không thể..."), HumanMessage(content=question)]
    assert build_gpa_report(_StaleLLM(), history) == ""


@pytest.mark.parametrize("question", [
    "Vậy mình đạt loại giỏi được không", "Cần bao nhiêu tín chỉ A nữa", "Thế cao nhất mình được loại gì", "Tính lại giúp mình",
    "Giờ mình học được 110 chỉ, 3,3 rồi",
])
def test_real_follow_up_calculation_still_works(question):
    history = [HumanMessage(content=PROJECTION_QUESTION), AIMessage(content="Không thể..."), HumanMessage(content=question)]
    assert isinstance(build_gpa_report(_StaleLLM(), history), GpaReply)


# ---- trích số liệu từ LLM ----


def test_parse_facts_accepts_code_fences_and_decimal_commas():
    raw = '```json\n{"total_credits": 151, "done_credits": "100", "current_gpa": "3,2", "target_rank": "Xuất sắc", "excluded_done": null}\n```'
    facts = parse_facts(raw)
    assert facts == GpaFacts(151, 100, 3.2, None, "xuất sắc", None, None)


@pytest.mark.parametrize(
    "raw", ["", "không có số liệu", '{"total_credits": 151}', '{"total_credits": null, "done_credits": 1, "current_gpa": 3}', "[1, 2]"]
)
def test_parse_facts_returns_none_without_core_numbers(raw):
    assert parse_facts(raw) is None


def test_gate_requires_keyword_and_digit():
    assert looks_like_gpa_question([HumanMessage(content="Chương trình 151 chỉ, đã học 100 chỉ, điểm tb 3.2")])
    assert not looks_like_gpa_question([HumanMessage(content="Điểm trung bình chung tích lũy là gì?")])  # không có số
    assert not looks_like_gpa_question([HumanMessage(content="Học phí 2 học kỳ liên tiếp thì sao?")])  # không có từ khoá điểm


def test_gpa_extraction_gate_skips_a_new_topic_but_accepts_an_answer_with_a_number():
    earlier = HumanMessage(content="Chương trình 151 TC, đã học 100 TC, ĐTBCTL 3,4.")
    assert not looks_like_gpa_question([earlier, HumanMessage(content="Cho mình hỏi cách đổi email sinh viên?")])
    assert looks_like_gpa_question([earlier, HumanMessage(content="3")])


class ScriptedLLM:
    """Lượt gọi đầu (trích số liệu) trả JSON; lượt sau (trả lời) ghi lại prompt hệ thống."""

    def __init__(self, extraction: str):
        self.extraction = extraction
        self.calls: list[list[BaseMessage]] = []

    def stream(self, messages):
        self.calls.append(list(messages))
        is_extraction = "bộ trích xuất số liệu" in str(messages[0].content)
        yield AIMessageChunk(content=self.extraction if is_extraction else "ok")


def test_graph_answers_directly_after_extracting_all_projection_inputs():
    llm = ScriptedLLM('{"total_credits": 151, "done_credits": 100, "current_gpa": 3.2, "target_rank": "xuất sắc", '
                      '"excluded_done": 0, "excluded_total": 0}')
    graph = build_chat_graph(llm, InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    question = "Toàn khóa 151 TC, đã học 100 TC, cả hai đều là số TC tính điểm. ĐTBCTL 3,2 có đạt xuất sắc không?"
    reply = graph.invoke({"messages": [HumanMessage(content=question)]}, config)["messages"][-1]

    assert len(llm.calls) == 1
    assert "tối đa là **3,47**" in reply.content and "**không thể**" in reply.content


@pytest.mark.parametrize("question", [
    "ĐTBCTL hiện tại: 3,4. Tín chỉ đã học được tính điểm: 85. Tổng tín chỉ toàn chương trình được tính điểm: 136. Mốc mục tiêu: 3,60.",
    "ĐTBCTL 3,4, đã học 85 tín chỉ tính điểm trên chương trình 136 tín chỉ tính điểm. Có thể đạt mốc 3,60 không?",
    "ĐTBCTL 3,4, đã học 85/136 tín chỉ tính điểm. Có thể đạt mốc 3,60 không?",
])
def test_projection_uses_four_directly_stated_inputs(question):
    answer = projection_answer([HumanMessage(content=question)])
    assert isinstance(answer, str)
    assert "tối đa là **3,63**" in answer and "đạt mục tiêu **3,60/4,00**" in answer
    assert "**85** đã học trên **136**" in answer and "**51 tín chỉ còn lại tính điểm**" in answer


def test_projection_can_replace_raw_credits_with_counted_credits_supplied_later():
    llm = ScriptedLLM("")
    graph = build_chat_graph(llm, InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    first = HumanMessage(content="Chương trình 151 tín chỉ, đã học 100 tín chỉ, ĐTBCTL 3,4. Có thể đạt xuất sắc không?")
    initial = graph.invoke({"messages": [first]}, config)["messages"][-1]
    assert GPA_PENDING_KEY in initial.additional_kwargs

    followup = HumanMessage(content="Đã học 85 tín chỉ tính điểm. Tổng tín chỉ toàn chương trình được tính điểm: 136.")
    reply = graph.invoke({"messages": [followup]}, config)["messages"][-1]
    assert "**85** đã học trên **136**" in reply.content and "tối đa là **3,63**" in reply.content
    assert GPA_PENDING_KEY not in reply.additional_kwargs and llm.calls == []


def test_graph_skips_extraction_for_ordinary_questions():
    llm = ScriptedLLM("{}")
    graph = build_chat_graph(llm, InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    graph.invoke({"messages": [HumanMessage(content="Học kỳ 1 bắt đầu tuần nào?")]}, config)
    assert len(llm.calls) == 1
    assert "đã tính bằng máy tính, chính xác" not in str(llm.calls[0][0].content)


def test_graph_survives_garbage_extraction():
    llm = ScriptedLLM("xin lỗi mình không hiểu")
    graph = build_chat_graph(llm, InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    result = graph.invoke({"messages": [HumanMessage(content="Mình học 100 TC, điểm tb 3.2")]}, config)
    assert result["messages"][-1].content == "ok"
    assert "đã tính bằng máy tính, chính xác" not in str(llm.calls[1][0].content)


def test_extraction_ignores_bot_guesses_and_does_not_assume_missing_credits():
    llm = ScriptedLLM('{"total_credits": 151, "done_credits": 100, "current_gpa": 3.4, "excluded_done": 8}')
    history = [
        HumanMessage(content="Chương trình 151 TC, đã học 100 TC, ĐTBCTL 3,4."),
        AIMessage(content="Tôi đoán tổng có 8 tín chỉ không tính điểm, bạn đạt tối đa 3,92."),
        HumanMessage(content="Trong số đã học có 8 tín chỉ học phần điều kiện."),
    ]
    report = build_gpa_report(llm, history)
    assert "3,92" not in str(llm.calls[0][1].content)
    assert isinstance(report, GpaReply)
    assert "Trong 151 tín chỉ của chương trình" in report.text and "bao nhiêu tín chỉ thuộc học phần điều kiện" in report.text
    assert "điểm M" not in report.text
    assert "Trong phần đã học" not in report.text
    assert "TỐI ĐA" not in report.text


def test_wrapped_extraction_with_ambiguous_condition_credits_asks_without_answer_model():
    llm = ScriptedLLM('{"A": {"total_credits": 151, "done_credits": 100, "current_gpa": 3.4, "target_rank": "xuất sắc"}, '
                      '"graduation": {"gpa": 3.4, "total_credits": 151}}')
    graph = build_chat_graph(llm, InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    history = [
        HumanMessage(content="Đã học 100 chỉ được 3,4 tbtl, tổng 151 chỉ có thể tốt nghiệp xuất sắc không?"),
        HumanMessage(content="có 15 tinh chỉ điều kiện"),
    ]
    result = graph.invoke({"messages": history}, config)

    assert len(llm.calls) == 1
    answer = result["messages"][-1].content
    assert "Trong phần đã học" in answer and "môn bị điểm F" in answer
    assert "tối đa" not in answer and "3,56" not in answer


def test_projection_uses_confirmed_credit_counts_without_asking_again():
    question = (
        "Trong 100 TC đã học có 15 TC học phần điều kiện. Cả chương trình 151 TC cũng có đúng 15 TC "
        "học phần điều kiện, ĐTBCTL hiện tại 3,40. Tính giúp mình có thể đạt xuất sắc không?"
    )
    answer = projection_answer([HumanMessage(content=question)])
    assert answer is not None and "**có thể**" in answer
    assert "(85 × 3,40 + 51 × 4,0) ÷ 136 ≈ **3,63**" in answer


@pytest.mark.parametrize("short_answer", ["15 tín chỉ điều kiện", "15 TÍN CHỈ", "15", "gồm 15"])
def test_gpa_conversation_uses_short_answer_for_the_only_remaining_scope(short_answer):
    llm = ScriptedLLM('{"total_credits": 151, "done_credits": 100, "current_gpa": 3.4, "target_rank": "xuất sắc"}')
    saver = InMemorySaver()
    graph = build_chat_graph(llm, saver)
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    def say(graph, text):
        return graph.invoke({"messages": [HumanMessage(content=text)]}, config)["messages"][-1]

    first = say(graph, "ví dụ đã học 100 chỉ được 3,4 tbtl trogn tổng số 151 chương trình phải học thì có thể tố nghiệp xuất sắc không ? 100 chỉ học đã bao gồm các tính chỉ điều kiện")
    assert "Trong phần đã học" in first.content and "có tính cả" in first.content
    second = say(graph, "15 chỉ k tính chỉ điều kiện đã tính vào 100 chỉ đó")
    assert "Trong phần đã học" not in second.content and "Trong 151 tín chỉ của chương trình" in second.content
    assert second.additional_kwargs[GPA_PENDING_KEY]["excluded_done"] == 15
    assert second.additional_kwargs[GPA_PENDING_KEY]["excluded_total"] is None

    final = say(build_chat_graph(llm, saver), short_answer)
    assert "**có thể**" in final.content and "**3,63**" in final.content and "**≈ 3,9333/4,00**" in final.content
    assert GPA_PENDING_KEY not in final.additional_kwargs
    assert len(llm.calls) == 1


def test_gpa_conversation_from_before_pending_state_uses_answer_to_last_question():
    class EmptyRetriever:
        def retrieve(self, _question, **_kwargs):
            return []

    llm = ScriptedLLM('{"total_credits": 151, "done_credits": 100, "current_gpa": 3.4, "target_rank": "xuất sắc", '
                      '"excluded_done": 15, "excluded_total": null}')
    graph = build_chat_graph(llm, InMemorySaver(), EmptyRetriever())
    config = {"configurable": {"thread_id": str(uuid.uuid4()), "allowed_routes": ["regulation"]}}
    history = [
        HumanMessage(content="Đã học 100 chỉ được 3,4 tbtl trong tổng số 151 chương trình, có thể đạt xuất sắc không?"),
        HumanMessage(content="15 chỉ k tính chỉ điều kiện đã tính vào 100 chỉ đó"),
        AIMessage(content="Mình cần xác nhận số tín chỉ được tính điểm trung bình chung tích lũy (ĐTBCTL) theo Điều 24.\n\n"
                          "- Trong tổng tín chỉ chương trình đã nêu, có bao nhiêu tín chỉ không tính vào ĐTBCTL?"),
        HumanMessage(content="15 TÍN CHỈ"),
    ]
    final = graph.invoke({"messages": history}, config)["messages"][-1]

    assert "**3,63**" in final.content and "**có thể**" in final.content
    assert "Trong tổng tín chỉ của chương trình có 15 tín chỉ không tính vào ĐTBCTL." in llm.calls[0][1].content
    assert len(llm.calls) == 1


@pytest.mark.parametrize(("total_excluded", "counted_total", "maximum"), [(15, 136, "3,63"), (20, 131, "3,61")])
def test_gpa_program_inclusion_requires_its_own_condition_credit_count(total_excluded, counted_total, maximum):
    llm = ScriptedLLM('{"total_credits": 151, "done_credits": 100, "current_gpa": 3.4, '
                      '"target_rank": "xuất sắc", "included_done": true}')
    graph = build_chat_graph(llm, InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    def say(text):
        return graph.invoke({"messages": [HumanMessage(content=text)]}, config)["messages"][-1]

    first = say("ví dụ đã học 100 chỉ được 3,4 tbtl trogn tổng số 151 chương trình phải học thì có thể tố nghiệp xuất sắc không ? "
                "100 chỉ học đã bao gồm các tính chỉ điều kiện")
    assert "môn điểm M" in first.content

    second = say("tổng các học phần điều kiện là 15 chỉ")
    assert "151 tín chỉ" in second.content and "bao nhiêu tín chỉ thuộc học phần điều kiện" in second.content
    assert "điểm M" not in second.content and "tối đa" not in second.content
    assert second.additional_kwargs[GPA_PENDING_KEY]["excluded_done"] == 15

    third = say("151 là gồm học phần điều kiện")
    pending = third.additional_kwargs[GPA_PENDING_KEY]
    assert pending["included_total"] and pending["excluded_total"] is None
    assert "bao nhiêu tín chỉ thuộc học phần điều kiện" in third.content
    assert "điểm M" not in third.content and "tối đa" not in third.content

    final = say(f"Trong toàn bộ chương trình có {total_excluded} tín chỉ điều kiện")
    assert f"**85** đã học trên **{counted_total}**" in final.content
    assert f"tối đa là **{maximum}**" in final.content
    assert GPA_PENDING_KEY not in final.additional_kwargs
    assert len(llm.calls) == 1


def test_gpa_conversation_remembers_count_while_asking_for_its_scope():
    llm = ScriptedLLM("")
    graph = build_chat_graph(llm, InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    facts = GpaFacts(151, 100, 3.4, target_rank="xuất sắc")
    result = graph.invoke({"messages": [
        HumanMessage(content="15 tín chỉ"),
        AIMessage(content=GPA_SCOPE_QUESTION, additional_kwargs={GPA_PENDING_KEY: asdict(facts)}),
        HumanMessage(content="cả chương trình"),
    ]}, config)
    partial = result["messages"][-1]
    assert "Trong phần đã học" in partial.content and "Trong 151 tín chỉ của chương trình" not in partial.content
    assert partial.additional_kwargs[GPA_PENDING_KEY]["excluded_total"] == 15
    assert "**3,63**" in graph.invoke({"messages": [HumanMessage(content="15")]}, config)["messages"][-1].content
    assert llm.calls == []


def test_gpa_asks_if_credits_include_excluded_courses_before_asking_for_amount():
    llm = ScriptedLLM("")
    graph = build_chat_graph(llm, InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    def say(text):
        return graph.invoke({"messages": [HumanMessage(content=text)]}, config)["messages"][-1].content

    first = say("Chương trình 151 tín chỉ, mình đã học 100 tín chỉ, ĐTBCTL 3,4. Mình có thể tốt nghiệp xuất sắc không?")
    assert "100 tín chỉ" in first and "có tính cả tín chỉ của môn bị điểm F" in first
    assert "151 tín chỉ" not in first and "bao nhiêu tín chỉ" not in first
    assert "tên và số tín chỉ" in say("có")
    second = say("3 tín chỉ")
    assert "151 tín chỉ" in second and "học phần điều kiện" in second and "điểm F" not in second and "điểm M" not in second
    answer = say("không")
    assert "**97** đã học trên **151**" in answer and "**3,61**" in answer
    assert llm.calls == []


def test_extraction_failure_does_not_break_the_chat():
    class Boom(ScriptedLLM):
        def stream(self, messages):
            self.calls.append(list(messages))
            if "bộ trích xuất số liệu" in str(messages[0].content):
                raise RuntimeError("429")
            yield AIMessageChunk(content="ok")

    llm = Boom("")
    assert build_gpa_report(llm, [HumanMessage(content="đã học 100 TC, ĐTBCTL 3.2")]) == ""
