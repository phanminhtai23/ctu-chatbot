"""Recognize common GPA projections whose inputs can be read without a model."""

import re
from collections.abc import Sequence

from langchain_core.messages import BaseMessage, HumanMessage

from app.services.chat.suggested import normalize
from app.services.chat.text import message_text
from app.services.grades import GPA_EXCLUSION_QUESTION, GpaFacts, analyze, format_projection

_UNIT = r"(?:tín chỉ|chỉ|tc)\b"
_CREDITS = rf"(?<![\d.,])(\d{{1,4}})\s*{_UNIT}"
_RANK = r"xuất sắc|giỏi|khá|trung bình"
_GPA = r"(?:đtbctl|gpa|điểm\s*(?:tb|trung bình(?: chung)?)(?: tích lũy)?)"
_EXCLUDED = r"(?:học phần điều kiện|môn điều kiện|điểm m\b|không tính (?:vào )?(?:điểm|đtbctl))"
_EXCLUSION = re.compile(_EXCLUDED)
_DONE_SCOPE = rf"(?:trong\s+\d+\s*{_UNIT}(?:\s+(?:đó|đầu|đã học))?|(?:trong\s+)?phần đã học)"
_TOTAL = re.compile(
    rf"\b(?:chương trình(?: đào tạo)?|ctđt|ct|tổng cộng)\s*(?:của mình |của tôi )?(?:có |gồm |là |:\s*)?{_CREDITS}"
    rf"(?!\s*(?:là |thuộc )?{_EXCLUDED})"
)
_DONE = re.compile(rf"\b(?:đã học|đã tích lũy|đã hoàn thành|tích lũy được)\s*(?:được )?{_CREDITS}")
_PAIR = re.compile(rf"\b(\d{{1,4}})(?:\s*{_UNIT})?\s*(?:/|trên)\s*{_CREDITS}")
_CURRENT_GPA = re.compile(rf"\b{_GPA}\b\s*(?:hiện tại |của mình |của tôi )?(?:là |:\s*)?([0-4](?:[.,]\d{{1,3}})?)(?!\d|[.,]\d)")
_TARGET = re.compile(rf"\b(?:đạt|lên|giữ|tốt nghiệp)\s*(?:được |loại )?({_RANK})\b")
_EXCLUDED_DONE = re.compile(rf"\b{_DONE_SCOPE}\s*[,;:]?\s*(?:có |gồm(?: cả)? )?{_CREDITS}\s*(?:là |thuộc )?{_EXCLUDED}")
_EXCLUDED_TOTAL = re.compile(
    rf"\b(?:(?:cả|toàn bộ) chương trình có\s+{_CREDITS}\s*(?:là )?{_EXCLUDED}"
    rf"|tổng\s+{_UNIT}\s*{_EXCLUDED}\s*(?:của (?:cả )?chương trình )?(?:là |:\s*)?(\d{{1,4}})\b(?![.,]\d))"
)
_INCLUDED = re.compile(rf"\b{_DONE_SCOPE}\b[^?]{{0,100}}\b(?:có|gồm|tính)\b")
_ASK = re.compile(r"có thể|có đạt|không$|liệu|tối đa|cao nhất|cần|chắc chắn|còn lại")
_MAXIMUM = re.compile(r"tối đa|cao nhất")
_OTHER_TOPIC = re.compile(r"học bổng|học phí|liên thông|vừa làm vừa học|kỷ luật|điểm f\b|cải thiện|ký túc xá|đtbchk")


def _capture(pattern: re.Pattern, text: str) -> str | None:
    match = pattern.search(text)
    return next((value for value in match.groups() if value is not None), None) if match else None


def _credit_projection_request(text: str) -> bool:
    return bool(_CURRENT_GPA.search(text) and _ASK.search(text) and (_TARGET.search(text) or _MAXIMUM.search(text)))


def _exclusion_update(text: str) -> bool:
    return bool(_EXCLUSION.search(text) and (_INCLUDED.search(text) or _EXCLUDED_DONE.search(text) or _EXCLUDED_TOTAL.search(text)))


def projection_answer(history: Sequence[BaseMessage]) -> str | None:
    """Use recent student statements and leave unfamiliar or mixed questions to the regular route."""
    humans = [message_text(message) for message in history if isinstance(message, HumanMessage)][-6:]
    if not humans:
        return None
    question_count = humans[-1].count("?")
    latest = normalize(humans[-1])
    if _OTHER_TOPIC.search(latest) or question_count > 1:
        return None

    update = _exclusion_update(latest)
    if _credit_projection_request(latest):
        context = [latest]
    elif update and question_count == 0:
        # An intervening unrelated question starts a new topic.
        context = [latest]
        for previous in reversed(humans[:-1]):
            text = normalize(previous)
            if _OTHER_TOPIC.search(text) or not (_credit_projection_request(text) or _exclusion_update(text)):
                break
            context.insert(0, text)
            if _credit_projection_request(text):
                break
    else:
        return None

    total = done = gpa = rank = excluded_done = excluded_total = None
    exclusion_mentioned = any(_EXCLUSION.search(text) for text in context)
    for text in context:
        pair = _PAIR.search(text)
        total = _capture(_TOTAL, text) or (pair[2] if pair else total)
        done = _capture(_DONE, text) or (pair[1] if pair else done)
        gpa = _capture(_CURRENT_GPA, text) or gpa
        rank = _capture(_TARGET, text) or rank
        # A new disclosure in the already-completed credits must not reuse an older estimate for that part.
        if _INCLUDED.search(text) and _EXCLUSION.search(text):
            excluded_done = None
        excluded_done = _capture(_EXCLUDED_DONE, text) or excluded_done
        excluded_total = _capture(_EXCLUDED_TOTAL, text) or excluded_total

    if exclusion_mentioned and (excluded_done is None or excluded_total is None):
        return GPA_EXCLUSION_QUESTION
    if not (total and done and gpa and (rank or any(_MAXIMUM.search(text) for text in context))):
        return None

    facts = GpaFacts(
        total_credits=int(total),
        done_credits=int(done),
        current_gpa=float(gpa.replace(",", ".")),
        target_rank=rank,
        excluded_done=int(excluded_done) if excluded_done is not None else None,
        excluded_total=int(excluded_total) if excluded_total is not None else None,
    )
    result = analyze(facts)
    if result is None:
        return "Số tín chỉ hoặc điểm trung bình chưa khớp. Bạn kiểm tra lại tổng tín chỉ, số tín chỉ đã học, số tín chỉ không tính điểm và ĐTBCTL trên thang 4 nhé."
    return format_projection(facts, result)
