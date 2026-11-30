"""Tính ĐTBCTL, hạng tốt nghiệp và khả năng đạt mục tiêu bằng số học chính xác (không giao cho LLM).

Căn cứ QĐ 3266/QĐ-ĐHCT:
- Điều 24 khoản 4: ĐTBCTL là trung bình có trọng số (số TC) của các học phần đã tích lũy, KHÔNG gồm học phần F và
  học phần điều kiện.
- Điều 7 khoản 6: học phần điều kiện gồm GDQP&AN, GDTC, Ngoại ngữ căn bản, Tin học căn bản.
- Điều 34: hạng tốt nghiệp theo ĐTBCTL (xuất sắc 3,60-4,00; giỏi 3,20-3,59; khá 2,50-3,19; trung bình 2,00-2,49).
"""

from dataclasses import dataclass
from math import ceil, isfinite

from app.services.grades_courses import LETTER_POINTS

MAX_POINT = 4.0
LOWEST_PASSING_POINT = 1.0  # điểm D: thấp nhất mà học phần vẫn được tích lũy (Điều 22 khoản 3)
RANKS: list[tuple[str, float]] = [("xuất sắc", 3.60), ("giỏi", 3.20), ("khá", 2.50), ("trung bình", 2.00)]
_EPS = 1e-9

GPA_EXCLUSION_QUESTION = (
    "Mình cần **số tín chỉ**, vì số môn điểm M chưa cho biết tổng tín chỉ được miễn. "
    "Điểm M vẫn tính vào tín chỉ tích lũy nhưng không tính vào điểm trung bình chung tích lũy "
    "(ĐTBCTL) theo Điều 22. Học phần điều kiện cũng không tính vào ĐTBCTL theo Điều 24.\n\n"
    "Bạn cho mình hai số nhé:\n"
    "1. Trong số tín chỉ đã học, có tổng cộng bao nhiêu tín chỉ không tính vào ĐTBCTL?\n"
    "2. Trong tổng tín chỉ của chương trình bạn nêu, có bao nhiêu tín chỉ thuộc học phần điều kiện?\n\n"
    "Nếu một học phần vừa là học phần điều kiện vừa có điểm M, chỉ tính tín chỉ của học phần đó một lần."
)


def rank_of(gpa: float) -> str | None:
    """Hạng ứng với một ĐTBCTL (làm tròn 2 chữ số như bảng ở Điều 34); None nếu dưới 2,00."""
    value = round(gpa + _EPS, 2)
    for name, threshold in RANKS:
        if value >= threshold:
            return name
    return None


def threshold_of(rank: str) -> float | None:
    rank = rank.strip().lower()
    return next((t for name, t in RANKS if name == rank), None)


@dataclass(frozen=True)
class GpaFacts:
    total_credits: float  # tổng TC của chương trình
    done_credits: float  # TC đã học/đã tích lũy
    current_gpa: float  # ĐTBCTL hiện tại (thang 4)
    target_gpa: float | None = None
    target_rank: str | None = None
    excluded_done: float | None = None  # TC đã học KHÔNG tính vào ĐTBCTL (học phần điều kiện, điểm M...); None = chưa biết
    excluded_total: float | None = None  # tổng TC học phần điều kiện của cả chương trình; None = chưa biết
    included_done: bool = False  # đã xác nhận số TC đã học còn chứa học phần phải loại
    included_total: bool = False  # đã xác nhận tổng TC chương trình còn chứa học phần phải loại

    @property
    def assumed_all_counted(self) -> bool:
        """Người dùng chưa cho biết số TC không tính điểm -> mặc định mọi TC đều được tính."""
        return self.excluded_done is None and self.excluded_total is None

    @property
    def missing_exclusion_count(self) -> bool:
        return (self.excluded_done is None) != (self.excluded_total is None)


@dataclass(frozen=True)
class RankPlan:
    rank: str
    threshold: float
    needed_average: float | None  # điểm trung bình cần đạt ở phần còn lại; None nếu không còn TC nào
    achievable: bool
    guaranteed: bool = False  # đã CHẮC CHẮN đạt: kể cả khi phần còn lại chỉ được điểm D (thấp nhất vẫn tích lũy)


