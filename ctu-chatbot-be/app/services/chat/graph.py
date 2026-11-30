import logging
import time
from collections.abc import Iterator
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Protocol

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import StreamWriter

from app.core.config import settings
from app.services.chat import scope
from app.services.chat import route_catalog
from app.services.chat.attachments import ATTACHMENT_INTRO, build_llm_history, has_attachments  # noqa: F401 - ATTACHMENT_INTRO dùng lại ở nơi khác
from app.services.chat.gpa_assist import build_gpa_report
from app.services.chat.gpa_projection import GPA_PENDING_KEY, GpaReply, credit_followup, projection_answer, resume_gpa_projection
from app.services.chat.prompts import SYSTEM_PROMPT, build_route_prompt, build_system_prompt  # noqa: F401 - SYSTEM_PROMPT dùng lại ở nơi khác
from app.services.chat.tooling import stream_with_tools
from app.services.chat.text import is_english, message_text
from app.services.grades import GpaFacts
from app.services.llm.diagnostics import LLMTurn, llm_step
from app.services.llm.gemini import DecisionClient, LLMError
from app.services.rag.citations import cited_sources
from app.services.tools.calculator import CALCULATOR_TOOLS
from app.services.tools.web_search import WebSearchSession

logger = logging.getLogger("app.chat")

class ChatModel(Protocol):
    """Thứ duy nhất đồ thị cần từ LLM; GeminiClient và bản giả trong test đều đáp ứng."""

    def stream(self, messages: list[BaseMessage]) -> Iterator[AIMessageChunk]: ...


class DocumentRetriever(Protocol):
    """Tra cứu các Điều liên quan tới câu hỏi (xem app.services.rag.store.Retriever)."""

    def retrieve(self, question: str) -> list: ...


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def window(messages: list[BaseMessage], size: int) -> list[BaseMessage]:
    """`size` tin gần nhất gửi cho LLM (lịch sử đầy đủ vẫn nằm trong checkpoint).

    Gemini yêu cầu lượt đầu là của người dùng, nên bỏ các tin của bot nằm đầu đoạn bị cắt.
    """
    recent = messages[-size:] if size > 0 else list(messages)
    while recent and not isinstance(recent[0], HumanMessage):
        recent = recent[1:]
    return recent


def retrieval_query(history: list[BaseMessage]) -> str:
    """Câu hỏi dùng để tra cứu: tin mới nhất kèm tin người dùng ngay trước đó (để câu hỏi nối tiếp vẫn đủ ý)."""
    questions = [message_text(m) for m in history if isinstance(m, HumanMessage)]
    return "\n".join(questions[-2:])


def router_score(retriever: DocumentRetriever, history: list[BaseMessage], hits: list) -> float | None:
    """Điểm giống nhất giữa CÂU HỎI MỚI NHẤT và văn bản quy chế, dùng để chọn tuyến.

    `hits` được tra cứu bằng câu mới ghép với câu trước đó (để câu nối tiếp vẫn đủ ý) nên điểm của nó bị kéo lên bởi câu
    trước: hỏi quy chế xong hỏi sang chuyện ký túc xá sẽ bị coi là vẫn thuộc quy chế. Có từ hai câu hỏi trở lên thì tra
    cứu lại riêng câu mới nhất để lấy điểm (một lần embedding thêm); lỗi thì dùng điểm của lần tra cứu chung."""
    humans = [m for m in history if isinstance(m, HumanMessage)]
    if len(humans) > 1:
        try:
            hits = retriever.retrieve(message_text(humans[-1]))
        except Exception:  # noqa: BLE001
            logger.warning("Không tra cứu riêng câu hỏi mới nhất để chọn tuyến", exc_info=True)
    semantic = [h.score for h in hits if not h.explicit]
    return max(semantic) if semantic else None


