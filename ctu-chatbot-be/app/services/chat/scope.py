"""Guardrail phạm vi: câu hỏi này thuộc văn bản quy chế (RAG) hay phải tìm web, hay không liên quan?

Bốn tuyến (route):
- smalltalk: chào hỏi, cảm ơn, hỏi bot là ai -> trả lời ngắn, không cần tra cứu.
- regulation: thuộc QĐ 3266 -> RAG như cũ.
- external: về Trường/việc học nhưng ngoài quy chế (học phí, lịch thi, ký túc xá...) -> bật công cụ `web_search`.
- offtopic: không liên quan học vụ -> từ chối lịch sự, không tìm web.

Điểm giống nhất (cosine) của lần tra cứu RAG đã đo: câu thuộc quy chế 0,68-0,83; câu ngoài quy chế nhưng về CTU
0,62-0,74; câu không liên quan 0,52-0,59. Hai nhóm đầu chồng lên nhau nên chỉ dùng điểm cho các vùng rõ ràng,
vùng giữa nhờ một lần gọi LLM phân loại. Mọi lỗi đều quay về `regulation` (hành vi cũ, an toàn).
"""

import logging
import re
from collections.abc import Iterator
from typing import Protocol

from langchain_core.messages import AIMessageChunk, BaseMessage, HumanMessage, SystemMessage

from app.services.chat.text import message_text
from app.services.llm.gemini import DecisionClient

logger = logging.getLogger("app.chat")

REGULATION, EXTERNAL, OFFTOPIC, SMALLTALK = "regulation", "external", "offtopic", "smalltalk"
ROUTES = (REGULATION, EXTERNAL, OFFTOPIC, SMALLTALK)

HIGH_SCORE = 0.75  # từ đây trở lên chắc chắn thuộc quy chế, khỏi gọi LLM phân loại
_ARTICLE_MENTION = re.compile(r"điều\s+\d{1,2}\b", re.IGNORECASE)
_SMALLTALK = re.compile(
    r"^\s*(hi|hello|hey|alo|chào|xin chào|chào bạn|cảm ơn|cám ơn|thanks|thank you|ok|oke|okay|bye|tạm biệt|bạn là ai|bạn tên gì|"
    r"bạn làm được gì|bạn giúp được gì)\b[\s\w,!.?😊]*$",
    re.IGNORECASE,
)
# Dấu hiệu rõ ràng của việc học vụ có ngưỡng/công thức: không cần phân loại, đã có xử lý riêng.
_REGULATION_HINT = re.compile(
    r"đtbctl|đtbchk|cảnh báo học tập|buộc thôi học|học cải thiện|xếp loại(?: tốt nghiệp)?",
    re.IGNORECASE,
)

ROUTE_CRITERIA = {
    REGULATION: "Hỏi về quy chế đào tạo hoặc công tác học vụ đại học chính quy, như tín chỉ, điểm, đăng ký học phần, "
                "xếp loại, cảnh báo học tập, học bổng, tốt nghiệp, bảo lưu hoặc điểm rèn luyện.",
    EXTERNAL: "Về Trường ĐH Cần Thơ hoặc việc học ngoài quy chế, như mức học phí cụ thể, lịch thi, ký túc xá, "
              "thư viện, tuyển sinh, thủ tục hành chính hoặc thông báo.",
    OFFTOPIC: "Không liên quan đến Trường hay việc học, như thời tiết, nấu ăn, thơ, lập trình chung hoặc thể thao.",
    SMALLTALK: "Chào hỏi, cảm ơn, hỏi bot là ai hoặc bot làm được gì.",
}
CLASSIFY_INSTRUCTIONS = (
    "Phân loại tin nhắn của sinh viên CTU. Câu hỏi về số tiền, ngày giờ hoặc địa điểm cụ thể của Trường "
    "thuộc external. Câu hỏi về nguyên tắc, điều kiện hoặc cách tính theo quy chế thuộc regulation."
)
CLASSIFY_PROMPT = (
    f"{CLASSIFY_INSTRUCTIONS}\n"
    + "\n".join(f"- {name}: {description}" for name, description in ROUTE_CRITERIA.items())
    + "\nChỉ trả về chính xác một id, không giải thích."
)