@dataclass(frozen=True)
class GpaAnalysis:
    counted_done: float  # C
    counted_total: float  # T
    remaining: float  # T - C
    points_now: float  # C x ĐTBCTL hiện tại
    max_gpa: float  # nếu phần còn lại toàn A (4,0)
    min_gpa: float  # nếu phần còn lại chỉ được điểm D (1,0): thấp nhất mà học phần vẫn được tích lũy
    current_rank: str | None
    max_rank: str | None
    plans: list[RankPlan]
    target: RankPlan | None  # kế hoạch cho mục tiêu người dùng nêu (nếu có)
    target_label: str | None


def analyze(facts: GpaFacts) -> GpaAnalysis | None:
    """Trả về None nếu số liệu vô lý (âm, vượt quá tổng, ĐTBCTL ngoài 0-4...)."""
    if facts.missing_exclusion_count:
        return None
    excluded_done = facts.excluded_done or 0.0
    excluded_total = facts.excluded_total or 0.0
    # Tín chỉ F có thể cần loại khỏi số đã học nhưng vẫn nằm trong chương trình phải hoàn thành.
    counted_total = facts.total_credits - excluded_total
    counted_done = facts.done_credits - excluded_done
    values = (facts.total_credits, facts.done_credits, facts.current_gpa, excluded_done, excluded_total)
    if any(not isfinite(v) or v < 0 for v in values) or facts.done_credits > facts.total_credits:
        return None
    if not (0 <= facts.current_gpa <= MAX_POINT):
        return None
    if counted_total <= 0 or counted_done < 0 or counted_done > counted_total + _EPS:
        return None
    if facts.target_gpa is not None and not (0 <= facts.target_gpa <= MAX_POINT):
        return None

    remaining = max(0.0, counted_total - counted_done)
    points_now = counted_done * facts.current_gpa
    max_gpa = (points_now + MAX_POINT * remaining) / counted_total
    min_gpa = (points_now + LOWEST_PASSING_POINT * remaining) / counted_total

    def plan(name: str, threshold: float) -> RankPlan:
        if remaining <= _EPS:
            achievable = round(facts.current_gpa + _EPS, 2) >= threshold
            return RankPlan(name, threshold, None, achievable, achievable)
        needed = (threshold * counted_total - points_now) / remaining
        return RankPlan(
            name,
            threshold,
            max(needed, 0.0),
            round(max_gpa + _EPS, 2) >= threshold,
            round(min_gpa + _EPS, 2) >= threshold,
        )

    plans = [plan(name, threshold) for name, threshold in RANKS]

    target = None
    label = None
    if facts.target_gpa is not None:
        target = plan(f"mục tiêu {facts.target_gpa:.2f}".replace(".", ","), facts.target_gpa)
        label = rank_of(facts.target_gpa)
    elif facts.target_rank:
        threshold = threshold_of(facts.target_rank)
        if threshold is not None:
            target = plan(facts.target_rank.strip().lower(), threshold)
            label = facts.target_rank.strip().lower()

    return GpaAnalysis(
        counted_done=counted_done,
        counted_total=counted_total,
        remaining=remaining,
        points_now=points_now,
        max_gpa=max_gpa,
        min_gpa=min_gpa,
        current_rank=rank_of(facts.current_gpa),
        max_rank=rank_of(max_gpa),
        plans=plans,
        target=target,
        target_label=label,
    )


