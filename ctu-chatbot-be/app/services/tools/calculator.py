"""Công cụ máy tính cho chatbot: tính chính xác các phép + - * / ** và vài hàm đơn giản, an toàn (không dùng eval).

LLM nhỏ hay chia/nhân sai khi tự tính nhẩm. Công cụ này tính bằng phân số (Fraction) nên không có sai số số thực,
và trả cả giá trị làm tròn 2 chữ số thập phân (kiểu điểm học tập) lẫn giá trị chi tiết.
"""

import ast
import operator
import re
from fractions import Fraction
from itertools import combinations
from math import ceil

from langchain_core.tools import tool

MAX_EXPRESSION_LENGTH = 300
MAX_NODES = 120
MAX_EXPONENT = 8
MAX_ABS_VALUE = Fraction(10) ** 15

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


class CalculatorError(ValueError):
    """Biểu thức sai cú pháp, không được phép hoặc không tính được."""


def round_half_up(value: Fraction, digits: int = 2) -> Fraction:
    """Làm tròn kiểu thông thường (0,5 làm tròn lên) như cách làm tròn điểm; không dùng round() của Python (làm tròn chẵn)."""
    scale = Fraction(10) ** digits
    scaled = value * scale
    sign = 1 if scaled >= 0 else -1
    return Fraction(sign * int(abs(scaled) + Fraction(1, 2)), 1) / scale


def format_number(value: Fraction, digits: int = 2) -> str:
    """Số kiểu Việt Nam: dấu phẩy thập phân, giữ đủ `digits` chữ số (3,60 chứ không phải 3,6)."""
    rounded = round_half_up(value, digits)
    text = f"{float(rounded):.{digits}f}"
    return text.replace(".", ",")


def _normalize(expression: str) -> str:
    text = expression.strip()
    text = text.replace("×", "*").replace("÷", "/").replace("^", "**").replace("−", "-").replace("–", "-")
    text = re.sub(r"(?<=\d)\s*[xX]\s*(?=[\d(])", "*", text)  # "3 x 4" -> "3*4"
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", text)  # "5%" -> "(5/100)"
    return text


class _Evaluator(ast.NodeVisitor):
    def __init__(self) -> None:
        self.nodes = 0

    def visit(self, node):  # noqa: D401
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise CalculatorError("Biểu thức quá dài.")
        return super().visit(node)

    def generic_visit(self, node):
        raise CalculatorError(f"Không hỗ trợ cú pháp {type(node).__name__}.")

    def visit_Expression(self, node):
        return self.visit(node.body)

    def visit_Constant(self, node):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalculatorError("Chỉ được dùng số.")
        return Fraction(str(node.value))  # từ chuỗi để "0.1" là đúng 1/10, không phải số thực nhị phân

    def visit_UnaryOp(self, node):
        op = _UNARY_OPS.get(type(node.op))
        if op is None:
            raise CalculatorError("Phép toán một ngôi không được hỗ trợ.")
        return op(self.visit(node.operand))

    def visit_BinOp(self, node):
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise CalculatorError("Phép toán không được hỗ trợ (chỉ + - * / ** và ngoặc).")
        left, right = self.visit(node.left), self.visit(node.right)
        if isinstance(node.op, ast.Div) and right == 0:
            raise CalculatorError("Chia cho 0.")
        if isinstance(node.op, ast.Pow):
            if right.denominator != 1 or abs(right) > MAX_EXPONENT:
                raise CalculatorError(f"Số mũ phải là số nguyên có giá trị tuyệt đối tối đa {MAX_EXPONENT}.")
            if left == 0 and right < 0:
                raise CalculatorError("Chia cho 0.")
            result = left ** int(right)
        else:
            result = op(left, right)
        if abs(result) > MAX_ABS_VALUE:
            raise CalculatorError("Kết quả quá lớn.")
        return result

    def visit_Call(self, node):
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise CalculatorError("Hàm không được hỗ trợ.")
        name = node.func.id
        args = [self.visit(a) for a in node.args]
        if name in ("min", "max") and args:
            return min(args) if name == "min" else max(args)
        if name == "abs" and len(args) == 1:
            return abs(args[0])
        if name == "round" and len(args) in (1, 2):
            digits = int(args[1]) if len(args) == 2 and args[1].denominator == 1 else 0
            return round_half_up(args[0], max(0, min(6, digits)))
        raise CalculatorError(f"Hàm {name}() không được hỗ trợ (chỉ có min, max, abs, round).")


