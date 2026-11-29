"""Recognize common GPA projections whose inputs can be read without a model."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.services.chat.suggested import normalize
from app.services.chat.text import message_text
from app.services.grades import GPA_EXCLUSION_QUESTION, GpaFacts, analyze, format_projection

_UNIT = r"(?:tín chỉ|chỉ|tc)\b"
_CREDITS = rf"(?<![\d.,])(\d{{1,4}})\s*{_UNIT}"
_SCORE = r"([0-4](?:[.,]\d{1,3})?)(?!\d|[.,]\d)"
_GRADED = r"(?:được )?tính (?:điểm|vào đtbctl)\b"
_RANK = r"xuất sắc|giỏi|khá|trung bình"
_GPA = r"(?:đtbctl|gpa|điểm\s*(?:tb|trung bình(?: chung)?)(?: tích lũy)?)"
_CONDITION = r"(?:học phần điều kiện|môn điều kiện|tín chỉ điều kiện)"
_NOT_GRADED = r"không tính (?:vào )?(?:điểm|đtbctl)"
_EXCLUDED = rf"(?:{_CONDITION}|điểm [fm]\b|{_NOT_GRADED})"
_EXCLUDED_WITH_CREDITS = rf"(?:{_EXCLUDED}|điều kiện\b)"
_PROGRAM_EXCLUDED = rf"(?:{_CONDITION}|điều kiện\b|{_NOT_GRADED})"
_EXCLUSION = re.compile(_EXCLUDED)
_DONE_SCOPE = rf"(?:trong\s+\d+\s*{_UNIT}(?:\s+(?:đó|đầu|đã học))?|(?:trong\s+)?phần đã học)"
_TOTAL = re.compile(
    rf"\b(?:chương trình(?: đào tạo)?|ctđt|ct|tổng cộng|tổng khối lượng)\s*(?:của mình |của tôi )?(?:có |gồm |là |:\s*)?{_CREDITS}"
    rf"(?!\s*(?:là |thuộc )?{_EXCLUDED})"
)
_DONE = re.compile(
    rf"\b(?:(?:đã học|đã tích lũy|đã hoàn thành|tích lũy được)\s*(?:được )?{_CREDITS}|trong\s+{_CREDITS}\s+đã học\b)"
)
_PAIR = re.compile(rf"\b(\d{{1,4}})(?:\s*{_UNIT})?\s*(?:/|trên)\s*{_CREDITS}")
_CURRENT_GPA = re.compile(
    rf"\b{_GPA}\b(?:\s+(?:trên thang (?:điểm )?4|của (?:mình|tôi)|hiện tại)){{0,3}}\s*(?:là\s+|[:=]\s*)?{_SCORE}"
)
_TARGET = re.compile(rf"\b(?:đạt|lên|giữ|tốt nghiệp|lấy bằng)\s*(?:được )?(?:loại )?({_RANK})\b")
_TARGET_SCORE = re.compile(rf"\b(?:mục tiêu(?: điểm)?|mốc(?: mục tiêu)?|đạt(?: được)?(?: mốc)?)\s*(?:là |[:=]\s*)?{_SCORE}")
_COUNTED_DONE = re.compile(rf"\b{_UNIT}\s+(?:đã học|đã tích lũy)\s+{_GRADED}\s*(?:là |[:=]\s*)?(\d{{1,4}})\b(?![.,]\d)")
_COUNTED_TOTAL = re.compile(
    rf"\b(?:tổng (?:số )?)?{_UNIT}\s+(?:(?:của )?(?:toàn )?chương trình|toàn khóa)\s+{_GRADED}\s*(?:là |[:=]\s*)?(\d{{1,4}})\b(?![.,]\d)"
)
_GRADED_TAIL = re.compile(rf"\s+{_GRADED}")
_COUNTED_REMAINING = re.compile(rf"\bcòn (?:lại |phải học )?{_CREDITS}\s+{_GRADED}")
_EXCLUDED_DONE = re.compile(rf"\b{_DONE_SCOPE}\s*[,;:]?\s*(?:có |gồm(?: cả)? )?{_CREDITS}\s*(?:là |thuộc )?{_EXCLUDED_WITH_CREDITS}")
_EXCLUDED_TOTAL = re.compile(
    rf"\b(?:(?:cả|toàn bộ) chương trình(?:\s+\d{{1,4}}\s*{_UNIT})?\s+(?:cũng\s+)?có\s+(?:đúng\s+)?"
    rf"{_CREDITS}\s*(?:là )?{_PROGRAM_EXCLUDED}"
    rf"|tổng\s+{_UNIT}\s*{_PROGRAM_EXCLUDED}\s*của (?:(?:cả|toàn bộ) )?chương trình (?:cũng )?(?:là |:\s*)?(\d{{1,4}})\b(?![.,]\d))"
)
_INCLUDED = re.compile(rf"\b{_DONE_SCOPE}\b[^?]{{0,100}}\b(?:có|gồm|tính)\b")
_INCLUDED_DONE = re.compile(
    rf"\b(?:{_DONE_SCOPE}|đã học\s+\d{{1,4}}\s*{_UNIT})[,\s]+(?:đã\s+)?"
    rf"(?:có(?: cả)?|gồm(?: cả)?|bao gồm|tính (?:cả|luôn))\s+(?:các\s+)?{_EXCLUDED}"
)
_COUNTED_BOTH = re.compile(r"\bcả hai(?: số)?(?: đều)? là (?:số )?(?:tín chỉ|tc) (?:được )?tính điểm\b")
_ASK = re.compile(r"có thể|có đạt|không$|liệu|tối đa|cao nhất|cần|chắc chắn|còn lại|mục tiêu|dự phóng|muốn đạt|tính giúp")
_MAXIMUM = re.compile(r"tối đa|cao nhất")
_OTHER_TOPIC = re.compile(r"học bổng|học phí|liên thông|vừa làm vừa học|kỷ luật|cải thiện|ký túc xá|đtbchk")
_OTHER_PROJECTION_TOPIC = re.compile(rf"{_OTHER_TOPIC.pattern}|điểm f\b")
_BARE_EXCLUDED_COUNT = re.compile(
    r"(?:(?:có|là|(?:bao )?gồm(?: có| cả)?)\s+)?(\d{1,4})(?:\s*(?:t[íi]nh? chỉ|chỉ|tc))?"
    r"(?:\s+(?:điều kiện|học phần điều kiện|(?:k|không) tính(?: vào đtbctl)?))?(?:\s+trong đó)?"
    r"(?:\s+(?:á|ạ|nhé|nha|thôi))?(?:\s*[,;.]\s*(?:k|không) có (?:môn )?điểm [fm])*"
)
_CONDITION_COUNT = re.compile(rf"tổng(?: số)? (?:các )?{_CONDITION} (?:là|có) {_CREDITS}")
_PROGRAM_INCLUDES_CONDITIONS = re.compile(
    rf"(?:tổng (?:cả )?chương trình )?(\d{{1,4}})(?:\s*{_UNIT})? (?:là )?(?:đã )?"
    rf"(?:bao gồm|gồm(?: cả)?|có(?: cả)?|tính cả) (?:các )?{_CONDITION}"
)
_EXCLUDED_THEN_DONE = re.compile(
    rf"\b{_CREDITS}\s+(?:{_EXCLUDED}|điều kiện|(?:k|không) tính(?:\s+(?:tín chỉ|chỉ) điều kiện)?)"
    rf"\s+(?:đã\s+)?(?:tính vào|nằm trong|thuộc)\s+{_CREDITS}(?:\s+(?:đó|đã học|đầu))?"
)

GPA_PENDING_KEY = "gpa_projection_pending"
GPA_SCOPE_QUESTION = "Số tín chỉ bạn vừa nêu là trong phần đã học hay trong cả chương trình?"
_CREDIT_INTRO = "Mình cần xác nhận số tín chỉ được tính điểm trung bình chung tích lũy (ĐTBCTL) theo Điều 24."
_CREDIT_HELP = "Bạn có thể đối chiếu bảng điểm hoặc khung chương trình. Nếu gửi danh sách môn và số tín chỉ, mình sẽ giúp bạn xác định."
_CREDIT_QUESTIONS = {
    "excluded_done": "Trong phần đã học, có bao nhiêu tín chỉ không tính vào ĐTBCTL?",
    "excluded_total": "Trong tổng tín chỉ chương trình đã nêu, có bao nhiêu tín chỉ không tính vào ĐTBCTL?",
}
_INCLUSION_FIELDS = {"excluded_done": "included_done", "excluded_total": "included_total"}
_YES = re.compile(rf"có(?: (?:rồi|tính cả|gồm|bao gồm))?(?:[, ]+(?:{_EXCLUDED}|môn bị điểm f))?(?: (?:ạ|nha|nhé))?")
_NO = re.compile(r"(?:k|không(?: (?:có|gồm|bao gồm|tính các môn đó))?|chưa(?: (?:gồm|bao gồm|tính các môn đó))?|đã loại (?:hết|rồi))(?: (?:ạ|nha|nhé))?")
_UNSURE = re.compile(r"(?:mình |tôi )?(?:không biết|chưa rõ|không chắc)(?: (?:ạ|nha|nhé))?")


@dataclass(frozen=True)
class GpaReply:
    text: str
    pending: GpaFacts | None = None


def ask_for_gpa_credits(facts: GpaFacts) -> GpaReply:
    if facts.excluded_done is None:
        label = f"Trong phần đã học ({facts.done_credits:g} tín chỉ)"
        courses = "môn bị điểm F, học phần điều kiện hoặc môn điểm M"
        if facts.included_done:
            question = f"{label}, bạn gửi tên và số tín chỉ của các {courses} đã tính vào số này nhé. Nếu biết tổng thì gửi tổng cũng được."
        else:
            question = f"{label}, bạn có tính cả tín chỉ của {courses} không?"
    else:
        label = f"Trong {facts.total_credits:g} tín chỉ của chương trình"
        question = f"{label}, có bao nhiêu tín chỉ thuộc học phần điều kiện?"
        if not facts.included_total:
            question += " Nếu tổng này đã loại các học phần điều kiện, bạn cho mình biết nhé."
    return GpaReply(_CREDIT_INTRO + "\n\n" + question, facts)


def _pending_facts(message: AIMessage) -> GpaFacts | None:
    data = message.additional_kwargs.get(GPA_PENDING_KEY)
    if not isinstance(data, dict):
        return None
    try:
        return GpaFacts(**data)
    except TypeError:
        return None


def credit_followup(history: Sequence[BaseMessage]) -> dict[str, int | bool] | None:
    """Bind a credit count only to the immediately preceding GPA question."""
    if len(history) < 2 or not isinstance(history[-2], AIMessage) or not isinstance(history[-1], HumanMessage):
        return None
    previous = history[-2]
    facts = _pending_facts(previous)
    asked_scope = None
    if facts is not None:
        missing = [field for field in _CREDIT_QUESTIONS if getattr(facts, field) is None]
        # Stored replies can use an older version of the clarification wording.
        clarification = message_text(previous).removeprefix(_CREDIT_HELP + "\n\n")
        if missing and clarification.startswith(_CREDIT_INTRO + "\n\nTrong "):
            asked_scope = missing[0]
    elif message_text(previous).partition("\n\n")[0] == GPA_EXCLUSION_QUESTION.partition("\n\n")[0]:
        missing = list(_CREDIT_QUESTIONS)
    else:
        # A clarification saved before GPA state was added still has the fixed server wording.
        lines = message_text(previous).removeprefix(_CREDIT_INTRO + "\n\n").splitlines()
        questions = {f"- {question}": field for field, question in _CREDIT_QUESTIONS.items()}
        if not lines or any(line not in questions for line in lines) or not message_text(previous).startswith(_CREDIT_INTRO):
            return None
        missing = [questions[line] for line in lines]

    text = normalize(message_text(history[-1]))
    if _OTHER_TOPIC.search(text) or _credit_projection_request(text):
        return None
    updates: dict[str, int | bool] = {}
    if facts is not None:
        if _COUNTED_BOTH.search(text):
            return {"excluded_done": 0, "excluded_total": 0}
        for field, labeled, raw in (("done", _COUNTED_DONE, _DONE), ("total", _COUNTED_TOTAL, _TOTAL)):
            counted = _counted_credits(labeled, raw, text)
            if counted is not None:
                updates[f"{field}_credits"] = counted
                updates[f"excluded_{field}"] = 0
    for field, pattern in (("excluded_done", _EXCLUDED_DONE), ("excluded_total", _EXCLUDED_TOTAL)):
        count = _capture(pattern, text)
        if count is not None and field not in updates:
            updates[field] = int(count)
    if not updates and facts is not None:
        trailing_scope = _EXCLUDED_THEN_DONE.search(text)
        if trailing_scope and int(trailing_scope[2]) == facts.done_credits:
            updates["excluded_done"] = int(trailing_scope[1])
    if updates:
        return updates
    if asked_scope == "excluded_total" and facts is not None:
        program = _PROGRAM_INCLUDES_CONDITIONS.fullmatch(text)
        if program and int(program[1]) == facts.total_credits:
            return {"included_total": True}
    if asked_scope is not None and facts is not None and not getattr(facts, _INCLUSION_FIELDS[asked_scope]):
        if _YES.fullmatch(text):
            return {_INCLUSION_FIELDS[asked_scope]: True}
        if _NO.fullmatch(text):
            return {asked_scope: 0}
    if len(history) >= 3 and isinstance(history[-3], HumanMessage) and message_text(previous) == GPA_SCOPE_QUESTION:
        count = _BARE_EXCLUDED_COUNT.fullmatch(normalize(message_text(history[-3])))
        if count:
            if re.fullmatch(r"(?:trong )?phần (?:đã )?học", text):
                return {"excluded_done": int(count[1])}
            if re.fullmatch(r"(?:trong )?(?:cả|toàn bộ) chương trình", text):
                return {"excluded_total": int(count[1])}
    bare = _BARE_EXCLUDED_COUNT.fullmatch(text) or _CONDITION_COUNT.fullmatch(text)
    if bare and missing:
        if asked_scope is not None:
            return {asked_scope: int(bare[1])}
        return {missing[0]: int(bare[1])} if len(missing) == 1 else {}
    return None


def resume_gpa_projection(history: Sequence[BaseMessage]) -> GpaReply | None:
    if len(history) < 2 or not isinstance(history[-2], AIMessage):
        return None
    facts = _pending_facts(history[-2])
    if facts is None:
        return None
    updates = credit_followup(history)
    if updates is None:
        if isinstance(history[-1], HumanMessage) and _UNSURE.fullmatch(normalize(message_text(history[-1]))):
            clarification = ask_for_gpa_credits(facts)
            return GpaReply(f"{_CREDIT_HELP}\n\n{clarification.text}", facts)
        return None
    if not updates:
        return GpaReply(GPA_SCOPE_QUESTION, facts)
    updated = replace(facts, **updates)
    if updated.missing_exclusion_count or updated.assumed_all_counted:
        return ask_for_gpa_credits(updated)
    result = analyze(updated)
    if result is None:
        return GpaReply("Số tín chỉ không tính điểm bạn vừa nêu chưa khớp với số đã xác nhận. Bạn kiểm tra lại giúp mình nhé.", facts)
    return GpaReply(format_projection(updated, result))


def _capture(pattern: re.Pattern, text: str) -> str | None:
    match = pattern.search(text)
    return next((value for value in match.groups() if value is not None), None) if match else None


def _counted_credits(labeled: re.Pattern, raw: re.Pattern, text: str) -> int | None:
    label = labeled.search(text)
    if label:
        return int(label[1])
    for match in raw.finditer(text):
        if _GRADED_TAIL.match(text, match.end()):
            return int(next(value for value in match.groups() if value is not None))
    return None


def _credit_projection_request(text: str) -> bool:
    return bool(_CURRENT_GPA.search(text) and _ASK.search(text) and (_TARGET.search(text) or _TARGET_SCORE.search(text) or _MAXIMUM.search(text)))


def _exclusion_update(text: str) -> bool:
    return bool(_EXCLUSION.search(text) and (_INCLUDED.search(text) or _EXCLUDED_DONE.search(text) or _EXCLUDED_TOTAL.search(text)))


def projection_answer(history: Sequence[BaseMessage]) -> str | GpaReply | None:
    """Use recent student statements and leave unfamiliar or mixed questions to the regular route."""
    humans = [message_text(message) for message in history if isinstance(message, HumanMessage)][-6:]
    if not humans:
        return None
    question_count = humans[-1].count("?")
    latest = normalize(humans[-1])
    if _OTHER_PROJECTION_TOPIC.search(latest) or question_count > 1:
        return None

    update = _exclusion_update(latest)
    if _credit_projection_request(latest):
        context = [latest]
    elif update and question_count == 0:
        # An intervening unrelated question starts a new topic.
        context = [latest]
        for previous in reversed(humans[:-1]):
            text = normalize(previous)
            if _OTHER_PROJECTION_TOPIC.search(text) or not (_credit_projection_request(text) or _exclusion_update(text)):
                break
            context.insert(0, text)
            if _credit_projection_request(text):
                break
    else:
        return None

    total = done = gpa = rank = target = excluded_done = excluded_total = None
    exclusion_mentioned = any(_EXCLUSION.search(text) for text in context)
    included_done = any(_INCLUDED_DONE.search(text) for text in context)
    for text in context:
        pair = _PAIR.search(text)
        total = _capture(_TOTAL, text) or (pair[2] if pair else total)
        done = _capture(_DONE, text) or (pair[1] if pair else done)
        gpa = _capture(_CURRENT_GPA, text) or gpa
        rank = _capture(_TARGET, text) or rank
        target = _capture(_TARGET_SCORE, text) or target
        # A new disclosure in the already-completed credits must not reuse an older estimate for that part.
        if _INCLUDED.search(text) and _EXCLUSION.search(text):
            excluded_done = None
        if _COUNTED_BOTH.search(text) or (pair and _GRADED_TAIL.match(text, pair.end())):
            excluded_done = excluded_total = "0"
        excluded_done = _capture(_EXCLUDED_DONE, text) or excluded_done
        excluded_total = _capture(_EXCLUDED_TOTAL, text) or excluded_total
        counted_done = _counted_credits(_COUNTED_DONE, _DONE, text)
        counted_total = _counted_credits(_COUNTED_TOTAL, _TOTAL, text)
        if counted_done is not None:
            done, excluded_done = str(counted_done), "0"
        if counted_total is not None:
            total, excluded_total = str(counted_total), "0"
            remaining = _capture(_COUNTED_REMAINING, text)
            if counted_done is None and remaining is not None:
                done, excluded_done = str(counted_total - int(remaining)), "0"

    if not (total and done and gpa and (rank or target or any(_MAXIMUM.search(text) for text in context))):
        if exclusion_mentioned and (excluded_done is None or excluded_total is None):
            return GPA_EXCLUSION_QUESTION
        return None

    facts = GpaFacts(
        total_credits=int(total),
        done_credits=int(done),
        current_gpa=float(gpa.replace(",", ".")),
        target_gpa=float(target.replace(",", ".")) if target is not None else None,
        target_rank=rank,
        excluded_done=int(excluded_done) if excluded_done is not None else None,
        excluded_total=int(excluded_total) if excluded_total is not None else None,
        included_done=included_done,
    )
    if facts.missing_exclusion_count or facts.assumed_all_counted:
        return ask_for_gpa_credits(facts)
    result = analyze(facts)
    if result is None:
        return "Số tín chỉ hoặc điểm trung bình chưa khớp. Bạn kiểm tra lại tổng tín chỉ, số tín chỉ đã học, số tín chỉ không tính điểm và ĐTBCTL trên thang 4 nhé."
    return format_projection(facts, result)
