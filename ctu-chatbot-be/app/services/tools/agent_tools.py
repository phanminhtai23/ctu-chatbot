"""Bộ công cụ của Agent CTU trong một lượt chat.

Mỗi công cụ có tham số `purpose`: model tự ghi ngắn gọn mình gọi công cụ để làm gì; giao diện dùng nó làm tên bước
trong timeline suy luận (thiếu thì dùng tên mặc định trong app.services.chat.trace.TOOL_LABELS). Công cụ không dùng
`purpose` để làm gì khác.
"""

import logging

from langchain_core.tools import StructuredTool

from app.services.chat.scope import REGULATION
from app.services.rag.citations import cited_sources
from app.services.tools.calculator import calculate_text, compare_text, plan_gpa_grades_text, project_gpa_text, rank_scholarship_text
from app.services.tools.web_search import WebSearchSession

logger = logging.getLogger("app.chat")

MAX_DOCUMENT_SEARCHES = 4
PURPOSE_HELP = (
    "`purpose`: 3-8 từ tiếng Việt nói bạn gọi công cụ để làm gì (hiện cho người dùng xem), "
    "ví dụ \"Tra cách tính ĐTBCTL\", \"Tính ĐTBCTL tối đa\"."
)


class DocumentSearch:
    """Tìm theo ý nghĩa trong các tài liệu (vector DB) đang bật; gom các Điều đã tìm được để gắn tham chiếu."""

    def __init__(self, retriever, documents: list[dict], max_searches: int = MAX_DOCUMENT_SEARCHES):
        self._retriever = retriever
        self._documents = {node["id"]: node for node in documents}
        self._max = max_searches
        self._count = 0
        self.hits: dict[str, list] = {}  # id tài liệu -> các Điều đã đưa cho model

    @property
    def labels(self) -> dict[str, str]:
        return {node_id: node["label"] for node_id, node in self._documents.items()}

    def _retrieve(self, node: dict, query: str) -> list:
        # Quy chế học vụ nằm ở kho mặc định của retriever (như trước đây); tài liệu khác có collection riêng.
        collection = None if node["id"] == REGULATION else node.get("collection")
        try:
            return self._retriever.retrieve(query, collection=collection) if collection else self._retriever.retrieve(query)
        except TypeError:
            return self._retriever.retrieve(query)

    def _remember(self, node: dict, found: list) -> list:
        known = self.hits.setdefault(node["id"], [])
        seen = {hit.article for hit in known}
        new = [hit for hit in found if hit.article not in seen]
        known.extend(new)
        return new

    def search(self, query: str, document: str = "", purpose: str = "") -> str:
        wanted = document.strip()
        if wanted in {"", "all", "*"} and len(self._documents) > 1:
            return self._search_all(query)
        node = self._documents.get(wanted)
        if node is None and len(self._documents) == 1:
            node = next(iter(self._documents.values()))
        if node is None:
            ids = ", ".join(self._documents)
            return f"LỖI: không có tài liệu {document!r}. Chọn đúng một id trong: {ids}, hoặc để trống để tìm trong tất cả."
        if not query.strip():
            return "LỖI: thiếu nội dung cần tìm (query)."
        if self._count >= self._max:
            return "LỖI: đã tra cứu đủ số lần cho phép trong lượt này; hãy trả lời dựa trên các Điều đã có."
        self._count += 1
        try:
            found = self._retrieve(node, query)
        except Exception as exc:  # noqa: BLE001 - tra cứu hỏng thì model vẫn trả lời bằng những gì đã có
            logger.warning("Tra cứu tài liệu %s lỗi: %s", node["id"], exc)
            return "LỖI: chưa tra cứu được tài liệu lúc này."
        new = self._remember(node, found)
        header = f"Kết quả trong tài liệu: {node['label']}"
        if not new:
            listed = ", ".join(f"Điều {hit.article}" for hit in found) or "không có Điều nào"
            return f"{header}\nKhông có Điều nào mới ngoài các kết quả đã trả trước đó ({listed})."
        return header + "\n\n" + "\n\n---\n\n".join(hit.text for hit in new)

    def _search_all(self, query: str, limit: int = 6) -> str:
        """Tìm trong mọi tài liệu, xếp theo độ giống, ghi rõ mỗi Điều thuộc tài liệu nào."""
        if not query.strip():
            return "LỖI: thiếu nội dung cần tìm (query)."
        if self._count >= self._max:
            return "LỖI: đã tra cứu đủ số lần cho phép trong lượt này; hãy trả lời dựa trên các Điều đã có."
        self._count += 1
        scored: list[tuple[float, dict, object]] = []
        for node in self._documents.values():
            try:
                scored += [(hit.score, node, hit) for hit in self._retrieve(node, query)]
            except Exception as exc:  # noqa: BLE001
                logger.warning("Tra cứu tài liệu %s lỗi: %s", node["id"], exc)
        if not scored:
            return "LỖI: chưa tra cứu được tài liệu lúc này."
        scored.sort(key=lambda item: item[0], reverse=True)
        parts: list[str] = []
        for _, node, hit in scored[:limit]:
            if self._remember(node, [hit]):
                parts.append(f"[Tài liệu: {node['label']} (id \"{node['id']}\")]\n{hit.text}")
        if not parts:
            return "Không có Điều nào mới ngoài các kết quả đã trả trước đó."
        return "Kết quả tìm trong tất cả tài liệu (giống nhất trước):\n\n" + "\n\n---\n\n".join(parts)

    def all_hits(self) -> list:
        return [hit for hits in self.hits.values() for hit in hits]

    def sources_for(self, answer: str) -> list[dict]:
        """Các Điều câu trả lời nhắc tới, kèm link tới đúng phiên bản tài liệu nếu có."""
        sources: list[dict] = []
        for node_id, hits in self.hits.items():
            node = self._documents[node_id]
            for source in cited_sources(answer, hits):
                if node.get("document_slug") and node.get("version"):
                    source["document_url"] = (
                        f"/api/v1/documents/catalog/{node['document_slug']}/{node['version']}/source"
                    )
                sources.append(source)
        return sources

    def as_tool(self) -> StructuredTool:
        ids = ", ".join(f"\"{node_id}\" ({node['label']})" for node_id, node in self._documents.items())

        def search_documents(query: str, document: str = "", purpose: str = "") -> str:
            return self.search(query, document, purpose)

        return StructuredTool.from_function(
            func=search_documents,
            name="search_documents",
            description=(
                "Tìm theo ý nghĩa trong các tài liệu chính thức của Trường (xem TÀI LIỆU CÓ THỂ TRA CỨU); trả về nguyên văn "
                f"các Điều liên quan. `document`: id tài liệu cần tìm, một trong {ids}; ĐỂ TRỐNG khi chưa chắc tài liệu nào "
                "để tìm trong tất cả. `query`: câu truy vấn ngắn bằng tiếng Việt về nội dung cần tìm (có thể ghi 'Điều 24'). "
                + PURPOSE_HELP
            ),
        )