def _n(value: float) -> str:
    """Số kiểu Việt Nam: dấu phẩy thập phân, bỏ phần thập phân nếu là số nguyên."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def _g(value: float) -> str:
    """Điểm trung bình luôn hiện 2 chữ số thập phân (3,60 chứ không phải 3,6), dấu phẩy kiểu Việt Nam."""
    return f"{value + _EPS:.2f}".replace(".", ",")


def _minimum_average_text(result: GpaAnalysis, target: RankPlan) -> str:
    if target.needed_average is None:
        return "- **Điểm cần đạt ở phần còn lại:** Bạn đã học hết tín chỉ tính điểm."
    if target.guaranteed:
        return "- **Điểm trung bình tối thiểu ở phần còn lại:** **1,00/4,00** nếu các học phần còn lại đều đạt từ D trở lên."

    needed = target.needed_average
    condition = "trước khi làm tròn ĐTBCTL"
    if target.achievable and result.max_gpa + _EPS < target.threshold:
        displayed_cutoff = ceil((target.threshold - _EPS) * 100) / 100
        needed = ((displayed_cutoff - 0.005) * result.counted_total - result.points_now) / result.remaining
        condition = "chỉ chạm mốc sau khi làm tròn ĐTBCTL"

    whole, fraction = f"{needed + _EPS:.4f}".split(".")
    score = f"{whole},{fraction.rstrip('0').ljust(2, '0')}"
    approximate = "≈ " if abs(needed - round(needed, 4)) > _EPS else ""
    limit = " Vượt mức tối đa 4,00 của các học phần còn lại." if needed > MAX_POINT + _EPS else ""
    return f"- **Điểm trung bình tối thiểu ở phần còn lại:** **{approximate}{score}/4,00** ({condition}).{limit}"


def _letter_credit_options(result: GpaAnalysis, threshold: float) -> str:
    """Số TC ÍT NHẤT phải đạt A, B+, B... để chạm mốc, ứng với từng mức điểm của phần còn lại."""
    credits = int(result.remaining)
    if credits != result.remaining or credits < 1:
        return ""
    needed_points = threshold * result.counted_total - result.points_now
    passing = [(letter, point) for letter, point in LETTER_POINTS.items() if point >= LOWEST_PASSING_POINT]

    def at_least(high: float, rest: float) -> int | None:
        if high <= rest:
            return None
        count = max(0, ceil((needed_points - rest * credits - _EPS) / (high - rest)))
        return count if count <= credits else None

    # Chỉ xét phần còn lại ở mức điểm mà riêng nó CHƯA đủ chạm mốc; mức đủ rồi thì không cần thêm TC điểm cao.
    rests = [(letter, point) for letter, point in passing if point * credits + _EPS < needed_points and point < MAX_POINT]
    enough = [letter for letter, point in passing if point * credits + _EPS >= needed_points]
    if not enough or not rests:
        return ""
    if at_least(MAX_POINT, rests[0][1]) == credits:
        return f"Để đạt mốc trước khi làm tròn, cần cả **{credits} tín chỉ đạt A** (Điều 22)."
    columns = [(letter, point) for letter, point in passing if any(at_least(point, rest) is not None for _, rest in rests)]
    rows = [
        f"| {rest_letter} | " + " | ".join("-" if (n := at_least(point, rest)) is None else str(n) for _, point in columns) + " |"
        for rest_letter, rest in rests
    ]
    lead = f"**Tối thiểu {at_least(MAX_POINT, rests[0][1])} tín chỉ A** nếu phần còn lại đều đạt {rests[0][0]}."
    if enough[-1] != "A":
        lead = f"Nếu cả {credits} tín chỉ đều đạt từ **{enough[-1]}** trở lên là đủ. {lead}"
    dash = 'Dấu "-" là mức đó không đủ để chạm mốc. ' if any(" - " in row for row in rows) else ""
    return "\n".join([
        lead,
        "",
        f"**Số tín chỉ ít nhất phải đạt** trong {credits} tín chỉ còn lại, tính trước khi làm tròn (Điều 22). Mỗi ô là một phương án riêng:",
        "",
        "| Các tín chỉ khác đạt | " + " | ".join(f"TC {letter} ít nhất" for letter, _ in columns) + " |",
        "| --- |" + " ---: |" * len(columns),
        *rows,
        "",
        f"{dash}Khi áp dụng, nhớ ghép theo số tín chỉ của từng học phần vì mỗi môn nhận một điểm chữ.",
    ])


def highest_plan(result: GpaAnalysis) -> RankPlan | None:
    """Hạng cao nhất còn đạt được; None nếu không chạm hạng nào, hoặc mục tiêu người dùng hỏi đã là mức đó hay cao hơn."""
    best = next((item for item in result.plans if item.achievable), None)
    target = result.target
    if best and target and target.achievable and target.threshold >= best.threshold:
        return None
    return best


def _highest_rank_section(result: GpaAnalysis) -> list[str]:
    item = highest_plan(result)
    if item is None:
        if any(plan.achievable for plan in result.plans):
            return []  # đã trình bày ở phần mục tiêu
        return ["Với số tín chỉ này, ĐTBCTL chưa chạm được mốc **2,00** của hạng trung bình (Điều 34)."]
    title = f"**Hạng cao nhất bạn còn có thể đạt về điểm: loại {item.rank}** (từ {_g(item.threshold)}, Điều 34)."
    if item.needed_average is None:
        return [title]
    parts = [title, _minimum_average_text(result, item)]
    if not item.guaranteed and result.max_gpa + _EPS >= item.threshold:
        parts.append(_letter_credit_options(result, item.threshold))
    return [part for part in parts if part]


def format_projection(facts: GpaFacts, result: GpaAnalysis) -> str:
    """Render the calculation directly so the numbers are never regenerated by the model."""
    target = result.target
    maximum = f"**{_g(result.max_gpa)}**"
    summary = (
        f"Nếu tất cả số tín chỉ đã nêu đều được tính điểm, ĐTBCTL tối đa là {maximum}."
        if facts.assumed_all_counted
        else f"Điểm trung bình chung tích lũy (ĐTBCTL) tối đa là {maximum}."
    )
    if target:
        verdict = "có thể" if target.achievable else "không thể"
        if facts.target_gpa is not None:
            summary += f" Với số tín chỉ này, bạn **{verdict}** đạt mục tiêu **{_g(target.threshold)}/4,00**."
        else:
            summary += f" Với số tín chỉ này, bạn **{verdict}** đạt ngưỡng **{_g(target.threshold)}** của loại {target.rank} về điểm (Điều 34)."

    lines = [summary]
    if target:
        lines.append(_minimum_average_text(result, target))
    lines.append(f"- Tín chỉ tính điểm theo Điều 24: **{_n(result.counted_done)}** đã học trên **{_n(result.counted_total)}** của chương trình.")
    if facts.excluded_done or facts.excluded_total:
        lines.append("- Các số ở trên đã loại tín chỉ không tính điểm theo thông tin bạn cung cấp. Với phần đã học, học phần điểm M không tính vào ĐTBCTL (Điều 22).")
    program_remaining = facts.total_credits - facts.done_credits
    if program_remaining > result.remaining + _EPS:
        lines.append(
            f"- Theo tổng chương trình bạn nêu, còn **{_n(program_remaining)} tín chỉ**, "
            f"trong đó **{_n(result.remaining)} tín chỉ** được tính vào ĐTBCTL."
        )
    if result.remaining > _EPS:
        lines.append(
            f"- Nếu **{_n(result.remaining)} tín chỉ còn lại tính điểm** đều đạt A (4,0): "
            f"({_n(result.counted_done)} × {_g(facts.current_gpa)} + {_n(result.remaining)} × 4,0) "
            f"÷ {_n(result.counted_total)} ≈ **{_g(result.max_gpa)}**."
        )
        if target and target.achievable and not target.guaranteed and result.max_gpa + _EPS >= target.threshold:
            options = _letter_credit_options(result, target.threshold)
            if options:
                lines.append(options)
    lines.extend(_highest_rank_section(result))
    if facts.assumed_all_counted:
        lines.append("Bạn cho mình biết số tín chỉ không tính điểm trong phần đã học và trong cả chương trình để mình tính lại theo số thực tế nhé.")
    return "\n\n".join(lines)


def format_report(facts: GpaFacts, result: GpaAnalysis) -> str:
    """Khối văn bản đưa vào prompt: các con số đã tính sẵn để LLM chỉ việc diễn giải."""
    lines = [
        "KẾT QUẢ TÍNH SẴN (đã tính bằng máy tính, chính xác): dùng NGUYÊN các con số và kết luận này, KHÔNG tự tính lại.",
        f"- C (TC đã học được tính điểm) = {_n(result.counted_done)}; T (tổng TC chương trình được tính điểm) = {_n(result.counted_total)};"
        f" còn lại = {_n(result.remaining)} TC.",
    ]
    if facts.assumed_all_counted:
        lines.append(
            "- GIẢ ĐỊNH: người dùng chưa cho biết số TC không tính điểm, nên coi mọi TC đều được tính vào ĐTBCTL. "
            "Hãy nói rõ giả định này và hỏi hai số: TC học phần điều kiện/điểm M trong phần đã học, và tổng TC học phần điều kiện của chương trình."
        )
    else:
        lines.append(
            f"- Phần đã học đã loại {_n(facts.excluded_done or 0)} TC không tính vào ĐTBCTL. "
            f"Tổng chương trình đã loại {_n(facts.excluded_total or 0)} TC học phần điều kiện."
        )
    lines.append(f"- ĐTBCTL hiện tại = {_g(facts.current_gpa)} (hạng hiện tại: {result.current_rank or 'chưa đạt hạng trung bình'}).")
    lines.append(f"- Tổng điểm hệ 4 hiện có = {_n(result.counted_done)} x {_g(facts.current_gpa)} = {_n(result.points_now)}.")
    if result.remaining > _EPS:
        lines.append(
            f"- Nếu {_n(result.remaining)} TC còn lại đều đạt A (4,0): ĐTBCTL TỐI ĐA = "
            f"({_n(result.points_now)} + {_n(result.remaining)} x 4,0) / {_n(result.counted_total)} = {_g(result.max_gpa)}"
            + f" (hạng tối đa: {result.max_rank or 'chưa đạt hạng trung bình'})."
        )
    else:
        lines.append("- Đã học hết số TC được tính điểm: ĐTBCTL hiện tại cũng là kết quả cuối cùng.")
    lines.append("- Điểm trung bình cần đạt ở phần còn lại (chỉ nêu hạng/mốc người dùng hỏi và hạng cao nhất còn đạt được, KHÔNG bàn các hạng thấp hơn):")
    # Chỉ hạng người dùng hỏi và hạng cao nhất còn đạt được; hạng thấp hơn không cần bàn.
    best = highest_plan(result)
    shown = [item for item in (result.target, best) if item is not None] or result.plans[-1:]
    for item in shown:
        if item.needed_average is None:
            verdict = "ĐẠT" if item.achievable else "KHÔNG đạt"
            lines.append(f"  + loại {item.rank} (từ {_g(item.threshold)}): {verdict}")
            continue
        verdict = "CÓ THỂ" if item.achievable else "KHÔNG THỂ"
        needed = _g(item.needed_average)
        if item.needed_average <= _EPS or item.guaranteed:
            note = "đã chắc chắn đạt, nếu các học phần còn lại đều từ D trở lên"
        elif item.needed_average <= MAX_POINT + _EPS:
            note = f"cần điểm trung bình {needed}/4,00 ở phần còn lại"
        else:
            note = f"cần điểm trung bình {needed}, vượt mức tối đa 4,00"
        lines.append(f"  + loại {item.rank} (từ {_g(item.threshold)}): {verdict} ({note})")
        if item.achievable and not item.guaranteed and result.max_gpa + _EPS >= item.threshold:
            options = _letter_credit_options(result, item.threshold)
            if options:
                lines.append(f"    Số tín chỉ A, B+, B... ít nhất cần đạt cho loại {item.rank} (trình bày nguyên bảng này):\n{options}")
    if result.target is not None:
        tgt = result.target
        verdict = "CÓ THỂ" if tgt.achievable else "KHÔNG THỂ"
        lines.append(
            f"- ĐIỀU NGƯỜI DÙNG HỎI ({tgt.rank}, ngưỡng {_g(tgt.threshold)}): kết luận = {verdict}. "
            "Mở đầu câu trả lời bằng kết luận này kèm con số ĐTBCTL tối đa."
        )
        if tgt.achievable and result.remaining > _EPS:
            if tgt.guaranteed:
                lines.append(
                    f"- ĐỘ CHẮC CHẮN: ĐÃ CHẮC CHẮN đạt loại {tgt.rank}: kể cả khi {_n(result.remaining)} TC còn lại chỉ được điểm D (1,0), "
                    f"ĐTBCTL tối thiểu vẫn là {_g(result.min_gpa)}, không thấp hơn {_g(tgt.threshold)}."
                )
            else:
                lines.append(
                    f"- ĐỘ CHẮC CHẮN: CHƯA CHẮC CHẮN. Nếu {_n(result.remaining)} TC còn lại chỉ được điểm D (1,0) thì ĐTBCTL chỉ còn "
                    f"{_g(result.min_gpa)}, thấp hơn {_g(tgt.threshold)}. Phải giữ điểm trung bình từ {_g(tgt.needed_average)} trở lên ở phần còn lại. "
                    "Nếu người dùng hỏi \"đã chắc chắn chưa/giữ được không\" thì mở đầu bằng \"Chưa chắc chắn\"."
                )
        if not tgt.achievable:
            lines.append(
                "- Khi KHÔNG THỂ: cách duy nhất là học cải thiện điểm (điểm cũ được thay bằng điểm cao nhất, Điều 17 và 24); "
                "mỗi TC nâng từ C (2,0) lên A (4,0) thêm 2,0 điểm vào tổng điểm hệ 4."
            )
    return "\n".join(lines)
