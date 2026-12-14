import random
import re
import time
import uuid
from collections.abc import Generator
from dataclasses import dataclass, field

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, RemoveMessage

from app.services.chat import suggested
from app.services.chat.graph import now_iso
from app.services.chat.text import message_text


CACHED_FIRST_TOKEN_SECONDS = 0.3  # chào hỏi, cảm ơn...: chữ đầu hiện sau 0,3 s, giao diện hiện đúng số này
SUGGESTED_FIRST_TOKEN_SECONDS = (2.0, 3.0)  # câu hỏi gợi ý: chờ ngẫu nhiên 2-3 s rồi mới hiện chữ
CACHED_TYPING_SECONDS = (0.3, 0.7)  # thời gian gõ phần còn lại của câu trả lời có sẵn
_sleep = time.sleep  # test thay bằng hàm không làm gì


def _mentioned_sources(stored: list, text: str) -> list[dict]:
    """Chỉ giữ tham chiếu mà câu trả lời thực sự nhắc tới ("Điều N").

    Tin nhắn lưu từ phiên bản cũ ghi mọi Điều đã tra cứu làm tham chiếu; lọc lại ở đây để mở lại cuộc
    trò chuyện cũ không hiện những chip không liên quan.
    """
    kept = []
    for item in stored:
        if (
            isinstance(item, dict)
            and isinstance(item.get("document_url"), str)
            and re.fullmatch(r"/api/v1/documents/catalog/[a-z][a-z0-9-]{1,39}/[0-9]{14}-[0-9a-f]{6}/source", item["document_url"])
            and isinstance(item.get("article"), int)
            and re.search(rf'điều\s+{item["article"]}\b', text, flags=re.IGNORECASE)
        ):
            kept.append(item)
            continue
        if isinstance(item, dict) and isinstance(item.get('url'), str) and item.get('title'):
            kept.append({"title": item["title"], "url": item["url"], "n": item.get("n")})  # nguồn web: đã lọc theo [n] lúc tạo câu trả lời
            continue
        if not isinstance(item, dict) or not isinstance(item.get('article'), int):
            continue
        if re.search(rf'điều\s+{item["article"]}\b', text, flags=re.IGNORECASE):
            kept.append(item)
    return kept


@dataclass
class ChatMessage:
    id: str
    role: str  # 'user' | 'assistant'
    content: str
    created_at: str | None
    duration_seconds: float | None = None  # chỉ có ở tin của bot: thời gian chờ chatbot trả lời
    first_token_seconds: float | None = None
    sources: list[dict] = field(default_factory=list)  # chỉ có ở tin của bot: [{article, title}] hoặc [{title, url}]
    cached: bool = False  # chỉ có ở tin của bot: câu trả lời có sẵn của câu hỏi gợi ý (không gọi LLM)
    author_name: str | None = None  # chỉ có ở tin của người dùng khi người gửi KHÔNG phải chủ cuộc trò chuyện
    attachments: list[dict] = field(default_factory=list)  # chỉ có ở tin của người dùng: [{id, filename, content_type, size_bytes, url}]
    trace: list[dict] = field(default_factory=list)  # chỉ có ở tin của bot: nhật ký suy luận (xem app.services.chat.trace)


def to_chat_message(message: BaseMessage) -> ChatMessage | None:
    if isinstance(message, HumanMessage):
        role = "user"
    elif isinstance(message, AIMessage):
        role = "assistant"
    else:
        return None  # system/tool không hiển thị cho người dùng
    text = message_text(message)
    if role == "assistant" and not text.strip():
        return None
    extra = message.additional_kwargs
    return ChatMessage(
        id=str(message.id),
        role=role,
        content=text,
        created_at=extra.get("created_at"),
        duration_seconds=extra.get("duration_seconds"),
        first_token_seconds=extra.get("first_token_seconds"),
        sources=_mentioned_sources(list(extra.get("sources") or []), text) if role == "assistant" else [],
        cached=bool(extra.get("cached")) if role == "assistant" else False,
        author_name=extra.get("author_name") if role == "user" else None,
        attachments=list(extra.get("attachments") or []) if role == "user" else [],
        trace=[step for step in extra.get("trace") or [] if isinstance(step, dict)] if role == "assistant" else [],
    )


def _config(
    conversation_id: uuid.UUID, routes: list[str] | None = None, *, turn_started_at: float | None = None
) -> dict:
    """`routes` = các tuyến người dùng chọn để hỏi (None = tất cả); đồ thị đọc từ `configurable.allowed_routes`."""
    configurable: dict = {"thread_id": str(conversation_id)}
    if routes:
        configurable["allowed_routes"] = list(routes)
    if turn_started_at is not None:
        configurable["turn_started_at"] = turn_started_at
    return {"configurable": configurable}


