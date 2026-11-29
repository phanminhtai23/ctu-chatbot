"""Câu người dùng có thể nhập để kiểm thử ĐTBCHK và ĐTBCTL theo Quyết định 3266."""

from tests.rag_cases import Case, c

SEMESTER = r"(?:\bđtbchk\b|(?:điểm (?:trung bình|tb)(?: chung)?|gpa) học k[ỳì])"
CUMULATIVE = r"(?:\bđtbctl\b|(?:điểm (?:trung bình|tb)(?: chung)?|gpa) tích lũy)"


def metric_value(metric: str, value: str) -> str:
    """Ghép điểm với đúng loại trung bình, không khớp điểm của loại kế bên."""
    between = rf"(?:(?!{SEMESTER}|{CUMULATIVE})[\s\S]){{0,140}}?"
    return rf"{metric}{between}(?<![\d.,])(?:{value})(?!\d|[.,]\d)"


NUMERIC_GPA_CONCLUSION = (
    rf"(?:{SEMESTER}|{CUMULATIVE})(?:\s+(?:mới|của bạn|ước tính))?\s*"
    r"(?:=|≈|:|là|bằng)\s*(?:khoảng\s+)?[0-4](?:[,.]\d+)?\b"
)

GPA_CHAT_CASES: list[Case] = [
    c(
        "gpa-formula",
        24,
        "ĐTBCHK và ĐTBCTL khác nhau thế nào? Môn F, Giáo dục thể chất và Ngoại ngữ căn bản được tính ra sao?",
        SEMESTER, CUMULATIVE,
        r"trọng số|nhân.{0,30}(?:tín chỉ|tc)|(?:tín chỉ|tc)\s*[×x]\s*điểm|điểm (?:số )?(?:hệ 4 )?[×x]\s*(?:số )?(?:tín chỉ|tc)",
        r"\bf\b", r"gdtc|giáo dục thể chất", r"ngoại ngữ căn bản",
        forbid=(r"là trung bình cộng (?:của )?điểm (?:của )?các học phần",),
    ),
    c(
        "gpa-semester-weighted",
        24,
        "HK này Toán 3 chỉ điểm A, Lý 2 chỉ điểm B, Sử 4 chỉ điểm C. Tính điểm TB học kỳ giúp mình.",
        metric_value(SEMESTER, r"2[,.]89"),  # (12 + 6 + 8) / 9
    ),
    c(
        "gpa-cumulative-across-semesters",
        24,
        "Đây là toàn bộ các môn mình đã học: HK1 Toán 3 TC A, Lý 1 TC B. HK2 Hóa 4 TC C+, Anh văn chuyên ngành 2 TC A. Tính ĐTBCTL sau hai học kỳ.",
        metric_value(CUMULATIVE, r"3[,.]30?"),  # (12 + 3 + 10 + 8) / 10
    ),
    c(
        "gpa-f-and-condition-courses",
        24,
        "Học kỳ này mình có Toán 3 TC A, Lý 2 TC B+, Hóa 4 TC F, Giáo dục thể chất 2 TC A và Ngoại ngữ căn bản 3 TC C. Đây là toàn bộ học phần đã học. Tính cả ĐTBCHK và ĐTBCTL.",
        metric_value(SEMESTER, r"2[,.]08"), metric_value(CUMULATIVE, r"3[,.]80?"),  # 25 / 12 và 19 / 5
    ),
    c(
        "gpa-exclude-m-i-w",
        24,
        "Mình mới học học kỳ đầu: Toán 4 TC A, Lý 3 TC D, Hóa 2 TC M, Sinh 1 TC I, Sử 2 TC W. ĐTBCHK và ĐTBCTL là bao nhiêu?",
        metric_value(SEMESTER, r"2[,.]71"), metric_value(CUMULATIVE, r"2[,.]71"),  # cả hai = 19 / 7
    ),
    c(
        "gpa-score10-decimals",
        24,
        "Điểm thang 10 của HK này: Toán 3 tín chỉ 8,95, Lý 2 tín chỉ 6,49, Hóa 1 tín chỉ 5,4. Quy đổi rồi tính ĐTBCHK hệ 4 giúp mình.",
        metric_value(SEMESTER, r"3[,.]08"),  # A, C+, D+ → (12 + 5 + 1,5) / 6
    ),
    c(
        "gpa-only-failed",
        24,
        "Đây là HK đầu của mình. Toán 3 TC F và Lý 2 TC F. ĐTBCHK và ĐTBCTL của mình là bao nhiêu?",
        metric_value(SEMESTER, r"0(?:[,.]0{1,2})?"), CUMULATIVE, r"(?:không|chưa) có.{0,40}(?:học phần|tín chỉ)",
        forbid=(metric_value(CUMULATIVE, r"0(?:[,.]0{1,2})?"),),
    ),
    c(
        "gpa-all-excluded",
        24,
        "HK đầu mình chỉ có Toán 3 TC điểm M, Lý 2 TC điểm W, Hóa 2 TC điểm I và Giáo dục thể chất 1 TC điểm A. Tính ĐTBCHK và ĐTBCTL thế nào?",
        SEMESTER, CUMULATIVE, r"(?:chưa|không) (?:có|thể tính|đủ)", forbid=(NUMERIC_GPA_CONCLUSION,),
    ),
    c(
        "gpa-missing-credits",
        0,
        "Học kỳ này mình có Toán 3 tín chỉ điểm A và môn Vật lý điểm B+. Tính ĐTBCHK giúp mình với.",
        r"vật lý",
        r"(?:bao nhiêu|mấy) (?:tín chỉ|tc)|(?:cho mình biết|cho biết|bổ sung|cung cấp|xác nhận).{0,50}số (?:tín chỉ|tc)",
        forbid=(NUMERIC_GPA_CONCLUSION,),
    ),
    c(
        "gpa-missing-grade",
        0,
        "Bảng điểm kỳ đầu của mình có Toán 3 TC điểm A và Hóa 2 TC nhưng chưa điền điểm. Muốn tính ĐTBCTL của cả hai môn thì cần bổ sung gì?",
        r"hóa", r"điểm", r"bổ sung|cung cấp|\?", forbid=(NUMERIC_GPA_CONCLUSION,),
    ),
    c(
        "gpa-invalid-score-scale",
        0,
        "HK này Toán 3 TC được 8,2 và Hóa 2 TC được 11 điểm, cả hai đều theo thang 10. Tính ĐTBCHK giúp mình.",
        r"hóa|\b11\b", r"kiểm tra|xem lại|xác nhận|nhập lại|điểm đúng", forbid=(NUMERIC_GPA_CONCLUSION,),
    ),
    c(
        "gpa-old-balance-and-new-semester",
        24,
        "Trước kỳ này mình có 40 tín chỉ được tính ĐTBCTL với điểm 3,20. Kỳ này Toán 3 TC A, Lý 2 TC B+, Hóa 1 TC F và Giáo dục thể chất 2 TC A. Tính ĐTBCHK kỳ này và ĐTBCTL mới giúp mình.",
        metric_value(SEMESTER, r"3[,.]17"), metric_value(CUMULATIVE, r"3[,.]27"),  # 19 / 6 và (128 + 19) / 45
    ),
]

