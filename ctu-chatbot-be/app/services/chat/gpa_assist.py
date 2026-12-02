"""Hỗ trợ tính điểm và kiểm tra quy định: trích số liệu từ cuộc trò chuyện, tính bằng Python, đưa kết quả vào prompt.

LLM nhỏ hay chia sai (524/151 thành 3,33; 13/6 thành 2,33), so sánh sai (3,60 >= 3,60), sai ở mốc "đúng bằng ngưỡng"
(8/16 TC là 50% chứ không "vượt quá 50%") và viết kết luận ở câu đầu trước khi áp dụng hết các bước. Vì vậy các phép
tính và luật có ngưỡng được làm bằng mã (`grades`, `grades_courses`, `rules`) và LLM chỉ diễn giải kết quả.

Bước trích số liệu tốn thêm MỘT lần gọi LLM nên chỉ chạy khi tin nhắn có vẻ nói về điểm/tín chỉ/quy định có ngưỡng
kèm con số.
"""

import json
import logging
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from math import isfinite
from typing import Protocol

from langchain_core.messages import AIMessageChunk, BaseMessage, HumanMessage, SystemMessage

from app.services.chat.gpa_projection import GPA_SCOPE_QUESTION, GpaReply, ask_for_gpa_credits, credit_followup
from app.services.chat.text import is_english, message_text
from app.services.grades import GpaFacts, analyze, format_projection, format_report
from app.services.grades_courses import CumulativeBaseline, Course, format_courses_answer, format_courses_report, make_course
from app.services.rules import (
    GraduationFacts,
    Student,
    WarningFacts,
    evaluate_graduation,
    evaluate_warning,
    format_graduation,
    format_scholarship,
    format_warning,
    rank_scholarship,
)

logger = logging.getLogger("app.chat")