def evaluate(expression: str) -> Fraction:
    """Tính biểu thức, trả về phân số chính xác. Ném CalculatorError nếu biểu thức không hợp lệ."""
    if not expression or not expression.strip():
        raise CalculatorError("Biểu thức rỗng.")
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise CalculatorError("Biểu thức quá dài.")
    text = _normalize(expression)
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise CalculatorError("Sai cú pháp. Hãy dùng dấu chấm cho số thập phân, ví dụ 3.2 * 100.") from exc
    return _Evaluator().visit(tree)


def calculate_text(expression: str) -> str:
    """Kết quả dạng chữ cho LLM: có giá trị làm tròn 2 chữ số và giá trị chi tiết 4 chữ số."""
    try:
        value = evaluate(expression)
    except CalculatorError as exc:
        return f"LỖI: {exc}"
    if value.denominator == 1:
        return f"{expression.strip()} = {int(value)}"
    return (
        f"{expression.strip()} = {format_number(value, 4)} "
        f"(làm tròn 2 chữ số thập phân: {format_number(value, 2)})"
    )


@tool
def calculate(expression: str) -> str:
    """Máy tính chính xác. LUÔN dùng công cụ này cho MỌI phép tính (cộng, trừ, nhân, chia, trung bình có trọng số, phần trăm), không tự tính nhẩm.

    Tham số `expression` là biểu thức số học: + - * / ** và ngoặc, các hàm min, max, abs, round(x, n).
    Dùng dấu CHẤM cho số thập phân (3.2 chứ không phải 3,2); dấu phẩy chỉ để ngăn cách đối số hàm.
    Ví dụ: "(3*4 + 2*3.5 + 4*2) / 9" (trung bình có trọng số theo tín chỉ), "(100*3.2 + 51*4) / 151", "8/120*100".
    Kết quả trả về gồm giá trị chi tiết và giá trị làm tròn 2 chữ số thập phân.
    """
    return calculate_text(expression)


def compare_text(a: str, b: str) -> str:
    """So sánh hai biểu thức số: nêu rõ quan hệ và ĐÚNG/SAI cho từng cách nói trong văn bản quy định."""
    try:
        left, right = evaluate(a), evaluate(b)
    except CalculatorError as exc:
        return f"LỖI: {exc}"

    def show(v: Fraction) -> str:
        return str(int(v)) if v.denominator == 1 else f"{format_number(v, 4)}"

    def yes(cond: bool) -> str:
        return "ĐÚNG" if cond else "SAI"

    if left > right:
        relation = "A LỚN HƠN B"
    elif left < right:
        relation = "A NHỎ HƠN B"
    else:
        relation = "A BẰNG B"
    return "\n".join(
        [
            f"A = {a.strip()} = {show(left)}; B = {b.strip()} = {show(right)}. => {relation}.",
            f'- A > B  ("vượt quá", "lớn hơn", "trên", "nhiều hơn"): {yes(left > right)}',
            f'- A >= B ("từ ... trở lên", "ít nhất", "không dưới", "đạt"): {yes(left >= right)}',
            f'- A < B  ("dưới", "nhỏ hơn", "ít hơn"): {yes(left < right)}',
            f'- A <= B ("tối đa", "không quá", "không vượt quá"): {yes(left <= right)}',
            f'- A = B  ("đúng bằng"): {yes(left == right)}',
        ]
    )