def _new_human_message(text: str, author_name: str | None = None, attachments: list[dict] | None = None) -> HumanMessage:
    extra: dict = {"created_at": now_iso()}
    if attachments:
        extra["attachments"] = attachments  # chỉ lưu tham chiếu (id, tên, URL); nội dung tệp được nạp lúc gọi LLM, không nằm trong checkpoint
    if author_name:
        extra["author_name"] = author_name  # chỉ ghi khi người gửi không phải chủ cuộc trò chuyện
    return HumanMessage(content=text, id=str(uuid.uuid4()), additional_kwargs=extra)


def get_history(graph, conversation_id: uuid.UUID) -> list[ChatMessage]:
    state = graph.get_state(_config(conversation_id))
    messages = (state.values or {}).get("messages", [])
    return [m for m in (to_chat_message(msg) for msg in messages) if m is not None]


def awaiting_continuation(graph, conversation_id: uuid.UUID) -> bool:
    """Tin 'ok' ngay sau câu hỏi của bot cần được hiểu trong cuộc trò chuyện."""
    state = graph.get_state(_config(conversation_id))
    messages = (state.values or {}).get("messages", [])
    return bool(messages and isinstance(messages[-1], AIMessage) and re.search(r"\?\W*$", message_text(messages[-1])))


def find_exchange(graph, conversation_id: str | None, message_id: str | None) -> tuple[str | None, str | None]:
    """(câu hỏi, câu trả lời) của tin bot `message_id`; (None, None) nếu không tìm thấy (đã xoá, id sai...)."""
    if not conversation_id or not message_id:
        return None, None
    try:
        history = get_history(graph, uuid.UUID(conversation_id))
    except Exception:  # id không hợp lệ / checkpoint lỗi: phản hồi vẫn phải lưu được
        return None, None
    for i, msg in enumerate(history):
        if msg.id == message_id and msg.role == "assistant":
            question = next((m.content for m in reversed(history[:i]) if m.role == "user"), None)
            return question, msg.content
    return None, None


def run_turn(
    graph,
    conversation_id: uuid.UUID,
    text: str,
    author_name: str | None = None,
    attachments: list[dict] | None = None,
    routes: list[str] | None = None,
    *,
    turn_started_at: float | None = None,
) -> tuple[ChatMessage, ChatMessage]:
    """Thêm tin của người dùng, chạy đồ thị, trả về (tin người dùng, câu trả lời của bot).

    Lịch sử lấy từ checkpoint của `thread_id`, nên bot nhớ các lượt trước kể cả sau khi khởi động lại server.
    Nếu LLM lỗi, tin của người dùng bị gỡ khỏi lịch sử để gửi lại không bị trùng.
    """
    config = _config(conversation_id, routes, turn_started_at=turn_started_at)
    human = _new_human_message(text, author_name, attachments)
    try:
        result = graph.invoke({"messages": [human]}, config)
    except Exception:
        _remove_message(graph, config, human.id)
        raise

    reply = result["messages"][-1]
    user_msg, bot_msg = to_chat_message(human), to_chat_message(reply)
    if bot_msg is None:
        _remove_message(graph, config, human.id)
        raise RuntimeError("LLM returned an empty reply")
    return user_msg, bot_msg  # type: ignore[return-value]


def cached_turn(
    graph,
    conversation_id: uuid.UUID,
    text: str,
    hit: suggested.SuggestedAnswer,
    duration: float | None = None,
    author_name: str | None = None,
    first_token: float | None = CACHED_FIRST_TOKEN_SECONDS,
    trace: list[dict] | None = None,
) -> tuple[ChatMessage, ChatMessage]:
    """Trả lời câu hỏi gợi ý bằng câu trả lời có sẵn: KHÔNG gọi LLM, embedding hay công cụ.

    Hai tin nhắn vẫn được ghi vào checkpoint của cuộc trò chuyện như một lượt chat bình thường, nên mở lại
    cuộc trò chuyện vẫn thấy đủ, và các câu hỏi sau đó (gọi LLM) vẫn nhớ ngữ cảnh.
    """
    human = _new_human_message(text, author_name)
    reply = AIMessage(
        content=hit.answer,
        id=str(uuid.uuid4()),
        additional_kwargs={
            "created_at": now_iso(),
            "duration_seconds": round(duration, 1) if duration is not None else None,
            "first_token_seconds": round(first_token, 1) if first_token is not None else None,
            "retrieved": [],
            "sources": list(hit.sources),
            "tools": [],
            "trace": list(hit.trace if trace is None else trace),
            "cached": True,
        },
    )
    graph.update_state(_config(conversation_id), {"messages": [human, reply]}, as_node="generate")
    return to_chat_message(human), to_chat_message(reply)  # type: ignore[return-value]


