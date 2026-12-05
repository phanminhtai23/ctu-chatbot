from collections.abc import Iterator

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage


class FakeLLM:
    """LLM giả: ghi lại các lần gọi để test xem lịch sử có được gửi kèm không."""

    def __init__(self):
        self.calls: list[list[BaseMessage]] = []
        self.error: Exception | None = None

    def stream(self, messages: list[BaseMessage]) -> Iterator[AIMessageChunk]:
        self.calls.append(list(messages))
        if self.error is not None:
            raise self.error
        last_user = [m for m in messages if isinstance(m, HumanMessage)][-1]
        text = f"trả lời #{len(self.calls)} cho: {last_user.content}"
        # Chia thành nhiều đoạn nhỏ như Gemini thật.
        words = text.split(" ")
        for i, word in enumerate(words):
            yield AIMessageChunk(content=word + (" " if i < len(words) - 1 else ""))


class FakeApiError(Exception):
    """Giống lỗi của Gemini SDK: có `code` (HTTP status) và nội dung chứa trạng thái."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class ScriptedAgent:
    """Model giả cho đồ thị Agent: trả nhóm cho bộ lọc đầu vào, rồi gọi công cụ theo kịch bản và trả lời.

    `rounds`: danh sách các lượt gọi công cụ, mỗi lượt là list {"name", "args"} (id tự sinh).
    `answer`: chuỗi trả lời cuối; "{results}" được thay bằng kết quả các công cụ (nối bằng " | ").
    """

    supports_tools = True

    def __init__(self, category: str = "in_scope", rounds: list[list[dict]] | None = None, answer: str = "Trả lời.",
                 thoughts: list[str] | None = None):
        self.category = category
        self.rounds = rounds or []
        self.answer = answer
        self.thoughts = thoughts or []
        self.gate_inputs: list[str] = []
        self.systems: list[str] = []
        self.tool_names: list[list[str]] = []
        self.calls: list[list[BaseMessage]] = []

    def stream(self, messages, tools=None):
        from langchain_core.messages import SystemMessage, ToolMessage

        system = messages[0].content if isinstance(messages[0], SystemMessage) else ""
        if system.startswith("Phân loại"):
            self.gate_inputs.append(messages[-1].content)
            yield AIMessageChunk(content=self.category)
            return
        self.systems.append(system)
        self.tool_names.append([t.name for t in tools or []])
        self.calls.append(list(messages))
        last_human = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
        done = sum(1 for m in messages[last_human:] if isinstance(m, AIMessage) and m.tool_calls)
        if done == 0:
            for thought in self.thoughts:
                yield AIMessageChunk(content="", additional_kwargs={"thought": thought})
        if tools and done < len(self.rounds):
            yield AIMessageChunk(
                content="",
                tool_calls=[{"name": c["name"], "args": c["args"], "id": f"r{done}c{i}"} for i, c in enumerate(self.rounds[done])],
            )
            return
        results = " | ".join(m.content for m in messages[last_human:] if isinstance(m, ToolMessage))
        text = self.answer.replace("{results}", results)
        words = text.split(" ")
        for i, word in enumerate(words):
            yield AIMessageChunk(content=word + (" " if i < len(words) - 1 else ""))