@tool
def compare_numbers(a: str, b: str) -> str:
    """So sánh hai số/biểu thức một cách chính xác. LUÔN dùng công cụ này mỗi khi cần so sánh với một ngưỡng hay giới hạn, không tự so sánh.

    `a` là giá trị cần xét, `b` là ngưỡng/giới hạn (cả hai là biểu thức số, dùng dấu CHẤM cho số thập phân).
    Kết quả cho biết ĐÚNG/SAI với từng cách nói trong quy định: "vượt quá" (>), "từ ... trở lên"/"ít nhất" (>=),
    "dưới" (<), "tối đa"/"không quá" (<=), "đúng bằng" (=). Lưu ý đúng bằng ngưỡng thì "vượt quá" và "dưới" đều SAI.
    Ví dụ: a="8/16*100", b="50" (TC không đạt có vượt quá 50% không?); a="3.6", b="3.6".
    """
    return compare_text(a, b)


CALCULATOR_TOOLS = [calculate, compare_numbers]

_PASSING_GRADES = {grade: Fraction(points, 2) for grade, points in (
    ("A", 8), ("B+", 7), ("B", 6), ("C+", 5), ("C", 4), ("D+", 3), ("D", 2),
)}


def _projection_inputs(
    total_credits: str, earned_credits: str, current_gpa: str, target_gpa: str,
) -> tuple[Fraction, Fraction, Fraction, Fraction]:
    total, earned, gpa, target = (evaluate(str(x)) for x in (total_credits, earned_credits, current_gpa, target_gpa))
    if total <= 0 or earned < 0 or earned > total:
        raise CalculatorError("số tín chỉ không hợp lệ (cần 0 ≤ tín chỉ đã học ≤ tổng tín chỉ, tổng > 0).")
    if not (0 <= gpa <= 4 and 0 <= target <= 4):
        raise CalculatorError("ĐTBCTL và mục tiêu phải nằm trong thang 0 đến 4.")
    return total, earned, gpa, target


def project_gpa_text(total_credits: str, earned_credits: str, current_gpa: str, target_gpa: str) -> str:
    """Dự phóng ĐTBCTL toàn khóa (thang 4): mức tối đa, điểm cần đạt ở phần còn lại, mức tối thiểu nếu chỉ đạt D.

    Chỉ làm toán trên bốn con số model đã đọc từ câu hỏi; không đọc câu chữ của người dùng.
    """
    try:
        total, earned, gpa, target = _projection_inputs(total_credits, earned_credits, current_gpa, target_gpa)
    except CalculatorError as exc:
        return f"LỖI: {exc}"
    points = earned * gpa
    remaining = total - earned
    best = (points + remaining * 4) / total
    worst = (points + remaining * 1) / total
    best_r, worst_r, target_r = round_half_up(best, 2), round_half_up(worst, 2), round_half_up(target, 2)
    lines = [
        f"Điểm hiện có P = {format_number(earned, 0) if earned.denominator == 1 else format_number(earned)} × {format_number(gpa)} = {format_number(points)}",
        f"Tín chỉ còn lại R = {format_number(total, 0)} − {format_number(earned, 0)} = {format_number(remaining, 0)}",
        f"ĐTBCTL tối đa (phần còn lại toàn A) = (P + R × 4,0) / {format_number(total, 0)} = {format_number(best, 4)} → làm tròn {format_number(best)}",
    ]
    if remaining > 0:
        need = (target * total - points) / remaining
        lines.append(f"Điểm trung bình cần đạt ở {format_number(remaining, 0)} tín chỉ còn lại = ({format_number(target)} × {format_number(total, 0)} − P) / R = {format_number(need, 4)} → làm tròn {format_number(need)}")
    lines.append(f"ĐTBCTL nếu phần còn lại chỉ đạt D (1,0) = {format_number(worst, 4)} → làm tròn {format_number(worst)}")
    if worst_r >= target_r:
        verdict = f"KẾT LUẬN: CHẮC CHẮN ĐẠT mốc {format_number(target)} (kể cả khi phần còn lại chỉ đạt D)."
    elif best_r >= target_r:
        verdict = f"KẾT LUẬN: CÓ THỂ đạt mốc {format_number(target)} (tối đa {format_number(best)} ≥ {format_number(target)})."
    else:
        verdict = f"KẾT LUẬN: KHÔNG THỂ đạt mốc {format_number(target)} chỉ bằng phần còn lại (tối đa {format_number(best)} < {format_number(target)})."
    return verdict + "\n" + "\n".join(lines)