class ChatModel(Protocol):
    def stream(self, messages: list[BaseMessage]) -> Iterator[AIMessageChunk]: ...


def parse_route(text: str, routes: tuple[str, ...] = ROUTES) -> str | None:
    lowered = text.strip().lower()
    for route in routes:
        if re.match(rf"^\W*{route}\b", lowered):
            return route
    return None


def quick_route(question: str, top_score: float | None, routes: tuple[str, ...] = ROUTES) -> str | None:
    """Quyết định không cần LLM (rẻ): None nghĩa là còn mơ hồ."""
    if SMALLTALK in routes and _SMALLTALK.match(question) and len(question) <= 60:
        return SMALLTALK
    dynamic_routes = set(routes) - set(ROUTES)
    # Có thêm tài liệu khác (QĐ liên thông, nội quy KTX...) thì từ khoá như "ĐTBCHK", "Điều 18" không còn chỉ thuộc
    # quy chế mặc định: để LLM phân loại, kẻo câu hỏi của sinh viên liên thông bị đưa nhầm sang quy chế chính quy.
    if REGULATION in routes and not dynamic_routes and (_ARTICLE_MENTION.search(question) or _REGULATION_HINT.search(question)):
        return REGULATION
    if REGULATION in routes and not dynamic_routes and top_score is not None and top_score >= HIGH_SCORE:
        return REGULATION
    return None


def classify(
    llm: ChatModel | DecisionClient,
    history: list[BaseMessage],
    top_score: float | None,
    route_nodes: list[dict] | None = None,
    router_prompt: str | None = None,
) -> str:
    """Chọn một tuyến đang bật; lỗi/đầu ra lạ quay về regulation nếu có, nếu không thì tuyến đầu."""
    humans = [m for m in history if isinstance(m, HumanMessage)]
    routes = tuple(node["id"] for node in route_nodes) if route_nodes else ROUTES
    fallback = REGULATION if REGULATION in routes else routes[0]
    if not humans or len(routes) == 1:
        return fallback
    question = message_text(humans[-1])
    quick = quick_route(question, top_score, routes)
    if quick is not None:
        return quick
    context = ""
    if len(humans) > 1:  # câu nối tiếp ("còn năm ngoái thì sao?") cần câu trước để hiểu
        context = f"Tin nhắn trước đó của sinh viên: {message_text(humans[-2])[:300]}\n\n"
    prompt = CLASSIFY_PROMPT
    if route_nodes:
        options = "\n".join(f"- {node['id']}: {node['label']}. {node['prompt']}" for node in route_nodes)
        prompt = (
            f"{router_prompt or 'Phân loại câu hỏi vào đúng tuyến dữ liệu.'}\n"
            f"Chọn DUY NHẤT một id trong các tuyến đang bật:\n{options}\n"
            "Chỉ trả về chính xác một id, không giải thích."
        )
    user_input = f"{context}Tin nhắn cần phân loại: {question[:500]}"
    try:
        if isinstance(llm, DecisionClient):
            criteria = {node["id"]: f"{node['label']}. {node['prompt']}" for node in route_nodes} if route_nodes else ROUTE_CRITERIA
            instructions = router_prompt or (CLASSIFY_INSTRUCTIONS if not route_nodes else
                                             "Tuyến dữ liệu nào phù hợp nhất với câu hỏi này của sinh viên CTU?")
            return llm.choose(user_input, instructions, criteria)
        reply = "".join(
            message_text(c)
            for c in llm.stream(
                [SystemMessage(content=prompt), HumanMessage(content=user_input)]
            )
        )
    except Exception:  # noqa: BLE001
        logger.warning("Không phân loại được phạm vi câu hỏi, dùng RAG như mặc định", exc_info=True)
        return fallback
    route = parse_route(reply, routes)
    if route is None:
        logger.warning("Phân loại phạm vi trả về giá trị lạ %r, dùng RAG", reply[:60])
        return fallback
    return route