def _paced(trace: list[dict], first_token: float, typing: float) -> list[dict]:
    """Chia thời gian chờ cho các bước đã ghi, theo tỉ lệ thời gian thật; bước cuối (viết câu trả lời) gồm cả lúc gõ chữ."""
    weights = [max(step.get("ms") or 0, 200) for step in trace]
    steps = [{**step, "ms": round(first_token * 1000 * weight / sum(weights))} for step, weight in zip(trace, weights)]
    if steps:
        steps[-1]["ms"] += round(typing * 1000)
    return steps


def stream_cached_turn(
    graph, conversation_id: uuid.UUID, text: str, hit: suggested.SuggestedAnswer, author_name: str | None = None
) -> Generator[dict, None, None]:
    """Như cached_turn nhưng trả các sự kiện giống stream_turn (user_message, step, token, done) để FE không phải khác đi."""
    pieces = suggested.chunks(hit.answer)
    smalltalk = hit.category == "smalltalk"
    first_token = CACHED_FIRST_TOKEN_SECONDS if smalltalk else round(random.uniform(*SUGGESTED_FIRST_TOKEN_SECONDS), 1)
    typing = random.uniform(*CACHED_TYPING_SECONDS)
    trace = _paced(hit.trace, first_token, typing)
    user_msg, bot_msg = cached_turn(graph, conversation_id, text, hit, first_token + typing, author_name, first_token, trace)
    yield {"type": "user_message", "message": user_msg}
    for index, step in enumerate(trace):
        yield {"type": "step", "step": {k: step[k] for k in ("id", "kind", "label", "tool", "args") if k in step} | {"status": "running", "ms": None}}
        if index < len(trace) - 1:
            _sleep(step["ms"] / 1000)
            yield {"type": "step", "step": step}
    wait = trace[-1]["ms"] / 1000 - typing if trace else first_token  # các bước trước đã chờ phần của mình
    for index, piece in enumerate(pieces):
        _sleep(wait if index == 0 else typing / max(1, len(pieces) - 1))
        yield {"type": "token", "text": piece}
    if trace:
        yield {"type": "step", "step": trace[-1]}
    yield {"type": "done", "message": bot_msg}


def stream_turn(
    graph,
    conversation_id: uuid.UUID,
    text: str,
    author_name: str | None = None,
    attachments: list[dict] | None = None,
    routes: list[str] | None = None,
    *,
    turn_started_at: float | None = None,
) -> Generator[dict, None, None]:
    """Như run_turn nhưng trả từng sự kiện: user_message, rồi nhiều step (bước suy luận) / token, cuối cùng done.

    Nếu LLM lỗi hoặc client ngắt kết nối giữa chừng, tin của người dùng bị gỡ khỏi lịch sử
    (không để lại tin "mồ côi" không có câu trả lời).
    """
    config = _config(conversation_id, routes, turn_started_at=turn_started_at)
    human = _new_human_message(text, author_name, attachments)
    yield {"type": "user_message", "message": to_chat_message(human)}

    completed = False
    stream = graph.stream({"messages": [human]}, config, stream_mode="custom")
    try:
        for chunk in stream:
            if not isinstance(chunk, dict):
                continue
            if chunk.get("step"):
                yield {"type": "step", "step": chunk["step"]}
            token = chunk.get("token")
            if token:
                yield {"type": "token", "text": token}

        messages = (graph.get_state(config).values or {}).get("messages", [])
        bot_msg = to_chat_message(messages[-1]) if messages else None
        if bot_msg is None or bot_msg.role != "assistant":
            raise RuntimeError("LLM returned an empty reply")
        completed = True
        yield {"type": "done", "message": bot_msg}
    finally:
        if not completed:
            stream.close()
            _remove_message(graph, config, human.id)


def _remove_message(graph, config: dict, message_id: str) -> None:
    state = graph.get_state(config)
    present = {m.id for m in (state.values or {}).get("messages", [])}
    if message_id in present:
        graph.update_state(config, {"messages": [RemoveMessage(id=message_id)]})


def delete_thread(graph, conversation_id: uuid.UUID) -> None:
    graph.checkpointer.delete_thread(str(conversation_id))