def web_tool(session: WebSearchSession) -> StructuredTool:
    def web_search(query: str, purpose: str = "") -> str:
        return session.search(query)

    return StructuredTool.from_function(
        func=web_search,
        name="web_search",
        description=(
            "Tìm trên web (ưu tiên ctu.edu.vn) cho thông tin của Trường KHÔNG có trong tài liệu: học phí, lịch, "
            "thông báo, tuyển sinh, liên hệ... Chỉ dùng khi các tài liệu không trả lời được. "
            "`query`: truy vấn ngắn, nên có \"Đại học Cần Thơ\" và năm nếu liên quan. " + PURPOSE_HELP
        ),
    )


def _calculate(expression: str, purpose: str = "") -> str:
    return calculate_text(expression)


def _compare(a: str, b: str, purpose: str = "") -> str:
    return compare_text(a, b)


CALCULATE_TOOL = StructuredTool.from_function(
    func=_calculate,
    name="calculate",
    description=(
        "Máy tính chính xác. LUÔN dùng cho MỌI phép tính (cộng, trừ, nhân, chia, trung bình có trọng số, phần trăm), "
        "không tự tính nhẩm. `expression`: biểu thức + - * / ** và ngoặc, hàm min, max, abs, round(x, n); dùng dấu CHẤM "
        "cho số thập phân (3.2). Ví dụ \"(3*4 + 2*3.5) / (3 + 2)\". Kết quả gồm giá trị chi tiết và làm tròn 2 chữ số. "
        + PURPOSE_HELP
    ),
)

COMPARE_TOOL = StructuredTool.from_function(
    func=_compare,
    name="compare_numbers",
    description=(
        "So sánh chính xác hai số/biểu thức. LUÔN dùng khi cần so với một ngưỡng hay giới hạn. `a`: giá trị cần xét, "
        "`b`: ngưỡng (dấu CHẤM cho số thập phân). Kết quả nêu ĐÚNG/SAI cho \"vượt quá\" (>), \"từ ... trở lên\" (>=), "
        "\"dưới\" (<), \"tối đa\" (<=), \"đúng bằng\" (=). " + PURPOSE_HELP
    ),
)