# Từ khoá về điểm/tín chỉ: cần ít nhất HAI con số mới đáng trích (ví dụ tổng TC và ĐTBCTL).
_KEYWORDS = re.compile(
    r"đtbctl|đtbchk|đtbcnh|điểm\s*(tb|trung bình)|trung bình chung|tích lũy|tín chỉ|\btc\b|\d\s*(?:t[íi]nh?\s+)?chỉ\b|xuất sắc|giỏi|tốt nghiệp",
    re.IGNORECASE,
)
# Từ khoá về quy định có ngưỡng (cảnh báo, học bổng, hạng tốt nghiệp...): một con số là đủ.
_RULE_KEYWORDS = re.compile(
    r"cảnh báo|học bổng|buộc thôi|khiển trách|kỷ luật|rèn luyện|\bđrl\b|\bgpa\b|điểm f|\bf\b|rớt|nợ|hạng tốt nghiệp|tốt nghiệp loại|giảm một mức|đạt loại",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_ARTICLE_REF = re.compile(r"(?:điều|khoản|điểm)\s+\d+\w?", re.IGNORECASE)
_FOLLOW_UP = re.compile(r"tính lại|giữ mức|(?:đều|toàn) (?:đạt |được )?[abcd]\b", re.IGNORECASE)
_SEMESTER_GPA = re.compile(r"\bđtbchk\b|điểm (?:trung bình|tb)(?: chung)? học k[ỳì]|semester (?:gpa|grade point average)", re.IGNORECASE)
_CUMULATIVE_GPA = re.compile(r"\bđtbctl\b|(?:điểm (?:trung bình|tb)(?: chung)?|gpa) tích lũy|cumulative gpa", re.IGNORECASE)
_MIXED_TOPIC = re.compile(r"học bổng|cảnh báo|buộc thôi học|(?:giảm|xếp) hạng tốt nghiệp|kỷ luật", re.IGNORECASE)
_CREDIT_AMOUNT = r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(?:tín chỉ|tc|chỉ|credits?)\b"
_CREDIT_INPUT = re.compile(_CREDIT_AMOUNT, re.IGNORECASE)
_SHARED_CREDITS = re.compile(r"\bmỗi (?:môn|học phần)|\beach (?:course|class)", re.IGNORECASE)
_SCORE10_SCALE = re.compile(r"thang (?:10|mười)\b|10-point scale", re.IGNORECASE)
_COURSE_NUMERIC_SCORE = re.compile(rf"{_CREDIT_AMOUNT}\s+(?:(?:được|đạt|điểm)\s+)?([+-]?\d+(?:[.,]\d+)?)\b", re.IGNORECASE)
_COURSE_LETTER = re.compile(rf"{_CREDIT_AMOUNT}\s+(?:điểm\s+)?[abcdfmiw](?:\+)?\b", re.IGNORECASE)
_TRANSCRIPT_MESSAGES = 6
# Chủ đề có nhắc tín chỉ/tốt nghiệp/hạng nhưng không phải tính điểm. Số liệu cũ trong lịch sử không được kéo vào đây.
_NOT_A_CALCULATION = re.compile(
    r"chứng chỉ|chứng nhận|toeic|ielts|toefl|vstep|chuẩn đầu ra|thủ tục|hồ sơ|\bnộp\b|\bđơn\b|giấy tờ|học phí|lệ phí|lịch (?:học|thi)|"
    r"đăng ký|mỗi (?:học )?kỳ|thời hạn|thời gian|ký túc xá|\bktx\b|lễ tốt nghiệp",
    re.IGNORECASE,
)
_PERSONAL = re.compile(r"\b(?:mình|em|tôi|tớ|không có|chưa|bị|bạn (?:a|b)|ai)\b", re.IGNORECASE)
_OWN_NUMBER = re.compile(r"(?<![\w.,])\d")
_RANK = r"(?:xuất sắc|giỏi|khá|trung bình)"
# Câu không có con số vẫn là yêu cầu tính nếu hỏi thẳng kết quả: "vậy mình đạt giỏi được không", "cần mấy tín chỉ A".
_CALCULATION_INTENT = re.compile(
    rf"(?:đạt|lên|giữ|lấy|ra trường|tốt nghiệp|xếp)\s+(?:được\s+)?(?:loại|hạng|bằng)?\s*(?:{_RANK}|gì|nào)|(?:loại|hạng)\s+(?:gì|nào)|"
    r"tối đa|cao nhất|(?:bao nhiêu|mấy)\s*(?:tín chỉ|chỉ\b|tc\b|điểm)|tính (?:lại|giúp|điểm|đtb|gpa)|còn lại|"
    r"\b(?:gpa|graduat\w+|rank|credits)\b",
    re.IGNORECASE,
)
# Câu hỏi còn ý khác ngoài phép tính: để LLM diễn đạt dựa trên kết quả tính sẵn.
_NEEDS_EXPLANATION = re.compile(
    r"vì sao|tại sao|giải thích|nghĩa là|cải thiện|điểm f\b|học bổng|học phí|kỷ luật",
    re.IGNORECASE,
)

EXTRACT_PROMPT = """Bạn là bộ trích xuất số liệu. Đọc câu mới nhất cùng các tin nhắn liên quan của sinh viên rồi trả về DUY NHẤT một đối tượng JSON (không giải thích, không markdown). Các nhãn A, B, C, D chỉ chia nhóm hướng dẫn, KHÔNG dùng làm khóa JSON. Các khóa total_credits, done_credits, current_gpa, target_gpa, target_rank, excluded_done, excluded_total, included_done, included_total, courses, graduation, warning và scholarship đều ở cấp gốc. Chưa nói thì để null (hoặc [] với danh sách); KHÔNG bịa số liệu. Nếu câu mới chỉ hỏi khái niệm hoặc công thức chung, không trích số liệu cá nhân từ chủ đề cũ.

A. Khả năng đạt mục tiêu điểm:
- "total_credits": tổng số tín chỉ của chương trình đào tạo (số), hoặc null
- "done_credits": số tín chỉ sinh viên đã học/đã tích lũy (số), hoặc null
- "current_gpa": điểm trung bình chung tích lũy hiện tại, thang 4 (số), hoặc null. Giữ nguyên điểm sinh viên nêu, không tính lại hoặc trừ điểm học phần điều kiện.
- "target_gpa": mức điểm mục tiêu thang 4 nếu sinh viên nêu bằng số (số), hoặc null
- "target_rank": hạng tốt nghiệp mục tiêu, một trong "xuất sắc", "giỏi", "khá", "trung bình", hoặc null
- "excluded_done": số tín chỉ môn F, M hoặc học phần điều kiện đã được tính vào số tín chỉ ĐÃ HỌC mà sinh viên nêu (số), hoặc null nếu chưa rõ.
- "excluded_total": chỉ lấy số tín chỉ học phần điều kiện nằm trong tổng tín chỉ CẢ chương trình (số), hoặc null nếu chưa rõ. Điểm M, W, I, F là kết quả của sinh viên, không phải thành phần của khung chương trình. Câu xác nhận tổng có bao gồm học phần điều kiện chỉ đặt included_total=true, không cho biết excluded_total.
- "included_done", "included_total": true nếu sinh viên xác nhận số tín chỉ trong phạm vi đó có bao gồm học phần cần loại, false nếu họ xác nhận chỉ nêu tín chỉ tính điểm, null nếu chưa rõ. Nếu biết có bao gồm học phần phải loại nhưng chưa biết số lượng, giữ excluded tương ứng là null.
Hai trường excluded chỉ nhận số TÍN CHỈ được xác nhận trong đúng phạm vi. Số MÔN không phải số tín chỉ. Câu "có 15 tín chỉ điều kiện" thiếu phạm vi thì để null ở trường chưa rõ; không gán 15 cho cả hai trường. Chỉ ghi 0 cho phạm vi sinh viên xác nhận không có tín chỉ cần loại hoặc số TC đã nêu là số tính điểm. Nếu cùng một học phần vừa là học phần điều kiện vừa có điểm M thì chỉ tính tín chỉ của nó một lần.
- "courses": danh sách các học phần cụ thể sinh viên liệt kê để tính điểm trung bình (mảng, [] nếu không có). Giữ mọi học phần, kể cả môn thiếu tín chỉ hoặc thiếu điểm. Với từng môn, ghi {"name": tên nguyên văn hoặc null, "credits": số tín chỉ được nói cho môn này hoặc null, "letter": điểm chữ "A","B+","B","C+","C","D+","D","F","M","I","W" hoặc null, "score10": điểm thang 10 nguyên văn hoặc null, "is_condition": true nếu là học phần điều kiện (GDQP&AN, GDTC, Ngoại ngữ căn bản, Tin học căn bản), "is_gdtc": true nếu là Giáo dục thể chất, "in_requested_semester": true nếu thuộc kỳ được hỏi ĐTBCHK}. ĐTBCHK của một kỳ cụ thể chỉ lấy học phần kỳ đó, dù có các môn của kỳ khác để tính ĐTBCTL. Anh văn chuyên ngành là học phần chuyên ngành. Không tự điền số tín chỉ còn thiếu, không chuyển điểm sang chữ. Giữ nguyên điểm âm hoặc vượt thang nếu sinh viên nhập vậy để backend hỏi lại.
- "cumulative_baseline": null hoặc {"credits": tổng tín chỉ tính điểm ĐTBCTL trước các môn mới liệt kê, "gpa": ĐTBCTL trên thang 4 trước các môn mới}. Chỉ dùng khi sinh viên cho số liệu tích lũy cũ và danh sách môn kỳ mới để cập nhật ĐTBCTL. Giữ môn kỳ mới trong courses, không biến phần tích lũy cũ thành học phần.

B. "graduation": đối tượng hoặc null. CHỈ khi câu hỏi yêu cầu xác định hạng từ ĐTBCTL toàn khóa hoặc xét giảm hạng. Nếu đang dự phóng điểm từ số TC chưa học, để graduation là null. Khoá: "gpa" (ĐTBCTL toàn khóa), "total_credits" (tổng TC quy định của chương trình), "f_credits" (tổng TC học phần bị điểm F, KHÔNG tính F của học phần đăng ký học CẢI THIỆN), "improvement_f_credits" (TC F của học phần học cải thiện), "severe_discipline" (true nếu từng bị kỷ luật từ mức cảnh cáo cấp Trường trở lên, gồm đình chỉ và buộc thôi học; false nếu nói rõ chưa bị kỷ luật hoặc chỉ bị khiển trách; null nếu không nói).

C. "warning": đối tượng hoặc null. CHỈ khi câu hỏi về CẢNH BÁO HỌC TẬP / BUỘC THÔI HỌC. Khoá: "cohort" (số khóa, "K48" là 48), "semester_gpa" (ĐTBCHK học kỳ đang nói), "is_first_semester" (true nếu là học kỳ ĐẦU TIÊN của khóa học), "registered_credits" (TC đăng ký trong học kỳ), "failed_credits" (TC rớt/không đạt trong học kỳ), "owed_credits" (tổng TC nợ đọng từ đầu khóa), "cumulative_gpa" (ĐTBCTL), "year_level" (1, 2, 3 hoặc 4 nếu là năm thứ mấy), "skipped_registration" (true nếu không đăng ký học trong học kỳ mà không được phép), "previously_warned" (true nếu đã bị cảnh báo học tập ở học kỳ trước).

D. "scholarship": danh sách hoặc []. CHỈ khi câu hỏi về HỌC BỔNG khuyến khích học tập; mỗi sinh viên một phần tử: {"name": tên (A, B, "bạn thứ nhất"...; không có thì "Người 1", "Người 2"...), "gpa": ĐTBCHK thang 4, "conduct": điểm rèn luyện thang 100, "registered_credits": TC đã đăng ký ở học kỳ trước hoặc null, "credits_arranged_by_school": true nếu số TC ít là do Trường bố trí, "has_f": true nếu có học phần điểm F/dưới điểm D, "school_discipline": true nếu bị kỷ luật từ khiển trách cấp Trường trở lên}. Chỉ điền gpa và conduct khi sinh viên nêu cả hai.

Chấp nhận cách viết đời thường: "151 chỉ" là 151 tín chỉ, "điểm tb 3.2" hay "3,2" là 3.2, "gpa 3,8 đrl 89" là gpa 3.8 và conduct 89. Số thập phân dùng dấu chấm. Lấy số liệu MỚI NHẤT nếu sinh viên đã điều chỉnh."""


class ChatModel(Protocol):
    def stream(self, messages: list[BaseMessage]) -> Iterator[AIMessageChunk]: ...


def looks_like_gpa_question(history: list[BaseMessage]) -> bool:
    """Rẻ và bảo thủ: có từ khoá và đủ con số trong các tin người dùng gần nhất."""
    questions = [message_text(message) for message in history if isinstance(message, HumanMessage)]
    if not questions:
        return False
    latest = questions[-1].strip()
    if not any(p.search(latest) for p in (_KEYWORDS, _RULE_KEYWORDS, _FOLLOW_UP, _CALCULATION_INTENT)) and not _NUMBER.fullmatch(latest):
        return False  # không gọi trích số liệu chỉ vì một lượt cũ từng hỏi về tính điểm
    # Câu về quy định có ngưỡng (cảnh báo, học bổng...) có thể là câu trả lời không kèm số cho bot: "không có môn F".
    if not wants_calculation(latest) and not (_RULE_KEYWORDS.search(latest) and _PERSONAL.search(latest)):
        return False
    recent = " ".join(questions)[-1500:]
    # "Điều 14" không phải số liệu điểm.
    numbers = _NUMBER.findall(_ARTICLE_REF.sub(" ", recent))
    if _RULE_KEYWORDS.search(recent) and len(numbers) >= 1:
        return True
    if numbers and _SEMESTER_GPA.search(latest) and _CREDIT_INPUT.search(recent):
        return True  # một môn có tín chỉ kèm một môn thiếu tín chỉ vẫn cần trích đầy đủ
    return bool(_KEYWORDS.search(recent)) and len(numbers) >= 2


def wants_calculation(question: str) -> bool:
    """Chính câu mới nhất có yêu cầu hoặc cung cấp số liệu tính điểm hay không (không dựa vào các lượt cũ)."""
    text = _ARTICLE_REF.sub(" ", question)
    if _NOT_A_CALCULATION.search(text):
        # "đã nộp chứng chỉ, học 100 chỉ, ĐTBCTL 3,2" vẫn là dữ liệu tính; "nộp chứng chỉ B1" thì không.
        return bool(_CREDIT_INPUT.search(text) and _CUMULATIVE_GPA.search(text))
    return bool(_OWN_NUMBER.search(text) or _FOLLOW_UP.search(text) or _CALCULATION_INTENT.search(text))


def _number(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


def _flag(value) -> bool | None:
    return value if isinstance(value, bool) else None


def _load_json(raw: str) -> dict | None:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def parse_facts(raw: str) -> GpaFacts | None:
    data = _load_json(raw)
    if data is None:
        return None
    if "total_credits" not in data and isinstance(data.get("A"), dict):
        data = data["A"]
    total, done, gpa = (_number(data.get(k)) for k in ("total_credits", "done_credits", "current_gpa"))
    if total is None or done is None or gpa is None:
        return None  # thiếu số liệu cốt lõi: để LLM hỏi lại người dùng
    rank = data.get("target_rank")
    included_done = _flag(data.get("included_done"))
    included_total = _flag(data.get("included_total"))
    excluded_done = _number(data.get("excluded_done"))
    excluded_total = _number(data.get("excluded_total"))
    return GpaFacts(
        total_credits=total,
        done_credits=done,
        current_gpa=gpa,
        target_gpa=_number(data.get("target_gpa")),
        target_rank=rank.strip().lower() if isinstance(rank, str) and rank.strip() else None,
        excluded_done=0 if excluded_done is None and included_done is False else excluded_done,
        excluded_total=0 if excluded_total is None and included_total is False else excluded_total,
        included_done=included_done is True,
        included_total=included_total is True,
    )


def parse_courses(raw: str) -> list[Course]:
    """Danh sách học phần hợp lệ; rỗng nếu thiếu hoặc có phần tử sai (không tính bừa một phần)."""
    courses, problem = _read_courses(_load_json(raw) or {})
    return [] if problem else courses


def _read_courses(data: dict, source: str = "") -> tuple[list[Course], str]:
    items = data.get("courses")
    if not isinstance(items, list) or not items:
        return [], ""
    credits_in_source = Counter(float(amount.replace(",", ".")) for amount in _CREDIT_INPUT.findall(source))
    check_credit_evidence = bool(credits_in_source) and not _SHARED_CREDITS.search(source)
    if check_credit_evidence:
        for line in source.splitlines():
            if _NUMBER.fullmatch(line.strip()):
                credits_in_source[float(line.strip().replace(",", "."))] += 1
    courses: list[Course] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            return [], "Bạn cho mình biết tên, số tín chỉ và điểm của từng học phần cần tính nhé."
        name = str(item.get("name") or "")
        label = f"môn {name}" if name else f"học phần thứ {index}"
        credits = _number(item.get("credits"))
        score = _number(item.get("score10"))
        if item.get("score10") is not None and (score is None or not 0 <= score <= 10):
            return [], f"Bạn kiểm tra lại điểm của {label} giúp mình nhé. Điểm thang 10 phải nằm trong khoảng 0 đến 10 (Điều 22)."
        if credits is None or not isfinite(credits) or credits <= 0 or (check_credit_evidence and credits_in_source[credits] <= 0):
            return [], f"Bạn cho mình biết {label} có bao nhiêu tín chỉ để tính đúng điểm nhé?"
        credits_in_source[credits] -= 1
        course = make_course(
            credits=credits,
            letter=item.get("letter"),
            score10=score,
            name=name,
            is_condition=item.get("is_condition") is True,
            is_gdtc=item.get("is_gdtc") is True,
            in_requested_semester=item.get("in_requested_semester") is not False,
        )
        if course is None:
            return [], f"Bạn cho mình biết điểm của {label} để tính tiếp nhé?"
        courses.append(course)
    return courses, ""


def _read_baseline(data: dict) -> tuple[CumulativeBaseline | None, str]:
    raw = data.get("cumulative_baseline")
    if not isinstance(raw, dict):
        return None, ""
    credits, gpa = _number(raw.get("credits")), _number(raw.get("gpa"))
    if credits is None or not isfinite(credits) or credits <= 0:
        return None, "Trước kỳ này bạn có bao nhiêu tín chỉ đã được tính vào ĐTBCTL?"
    if gpa is None or not 0 <= gpa <= 4:
        return None, "Bạn xác nhận ĐTBCTL trên thang 4 trước kỳ này giúp mình nhé?"
    return CumulativeBaseline(credits, gpa), ""


def parse_graduation(raw: str) -> GraduationFacts | None:
    data = _load_json(raw)
    block = data.get("graduation") if data else None
    if not isinstance(block, dict):
        return None
    gpa = _number(block.get("gpa"))
    if gpa is None:
        return None
    return GraduationFacts(
        gpa=gpa,
        total_credits=_number(block.get("total_credits")),
        f_credits=_number(block.get("f_credits")),
        severe_discipline=_flag(block.get("severe_discipline")),
    )


def parse_warning(raw: str) -> WarningFacts | None:
    data = _load_json(raw)
    block = data.get("warning") if data else None
    if not isinstance(block, dict):
        return None
    cohort = _number(block.get("cohort"))
    year = _number(block.get("year_level"))
    facts = WarningFacts(
        cohort=int(cohort) if cohort is not None else None,
        semester_gpa=_number(block.get("semester_gpa")),
        is_first_semester=_flag(block.get("is_first_semester")),
        registered_credits=_number(block.get("registered_credits")),
        failed_credits=_number(block.get("failed_credits")),
        owed_credits=_number(block.get("owed_credits")),
        cumulative_gpa=_number(block.get("cumulative_gpa")),
        year_level=int(year) if year is not None else None,
        skipped_registration=_flag(block.get("skipped_registration")),
        previously_warned=_flag(block.get("previously_warned")),
    )
    has_data = any(
        getattr(facts, name) is not None
        for name in ("semester_gpa", "failed_credits", "owed_credits", "cumulative_gpa", "skipped_registration", "previously_warned")
    )
    return facts if has_data else None


def parse_students(raw: str) -> list[Student]:
    data = _load_json(raw)
    items = data.get("scholarship") if data else None
    if not isinstance(items, list):
        return []
    students: list[Student] = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            continue
        gpa, conduct = _number(item.get("gpa")), _number(item.get("conduct"))
        if gpa is None or conduct is None:
            continue
        students.append(
            Student(
                name=str(item.get("name") or f"Người {index}"),
                gpa=gpa,
                conduct=conduct,
                registered_credits=_number(item.get("registered_credits")),
                credits_arranged_by_school=_flag(item.get("credits_arranged_by_school")),
                has_f=_flag(item.get("has_f")),
                school_discipline=_flag(item.get("school_discipline")),
            )
        )
    return students


def build_report_from_extraction(
    raw: str,
    credit_updates: dict[str, int | bool] | None = None,
    *,
    semester: bool = False,
    cumulative: bool = False,
    course_source: str = "",
    question: str = "",
) -> str | GpaReply:
    """Ghép các khối "KẾT QUẢ TÍNH SẴN" từ phản hồi trích số liệu (rỗng nếu không có gì áp dụng được)."""
    blocks: list[str] = []
    projection = None

    courses, course_problem = _read_courses(_load_json(raw) or {}, course_source)
    if semester or cumulative:
        if course_problem:
            return GpaReply(course_problem)
        if courses:
            baseline, baseline_problem = _read_baseline(_load_json(raw) or {}) if cumulative else (None, "")
            if baseline_problem:
                return GpaReply(baseline_problem)
            return GpaReply(format_courses_answer(courses, semester=semester, cumulative=cumulative, baseline=baseline))
    if courses:
        blocks.append(format_courses_report(courses))

    facts = parse_facts(raw)
    if facts is not None:
        if credit_updates == {}:
            pending = replace(facts, excluded_done=None, excluded_total=None)
            return GpaReply(GPA_SCOPE_QUESTION, pending)
        if credit_updates:
            facts = replace(facts, **credit_updates)
        relevant = credit_updates or not question or wants_calculation(question)
        if relevant and (facts.missing_exclusion_count or facts.assumed_all_counted):
            return ask_for_gpa_credits(facts)
        # Câu mới nhất không hỏi tính điểm thì số liệu này chỉ là của lượt cũ: không dự phóng lại.
        result = analyze(facts) if relevant else None
        if result is not None:
            if credit_updates:
                return GpaReply(format_projection(facts, result))
            projection = (facts, result, len(blocks))

    graduation = parse_graduation(raw)
    # Model hay chép ĐTBCTL hiện tại thành ĐTBCTL toàn khóa. Còn TC chưa học và không có dữ kiện giảm hạng thì đó chỉ là dự phóng.
    if (
        graduation is not None
        and projection is not None
        and projection[1].remaining > 0
        and not graduation.f_credits
        and not graduation.severe_discipline
    ):
        graduation = None
    if graduation is not None:
        outcome = evaluate_graduation(graduation)
        if outcome is not None:
            blocks.append(format_graduation(graduation, outcome))

    warning = parse_warning(raw)
    if warning is not None:
        blocks.append(format_warning(evaluate_warning(warning)))

    students = parse_students(raw)
    if students:
        blocks.append(format_scholarship(rank_scholarship(students)))

    if projection is not None:
        facts, result, index = projection
        direct = result.target is not None or (question and not _NEEDS_EXPLANATION.search(question))
        if not blocks and direct and not is_english(question):
            return GpaReply(format_projection(facts, result))
        blocks.insert(index, format_report(facts, result))
    return "\n\n".join(blocks)


def build_gpa_report(llm: ChatModel, history: list[BaseMessage]) -> str | GpaReply:
    """Khối kết quả tính sẵn cho prompt, hoặc chuỗi rỗng nếu không áp dụng/không đủ số liệu."""
    credit_updates = credit_followup(history)
    if credit_updates is None and not looks_like_gpa_question(history):
        return ""
    human_texts = [message_text(message) for message in history if isinstance(message, HumanMessage)]
    question = human_texts[-1]
    single_course_topic = not _MIXED_TOPIC.search(question)
    semester = single_course_topic and bool(_SEMESTER_GPA.search(question))
    cumulative = single_course_topic and bool(_CUMULATIVE_GPA.search(question))
    course_source = "\n".join(human_texts[-_TRANSCRIPT_MESSAGES:]) if semester or cumulative else ""
    invalid_score = None
    if course_source and _SCORE10_SCALE.search(course_source):
        for match in _COURSE_NUMERIC_SCORE.finditer(question):
            if not 0 <= float(match[2].replace(",", ".")) <= 10:
                invalid_score = match[2]
                break
    if credit_updates:
        scopes = {"excluded_done": "Trong phần đã học", "excluded_total": "Trong tổng tín chỉ của chương trình"}
        human_texts[-1] += " " + " ".join(
            f"{scopes[field]} có {count} tín chỉ không tính vào ĐTBCTL." for field, count in credit_updates.items() if field in scopes
        )
    transcript = "\n".join(f"Sinh viên: {text}" for text in human_texts[-_TRANSCRIPT_MESSAGES:])
    try:
        raw = "".join(
            message_text(chunk)
            for chunk in llm.stream([SystemMessage(content=EXTRACT_PROMPT), HumanMessage(content=transcript)])
        )
    except Exception:  # noqa: BLE001 - lỗi bước phụ không được làm hỏng câu trả lời chính
        logger.exception("Không trích được số liệu điểm; bot sẽ tự trả lời không có kết quả tính sẵn")
        raw = ""
    if invalid_score is not None:
        return GpaReply(f"Bạn kiểm tra lại điểm {invalid_score} giúp mình nhé. Điểm thang 10 phải nằm trong khoảng 0 đến 10 (Điều 22).")
    try:
        report = build_report_from_extraction(
            raw, credit_updates, semester=semester, cumulative=cumulative, course_source=course_source,
            question=question,
        )
    except Exception:  # noqa: BLE001 - số liệu trích sai kiểu không được làm hỏng cả lượt chat
        logger.exception("Không dựng được kết quả tính sẵn từ số liệu đã trích")
        report = ""
    if not report and course_source and (_COURSE_LETTER.search(question) or _COURSE_NUMERIC_SCORE.search(question)):
        return GpaReply("Bạn xác nhận lại tên, số tín chỉ và điểm của từng học phần cần tính giúp mình nhé?")
    return report