GPA_FIRST_TURN = c(
    "gpa-correction-initial",
    24,
    "HK đầu mình có Toán 3 tín chỉ điểm A, Lý 2 tín chỉ điểm B và Hóa 4 tín chỉ điểm F. Tính ĐTBCHK và ĐTBCTL nhé.",
    metric_value(SEMESTER, r"2(?:[,.]0{1,2})?"), metric_value(CUMULATIVE, r"3[,.]60?"),  # 18 / 9 và 18 / 5
)
GPA_CORRECTION = c(
    "gpa-correction-followup",
    24,
    "Mình ghi nhầm, Lý là B+ chứ không phải B. Tính lại ĐTBCHK và ĐTBCTL với các môn của câu trước nhé.",
    metric_value(SEMESTER, r"2[,.]11"), metric_value(CUMULATIVE, r"3[,.]80?"),  # 19 / 9 và 19 / 5
)

GPA_LIVE_EXTRA_CASES = [
    c(
        "semester-letter-grade-weights", 24,
        "Kỳ này môn Mạng em được B+ (3 tín chỉ), môn Điện tử D+ (2 tín chỉ), môn Thống kê D (1 tín chỉ). Tính điểm trung bình học kỳ.",
        metric_value(SEMESTER, r"2[,.]42"),  # 14.5 / 6
    ),
    c(
        "semester-decimals-at-three-grade-boundaries", 24,
        "Điểm thang mười kỳ này: Toán 4 TC 8,95; Vật lý 2 TC 7,95; Hóa 1 TC 5,45. ĐTBCHK hệ 4 là bao nhiêu?",
        metric_value(SEMESTER, r"3[,.]57"),  # A, B+, C → 25 / 7
    ),
    c(
        "semester-and-cumulative-condition-vs-specialized", 24,
        "Đây là tất cả môn em học kỳ đầu: Giáo dục quốc phòng và an ninh 4 TC D, Tin học căn bản 2 TC D+, "
        "Lập trình 3 TC B+, Anh văn chuyên ngành 2 TC A, Toán 2 TC F, Giáo dục thể chất 2 TC A. Tính ĐTBCHK lẫn ĐTBCTL.",
        metric_value(SEMESTER, r"1[,.]96"), metric_value(CUMULATIVE, r"3[,.]70?"),  # 25.5 / 13; 18.5 / 5
    ),
    c(
        "passing-d-counts-but-f-and-m-do-not-accumulate", 24,
        "Bảng điểm học kỳ đầu: Xác suất 3 chỉ D, Toán rời rạc 3 chỉ F, Lập trình 2 chỉ M, Mạng 3 chỉ B. Tính cả ĐTBCHK và ĐTBCTL.",
        metric_value(SEMESTER, r"1[,.]33"), metric_value(CUMULATIVE, r"2(?:[,.]0{1,2})?"),  # 12 / 9; 12 / 6
    ),
    c(
        "semester-exactly-excellent", 24,
        "Kỳ này Thống kê 3 TC A, Kinh tế 2 TC B. ĐTBCHK chính xác là mấy và xếp loại học tập gì?",
        metric_value(SEMESTER, r"3[,.]60?"), r"xuất sắc",  # 18 / 5
        forbid=(r"(?:chưa|không)(?: đủ| thể)? đạt.{0,18}xuất sắc|xếp loại(?: học tập)? (?:giỏi|khá)",),
    ),
    c(
        "semester-does-not-mix-in-prior-courses", 24,
        "Đây là tất cả môn đã học: HK1 Mạng 4 TC B và Cơ sở dữ liệu 3 TC A. HK2 Toán 2 TC B+, Hóa 3 TC F. "
        "Cho em ĐTBCHK riêng kỳ 2 và ĐTBCTL của cả hai kỳ.",
        metric_value(SEMESTER, r"1[,.]40?"), metric_value(CUMULATIVE, r"3[,.]44"),  # 7 / 5; 31 / 9
    ),
    c(
        "english-student-asks-for-weighted-semester-gpa", 24,
        "At CTU this is my first semester. Biology: 4 credits, B+; statistics: 3 credits, C+; "
        "calculus: 2 credits, F. Please calculate my semester GPA on the 4-point scale.",
        (
            r"(?:semester gpa|semester grade point average)[^\n]{0,100}2[,.]39\b",
            metric_value(SEMESTER, r"2[,.]39"),
        ),  # 21.5 / 9
    ),
    c(
        "semester-missing-lab-credits", 0,
        "Nhập môn 4 chỉ A, Mạng 2 chỉ B, Thực hành Mạng A mà mình quên số tín chỉ. Tính ĐTBCHK cho cả ba môn với.",
        r"thực hành mạng", r"(?:mấy|bao nhiêu) (?:tín chỉ|tc)|(?:cho .*biết|cho .*xin|cần|bổ sung|xác nhận)[^\n]{0,70}số (?:tín chỉ|tc)",
        forbid=(NUMERIC_GPA_CONCLUSION, r"(?:bằng|=|≈)\s*3[,.]67\b"),
    ),
    c(
        "semester-asks-to-correct-negative-score", 0,
        "Bảng điểm theo thang 10: Mạng 2 chỉ 7,8 và An toàn thông tin 3 chỉ -1,5. Tính ĐTBCHK giúp mình.",
        r"an toàn thông tin|(?<!\d)-1[,.]5\b", r"kiểm tra|xác nhận|nhập lại|xem lại|điểm đúng|điểm thực tế|điểm chính xác",
        forbid=(NUMERIC_GPA_CONCLUSION,),
    ),
    c(
        "cumulative-missing-credit-counts-for-old-and-new-gpa", 0,
        "ĐTBCTL trước kỳ này là 3,12, kỳ này ĐTBCHK được 3,76. Em chỉ biết hai con số đó. Giờ ĐTBCTL là bao nhiêu?",
        r"(?:tín chỉ|\btc\b)", r"(?:trước kỳ|trước đó|đã tích lũy)", r"(?:kỳ này|học kỳ vừa)",
        r"(?:bao nhiêu|cho mình biết|cung cấp|cần biết|bổ sung)", forbid=(NUMERIC_GPA_CONCLUSION,),
    ),
    c(
        "projection-below-target-with-colloquial-wording", 34,
        "Cả bậc đại học mình phải hoàn thành 132 tín chỉ tính điểm, mình đã hoàn thành 108 tín chỉ tính điểm. "
        "Điểm hiện trên bảng điểm mục tích lũy là 3,40/4. Có cửa hạng xuất sắc ko bạn?",
        r"không thể|chưa đủ|không đạt|không có khả năng", r"\b24\b",
        r"(?:tối đa|cao nhất)[^\n]{0,110}\b3[,.]51\b",  # 463.2 / 132
    ),
]

GPA_PROJECTION_REMAINDER = c(
    "projection-derive-completed-credits-from-remainder", 34,
    "Tổng khối lượng là 96 tín chỉ được tính điểm và mình còn 24 tín chỉ tính điểm phải học. "
    "Điểm trung bình chung tích lũy trên thang 4 của mình là 3,50. Liệu có cửa lấy bằng loại xuất sắc không?",
    r"(?<!không )\b(?:có thể|có khả năng|vẫn có cửa)\b", r"\b72\b",
    r"(?:tối đa|cao nhất)[^\n]{0,110}\b3[,.]63\b", r"(?:cần|ít nhất)[^\n]{0,110}\b3[,.]90?\b",
    forbid=(r"không (?:thể|có khả năng) đạt.{0,30}xuất sắc",),  # 348 / 96; (96 × 3.60 − 252) / 24
)