def _project_gpa(total_credits: str, earned_credits: str, current_gpa: str, target_gpa: str, purpose: str = "") -> str:
    return project_gpa_text(total_credits, earned_credits, current_gpa, target_gpa)


PROJECT_GPA_TOOL = StructuredTool.from_function(
    func=_project_gpa,
    name="project_gpa",
    description=(
        "Dự phóng ĐTBCTL toàn khóa (thang 4) để trả lời \"có đạt hạng / mốc điểm được không\". "
        "Chỉ gọi khi người dùng đã xác nhận phạm vi của cả hai số tín chỉ. \"Đã học X tín chỉ\" và \"chương trình Y tín chỉ\" "
        "tự chúng chưa đủ. Nếu còn thiếu, hỏi phần đã học có gồm F, học phần điều kiện hoặc điểm M trước, rồi xác nhận "
        "tổng chương trình có gồm học phần điều kiện không. Đủ dữ kiện thì dùng công cụ này thay vì tự tính. "
        "`total_credits`: tổng TC tính điểm của chương trình; `earned_credits`: TC tính điểm đã học; `current_gpa`: ĐTBCTL hiện tại; "
        "`target_gpa`: mốc cần đạt (xuất sắc 3.6, giỏi 3.2, khá 2.5, trung bình 2.0). Dấu CHẤM cho số thập phân. Trả về KẾT LUẬN "
        "(CHẮC CHẮN ĐẠT / CÓ THỂ / KHÔNG THỂ), ĐTBCTL tối đa, điểm trung bình cần đạt ở phần còn lại và mức nếu chỉ đạt D. "
        + PURPOSE_HELP
    ),
)

def _plan_gpa_grades(
    total_credits: str, earned_credits: str, current_gpa: str, target_gpa: str,
    higher_grade: str = "", other_grade: str = "", purpose: str = "",
) -> str:
    return plan_gpa_grades_text(total_credits, earned_credits, current_gpa, target_gpa, higher_grade, other_grade)


PLAN_GPA_GRADES_TOOL = StructuredTool.from_function(
    func=_plan_gpa_grades,
    name="plan_gpa_grades",
    description=(
        "Tính tối thiểu cần bao nhiêu tín chỉ điểm A, B+, B, C+, C, D+, D để đạt một mốc ĐTBCTL trước khi làm tròn. "
        "Chỉ gọi sau khi đã xác nhận hai số tín chỉ dùng tính ĐTBCTL: `earned_credits` đã học và `total_credits` toàn chương trình. "
        "Cần thêm `current_gpa` và `target_gpa` trên thang 4, dùng dấu chấm thập phân. "
        "Nếu người dùng muốn một cặp cụ thể, truyền cả `higher_grade` và `other_grade` (ví dụ A và B+). "
        "Bỏ trống cả hai để xem các phương án. Mỗi phương án trả tín chỉ của mức cao tối thiểu và tín chỉ còn lại ở mức kia. "
        "Kết quả cũng có mức tối đa và trung bình cần đạt, nên không cần gọi lại project_gpa cho cùng đầu vào. "
        + PURPOSE_HELP
    ),
)

def _rank_scholarship(students: str, purpose: str = "") -> str:
    return rank_scholarship_text(students)


RANK_SCHOLARSHIP_TOOL = StructuredTool.from_function(
    func=_rank_scholarship,
    name="rank_scholarship",
    description=(
        "Xếp mức học bổng khuyến khích học tập (xuất sắc, giỏi, khá) và thứ tự xét theo Điều 9. LUÔN dùng khi người dùng cho "
        "ĐTBCHK và ĐRL của một hay nhiều sinh viên rồi hỏi mức học bổng hoặc ai được xét trước; không tự xếp loại. "
        "`students`: mỗi người dạng \"tên:ĐTBCHK:ĐRL\", cách nhau bằng dấu chấm phẩy, dấu CHẤM cho số thập phân, "
        "ví dụ \"Lan:3.45:82; Minh:3.1:95\". Thiếu ĐTBCHK hoặc ĐRL của ai thì hỏi lại, không đoán. " + PURPOSE_HELP
    ),
)

MATH_TOOLS = [CALCULATE_TOOL, COMPARE_TOOL, PROJECT_GPA_TOOL, PLAN_GPA_GRADES_TOOL, RANK_SCHOLARSHIP_TOOL]