def plan_gpa_grades_text(
    total_credits: str, earned_credits: str, current_gpa: str, target_gpa: str,
    higher_grade: str = "", other_grade: str = "",
) -> str:
    """Tìm số tín chỉ điểm cao ít nhất cho từng cặp điểm chữ, so với mốc chưa làm tròn."""
    try:
        total, earned, gpa, target = _projection_inputs(total_credits, earned_credits, current_gpa, target_gpa)
    except CalculatorError as exc:
        return f"LỖI: {exc}"
    if total.denominator != 1 or earned.denominator != 1:
        return "LỖI: cần số tín chỉ nguyên để lập phương án theo từng tín chỉ."

    high, low = higher_grade.strip().upper(), other_grade.strip().upper()
    if (high or low) and (
        high not in _PASSING_GRADES or low not in _PASSING_GRADES or _PASSING_GRADES[high] <= _PASSING_GRADES[low]
    ):
        return "LỖI: hãy chọn hai mức điểm khác nhau từ A, B+, B, C+, C, D+, D, với mức cao đứng trước."

    remaining = int(total - earned)
    target_text = format_number(target, 2 if (target * 100).denominator == 1 else 4)
    if remaining == 0:
        status = "Đã đạt mốc" if gpa >= target else "Chưa đạt mốc"
        return f"Đã hết tín chỉ còn lại. {status} {target_text} trước khi làm tròn. ĐTBCTL hiện tại {format_number(gpa)}."

    points = earned * gpa
    needed_points = target * total - points
    maximum = (points + remaining * _PASSING_GRADES["A"]) / total
    needed_average = needed_points / remaining
    overview = (
        f"Còn {remaining} tín chỉ tính điểm. Mốc ĐTBCTL {target_text} tính trước khi làm tròn. "
        f"ĐTBCTL tối đa {format_number(maximum)}."
    )
    if maximum < target:
        return f"Không thể đạt mốc trước khi làm tròn dù cả {remaining} tín chỉ đều đạt A.\n{overview}"
    if needed_average > _PASSING_GRADES["D"]:
        overview += f" Trung bình phần còn lại cần đạt khoảng {format_number(needed_average, 4)}."

    # Mỗi tín chỉ đổi từ điểm thấp lên cao bù đúng phần chênh lệch hai điểm hệ 4.
    uniform = min((grade for grade, value in _PASSING_GRADES.items() if value >= needed_average), key=_PASSING_GRADES.__getitem__)
    lines = [overview, f"Nếu cả {remaining} tín chỉ đều đạt {uniform} thì đủ mốc."]
    if high:
        pairs = [(high, low)]
    else:
        pairs = [
            (upper, lower) for upper, lower in combinations(_PASSING_GRADES, 2)
            if _PASSING_GRADES[lower] < needed_average <= _PASSING_GRADES[upper]
        ]

    all_high_plans: set[str] = set()
    for upper, lower in pairs:
        upper_points, lower_points = _PASSING_GRADES[upper], _PASSING_GRADES[lower]
        count = max(0, ceil((needed_points - remaining * lower_points) / (upper_points - lower_points)))
        if count > remaining:
            lines.append(f"Chỉ dùng {upper} và {lower} thì không đủ mốc, kể cả toàn {upper}.")
            continue
        if count == remaining and upper in all_high_plans:
            continue
        if count == remaining:
            all_high_plans.add(upper)
        other_count = remaining - count
        final_gpa = (points + count * upper_points + other_count * lower_points) / total
        lines.append(
            f"- Ít nhất {count} tín chỉ {upper} và {other_count} tín chỉ {lower} → ĐTBCTL {format_number(final_gpa)}."
        )

    lines.append("Mỗi dòng là một phương án riêng theo số tín chỉ. Khi áp dụng, ghép theo số tín chỉ thực tế của từng môn.")
    return "\n".join(lines)