def retrieve_knowledge(retriever, history: list[BaseMessage]) -> list:
    """Kiến thức bổ sung (hỏi-đáp admin nhập) khớp với CÂU HỎI MỚI NHẤT. Lỗi thì bỏ qua, không làm hỏng lượt chat."""
    search = getattr(retriever, "retrieve_knowledge", None)
    humans = [m for m in history if isinstance(m, HumanMessage)]
    if search is None or not humans:
        return []
    try:
        return list(search(message_text(humans[-1])))
    except Exception:  # noqa: BLE001
        logger.warning("Không tra cứu được kiến thức bổ sung", exc_info=True)
        return []


def build_chat_graph(
    llm: ChatModel, checkpointer: BaseCheckpointSaver, retriever: DocumentRetriever | None = None,
    *, decision_llm: ChatModel | DecisionClient | None = None,
):
    def generate(state: MessagesState, writer: StreamWriter, config: RunnableConfig) -> dict:
        started = time.monotonic()
        configurable = config.get("configurable") or {}
        turn_started = configurable.get("turn_started_at", started)
        first_token_seconds: float | None = None
        log_diagnostics = settings.env == "dev"
        steps: dict[str, float] = {}  # thời gian từng node của lượt này, ghi log ở cuối để biết chậm ở đâu
        last = started

        def lap(name: str) -> None:
            nonlocal last
            if not log_diagnostics:
                return
            now = time.monotonic()
            steps[name] = round(now - last, 2)
            last = now

        history = window(state["messages"], settings.chat_history_window)
        turn = None
        if log_diagnostics:
            message_id = next((message.id for message in reversed(history) if isinstance(message, HumanMessage)), None)
            if message_id is not None:
                turn = LLMTurn(message_id)
        catalog = route_catalog.load_config() if retriever is not None else route_catalog.DEFAULT_CONFIG
        route_nodes = route_catalog.enabled_nodes(catalog)
        # Người dùng có thể chọn chỉ hỏi một số tài liệu / web; chào hỏi và ngoài phạm vi luôn mở.
        allowed = configurable.get("allowed_routes")
        if allowed:
            chosen = [n for n in route_nodes if n["kind"] not in {"document", "web"} or n["id"] in allowed]
            if any(n["kind"] in {"document", "web"} for n in chosen):  # lựa chọn lỗi thời (tuyến đã xoá) thì bỏ qua
                route_nodes = chosen
        if not settings.web_search_enabled:
            route_nodes = [node for node in route_nodes if node["kind"] != "web"]
        if not route_nodes:
            fallback_node = next((node for node in catalog["nodes"] if node["id"] == scope.REGULATION), None)
            route_nodes = [fallback_node] if fallback_node else []

        hits: list = []
        kb_hits: list = []
        route = scope.REGULATION
        route_node: dict | None = None
        tool_log: list[dict] = []
        web: WebSearchSession | None = None

        def emit(text: str) -> None:
            nonlocal first_token_seconds
            if first_token_seconds is None:
                first_token_seconds = round(time.monotonic() - turn_started, 1)
                lap("token_dau")
            writer({"token": text})

        def finish(answer: str, *, gpa_pending: GpaFacts | None = None) -> dict:
            if log_diagnostics:
                lap("sinh_cau_tra_loi")
                logger.info(
                    "Thời gian lượt chat (giây): %s | tổng=%.2f | tuyến=%s | turn=%s",
                    " ".join(f"{name}={value}" for name, value in steps.items()),
                    time.monotonic() - started,
                    route,
                    turn.id if turn is not None else "-",
                )
            reply = AIMessage(
                content=answer,
                additional_kwargs={
                    "created_at": now_iso(),
                    "first_token_seconds": first_token_seconds,
                    "duration_seconds": round(time.monotonic() - started, 1),
                    # `retrieved`: các Điều đã đưa cho LLM làm ngữ cảnh (để kiểm thử/gỡ lỗi).
                    # `sources`: các Điều câu trả lời thực sự nhắc tới, hiện cho người dùng làm tham chiếu.
                    "retrieved": [{"article": h.article, "title": h.title} for h in hits],
                    # Các mục kiến thức bổ sung đã đưa cho LLM (để kiểm thử/gỡ lỗi).
                    "knowledge": [{"id": k.id, "question": k.question, "score": k.score} for k in kb_hits],
                    "sources": (
                        web.sources_for(answer)
                        if web is not None
                        else [
                            {
                                **source,
                                "document_url": (
                                    f"/api/v1/documents/catalog/{route_node['document_slug']}/"
                                    f"{route_node['version']}/source"
                                ),
                            }
                            for source in cited_sources(answer, hits)
                        ]
                        if route_node and route_node.get("document_slug") and route_node.get("version")
                        else cited_sources(answer, hits)
                    ),
                    # Tuyến đã chọn (regulation | external | offtopic | smalltalk), để kiểm thử/gỡ lỗi.
                    "route": route,
                    # Các lần gọi công cụ máy tính/so sánh trong lượt này (để kiểm thử/gỡ lỗi).
                    "tools": tool_log,
                    **({GPA_PENDING_KEY: asdict(gpa_pending)} if gpa_pending is not None else {}),
                },
            )
            return {"messages": [reply]}

        attached = has_attachments(history)
        regulation = next(
            (node for node in route_nodes if node["id"] == scope.REGULATION and node.get("collection") == "qd3266"),
            None,
        )
        projection = None
        if regulation is not None and not attached:
            projection = resume_gpa_projection(history) or projection_answer(history)
        if projection:
            route_node = regulation
            lap("du_phong_dtbctl")
            answer = projection.text if isinstance(projection, GpaReply) else projection
            emit(answer)
            lookup = getattr(retriever, "retrieve_articles", None)
            if lookup is not None:
                try:
                    hits = lookup((22, 24, 34))
                except Exception:  # noqa: BLE001 - vẫn trả phép tính nếu kho tham chiếu đang lỗi
                    logger.warning("Không lấy được tham chiếu cho phép tính ĐTBCTL", exc_info=True)
            return finish(answer, gpa_pending=projection.pending if isinstance(projection, GpaReply) else None)

        if retriever is not None:
            try:
                hits = retriever.retrieve(retrieval_query(history))
            except Exception:  # noqa: BLE001 - lỗi tra cứu (hết hạn mức embedding...) không làm hỏng cả lượt chat
                logger.exception("Không tra cứu được văn bản quy định, trả lời không kèm ngữ cảnh")

        lap("embed+rag")
        kb_hits = retrieve_knowledge(retriever, history) if retriever is not None else []
        lap("kien_thuc_bo_sung")

        # Guardrail phạm vi: thuộc quy chế (RAG) / ngoài quy chế (tìm web) / không liên quan / xã giao.
        # Không có kho văn bản (retriever) thì không có căn cứ để phân loại: giữ hành vi cũ.
        if retriever is not None and route_nodes:
            if attached:
                regulation = next((node for node in route_nodes if node["id"] == scope.REGULATION), None)
                document = next((node for node in route_nodes if node["kind"] == "document"), None)
                route_node = regulation or document or route_nodes[0]
                route = route_node["id"]
            elif regulation is not None and credit_followup(history) is not None:
                route_node = regulation
                route = scope.REGULATION
            elif kb_hits and kb_hits[0].score >= settings.kb_strong_score:
                regulation = next((node for node in route_nodes if node["id"] == scope.REGULATION), None)
                route_node = regulation or route_nodes[0]
                route = route_node["id"]
            else:
                score = router_score(retriever, history, hits)
                with llm_step(turn, "phan_loai_tuyen"):
                    route = scope.classify(
                        decision_llm if decision_llm is not None else llm,
                        history,
                        score,
                        route_nodes=route_nodes,
                        router_prompt=catalog.get("router_prompt"),
                    )
                route_node = next((node for node in route_nodes if node["id"] == route), None)
            if route_node is None:
                route_node = next((node for node in catalog["nodes"] if node["id"] == route), None)
            if route_node and route_node["kind"] == "document" and route_node.get("document_slug"):
                collection = route_node["collection"]
                if collection != getattr(getattr(retriever, "store", None), "collection_name", None):
                    collection_retrieve = getattr(retriever, "retrieve", None)
                    try:
                        hits = collection_retrieve(retrieval_query(history), collection=collection)
                    except TypeError:
                        hits = collection_retrieve(retrieval_query(history))
                    except Exception:  # noqa: BLE001
                        logger.exception("Không tra cứu được tuyến tài liệu %s", route)
                        hits = []
        lap("phan_loai_tuyen")
        english = is_english(next((message_text(m) for m in reversed(history) if isinstance(m, HumanMessage)), ""))
        if log_diagnostics:
            logger.info("Tuyến câu hỏi: %s | turn=%s", route, turn.id if turn is not None else "-")

        can_use_tools = getattr(llm, "supports_tools", False)
        tools: list = list(CALCULATOR_TOOLS)
        if route_node and route_node["kind"] == "document" and route != scope.REGULATION:
            system = build_system_prompt(hits, "", kb_hits, attached, route_node, english=english)
            tools = []
        elif route == scope.REGULATION:
            # Phép tính ĐTBCTL/hạng tốt nghiệp làm bằng mã (LLM nhỏ hay chia sai); LLM chỉ diễn giải kết quả.
            with llm_step(turn, "trich_so_lieu"):
                calculation = build_gpa_report(llm, history)
            lap("trich_so_lieu")
            if isinstance(calculation, GpaReply):
                emit(calculation.text)
                return finish(calculation.text, gpa_pending=calculation.pending)
            system = build_system_prompt(hits, calculation, kb_hits, attached, route_node, english=english)
        else:
            hits, calculation, kb_hits = [], "", []  # ngữ cảnh quy chế không liên quan, đưa vào chỉ làm model lạc đề
            system = build_route_prompt(route, route_node, route_nodes)
            tools = []
            if route_node and route_node["kind"] == "web":
                web = WebSearchSession()
                tools = [web.as_tool()]
        lap("dung_prompt")
        llm_history = build_llm_history(history)  # tin có tệp đính kèm kèm nội dung tệp (chỉ dùng cho LLM, không lưu vào checkpoint)
        messages = [SystemMessage(content=system), *llm_history]
        can_use_tools = can_use_tools and bool(tools)

        def run(msgs: list[BaseMessage], use_tools: bool) -> str:
            # Client nào gọi được công cụ (máy tính, so sánh số) thì dùng vòng lặp công cụ; còn lại stream thẳng.
            collected: list[str] = []
            with llm_step(turn, "tra_loi"):
                answer_stream = stream_with_tools(llm, msgs, tools=tools, tool_log=tool_log) if use_tools else llm.stream(msgs)
                try:
                    for chunk in answer_stream:
                        text = message_text(chunk)
                        if text and (collected or text.strip()):
                            collected.append(text)
                            emit(text)
                finally:
                    close = getattr(answer_stream, "close", None)
                    if close is not None:
                        close()
            return "".join(collected)

        answer = run(messages, can_use_tools)
        if not answer.strip() and can_use_tools and not tool_log:
            logger.warning("Câu trả lời rỗng trước khi chạy công cụ; thử lại một lần")
            answer = run(messages, True)
            if not answer.strip() and not tool_log:
                answer = run(messages, False)
        if not answer.strip():
            raise LLMError("Gemini returned an empty reply (có thể bị chặn nội dung)")

        return finish(answer)

    builder = StateGraph(MessagesState)
    builder.add_node("generate", generate)
    builder.add_edge(START, "generate")
    builder.add_edge("generate", END)
    return builder.compile(checkpointer=checkpointer)
