import logging
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Protocol

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import StreamWriter

from app.core.config import settings
from app.services.chat import gatekeeper
from app.services.chat import route_catalog
from app.services.chat.attachments import ATTACHMENT_INTRO, build_llm_history, has_attachments  # noqa: F401 - ATTACHMENT_INTRO dùng lại ở nơi khác
from app.services.chat.projection_context import clarify_projection_replies
from app.services.chat.prompts import SYSTEM_PROMPT, build_agent_prompt  # noqa: F401 - SYSTEM_PROMPT dùng lại ở nơi khác
from app.services.chat.tooling import stream_with_tools
from app.services.chat.trace import Trace
from app.services.chat.text import is_english, message_text
from app.services.llm.diagnostics import LLMTurn, llm_step
from app.services.llm.gemini import DecisionClient, LLMError
from app.services.tools.agent_tools import MATH_TOOLS, DocumentSearch, web_tool
from app.services.tools.web_search import WebSearchSession

logger = logging.getLogger("app.chat")
_background = ThreadPoolExecutor(max_workers=16, thread_name_prefix="chat-kb")  # tra kiến thức bổ sung song song với bước phân loại

GATE_SUMMARY = {
    gatekeeper.IN_SCOPE: "Câu hỏi trong phạm vi, chuyển cho trợ lý",
    gatekeeper.PROJECTION_CLARIFY: "Cần xác nhận dữ kiện dự phóng",
    gatekeeper.SMALLTALK: "Chào hỏi xã giao",
    gatekeeper.THANKS: "Lời cảm ơn",
    gatekeeper.BYE: "Chào tạm biệt",
    gatekeeper.OFFTOPIC: "Ngoài phạm vi hỗ trợ",
    gatekeeper.INJECTION: "Yêu cầu thao túng chatbot, từ chối",
    gatekeeper.PROFANITY: "Ngôn từ không phù hợp",
}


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
    """Một lượt chat = phân loại đầu vào (gatekeeper) -> tra kiến thức bổ sung -> Agent CTU tự chọn công cụ và trả lời.

    Mọi bước được ghi vào `trace` (stream về giao diện dưới dạng sự kiện `step` và lưu kèm tin nhắn để xem lại).
    """

    def generate(state: MessagesState, writer: StreamWriter, config: RunnableConfig) -> dict:
        started = time.monotonic()
        configurable = config.get("configurable") or {}
        turn_started = configurable.get("turn_started_at", started)
        first_token_seconds: float | None = None
        log_diagnostics = settings.env == "dev"
        history = window(state["messages"], settings.chat_history_window)
        turn = None
        if log_diagnostics:
            message_id = next((message.id for message in reversed(history) if isinstance(message, HumanMessage)), None)
            if message_id is not None:
                turn = LLMTurn(message_id)

        catalog = route_catalog.load_config() if retriever is not None else route_catalog.DEFAULT_CONFIG
        nodes = route_catalog.enabled_nodes(catalog)
        # Người dùng có thể chọn chỉ hỏi một số tài liệu / web.
        allowed = configurable.get("allowed_routes")
        if allowed:
            chosen = [n for n in nodes if n["kind"] not in {"document", "web"} or n["id"] in allowed]
            if any(n["kind"] in {"document", "web"} for n in chosen):  # lựa chọn lỗi thời (tuyến đã xoá) thì bỏ qua
                nodes = chosen
        documents = [n for n in nodes if n["kind"] == "document"] if retriever is not None else []
        web_enabled = retriever is not None and settings.web_search_enabled and any(n["kind"] == "web" for n in nodes)

        trace = Trace(lambda step: writer({"step": step}), {n["id"]: n["label"] for n in documents})
        tool_log: list[dict] = []
        search: DocumentSearch | None = None
        web: WebSearchSession | None = None
        kb_hits: list = []

        def emit(text: str) -> None:
            nonlocal first_token_seconds
            if first_token_seconds is None:
                first_token_seconds = round(time.monotonic() - turn_started, 1)
            writer({"token": text})

        def finish(answer: str, route: str) -> dict:
            duration = round(time.monotonic() - started, 1)
            if log_diagnostics:
                logger.info(
                    "Lượt chat xong: tổng=%.2fs token_đầu=%ss tuyến=%s bước=%s turn=%s",
                    time.monotonic() - started, first_token_seconds, route,
                    " > ".join(f"{s['kind']}:{s['label']}({s['ms']}ms)" for s in trace.steps),
                    turn.id if turn is not None else "-",
                )
            sources = (search.sources_for(answer) if search is not None else []) + (
                web.sources_for(answer) if web is not None else []
            )
            reply = AIMessage(
                content=answer,
                additional_kwargs={
                    "created_at": now_iso(),
                    "first_token_seconds": first_token_seconds,
                    "duration_seconds": duration,
                    # `retrieved`: các Điều đã đưa cho LLM (để kiểm thử/gỡ lỗi); `sources`: các Điều/trang web câu trả lời nhắc tới.
                    "retrieved": [{"article": h.article, "title": h.title} for h in (search.all_hits() if search else [])],
                    "knowledge": [{"id": k.id, "question": k.question, "score": k.score} for k in kb_hits],
                    "sources": sources,
                    # in_scope đi qua Agent thì ghi "agent"; còn lại là nhóm của bộ lọc đầu vào.
                    "route": route,
                    "tools": tool_log,
                    "trace": trace.steps,
                },
            )
            return {"messages": [reply]}

        attached = has_attachments(history)
        model_history = clarify_projection_replies(history)
        latest = next((message_text(m) for m in reversed(history) if isinstance(m, HumanMessage)), "")
        kb_future = _background.submit(retrieve_knowledge, retriever, history) if retriever is not None else None

        try:
            # Bước 1: bộ lọc đầu vào. Có tệp đính kèm thì luôn để Agent đọc tệp.
            category = gatekeeper.IN_SCOPE
            if retriever is not None and not attached:
                step = trace.start("analyze", "Phân tích câu hỏi")
                with llm_step(turn, "phan_loai"):
                    category = gatekeeper.classify(
                        decision_llm if decision_llm is not None else llm, model_history,
                        fallback=llm if decision_llm is not None else None,
                    )
                trace.finish(step, summary=GATE_SUMMARY[category])
            if category == gatekeeper.PROFANITY:
                raise gatekeeper.BlockedMessage("PROFANITY")
            if category not in (gatekeeper.IN_SCOPE, gatekeeper.PROJECTION_CLARIFY):
                if category == gatekeeper.INJECTION:
                    # Thu thập mẫu prompt injection để bổ sung dấu hiệu nhận biết (gatekeeper.INJECTION_SIGNALS).
                    logger.warning("PROMPT_INJECTION text=%r", latest[:500])
                answer = gatekeeper.fixed_reply(category)
                emit(answer)
                return finish(answer, category)

            # Bước 2: kiến thức bổ sung (tìm nhanh trong các cặp hỏi-đáp admin nhập).
            if kb_future is not None:
                step = trace.start("knowledge", "Tra kiến thức bổ sung")
                kb_hits = kb_future.result()
                trace.finish(
                    step,
                    summary=f"Khớp {len(kb_hits)} mục" if kb_hits else "Không có mục nào khớp",
                    result="\n".join(f"- {k.question} ({k.score:.2f})" for k in kb_hits) or None,
                )

            # Bước 3: Agent CTU tự quyết dùng lịch sử / kiến thức bổ sung / tra tài liệu / tính toán / tìm web.
            projection_clarify = category == gatekeeper.PROJECTION_CLARIFY
            tools: list = []
            if not projection_clarify:
                tools.extend(MATH_TOOLS)
                if documents:
                    search = DocumentSearch(retriever, documents)
                    tools.append(search.as_tool())
                if web_enabled:
                    web = WebSearchSession()
                    tools.append(web_tool(web))
            system = build_agent_prompt(
                documents, kb_hits, attached, web=web is not None,
                english=is_english(latest), projection_clarify=projection_clarify,
            )
            messages = [SystemMessage(content=system), *build_llm_history(model_history)]
            can_use_tools = bool(tools) and getattr(llm, "supports_tools", False)

            def run(msgs: list[BaseMessage], use_tools: bool) -> str:
                collected: list[str] = []
                answer_step: dict | None = None
                with llm_step(turn, "tra_loi"):
                    answer_stream = (
                        stream_with_tools(llm, msgs, tools=tools, tool_log=tool_log, trace=trace) if use_tools else llm.stream(msgs)
                    )
                    try:
                        for chunk in answer_stream:
                            thought = (getattr(chunk, "additional_kwargs", None) or {}).get("thought")
                            if thought:
                                trace.thought(thought)
                                continue
                            text = message_text(chunk)
                            if text and (collected or text.strip()):
                                if answer_step is None:
                                    answer_step = trace.start("answer", "Viết câu trả lời", since_idle=True)
                                collected.append(text)
                                emit(text)
                    finally:
                        close = getattr(answer_stream, "close", None)
                        if close is not None:
                            close()
                trace.end_thought()
                if answer_step is not None:
                    trace.finish(answer_step)
                return "".join(collected)

            answer = run(messages, can_use_tools)
            if not answer.strip() and can_use_tools and not tool_log:
                logger.warning("Câu trả lời rỗng trước khi chạy công cụ; thử lại một lần")
                answer = run(messages, True)
                if not answer.strip() and not tool_log:
                    answer = run(messages, False)
            if not answer.strip():
                raise LLMError("Gemini returned an empty reply (có thể bị chặn nội dung)")
            return finish(answer, "agent")
        except BaseException:
            trace.close_running()
            raise

    builder = StateGraph(MessagesState)
    builder.add_node("generate", generate)
    builder.add_edge(START, "generate")
    builder.add_edge("generate", END)
    return builder.compile(checkpointer=checkpointer)
