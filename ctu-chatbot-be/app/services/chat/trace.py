"""Nhật ký suy luận của một lượt chat: từng bước model làm gì, gọi công cụ nào với tham số gì, ra kết quả gì.

Mỗi bước là một dict thuần (lưu thẳng vào checkpoint và trả cho FE):
    {id, kind, label, status, ms, tool?, args?, result?, summary?, thought?}
- kind: analyze (phân tích câu hỏi) | knowledge (tra kiến thức bổ sung) | think (suy nghĩ của model)
        | tool (gọi công cụ) | answer (viết câu trả lời)
- status: running | done | error
- label: tên bước hiện trên giao diện. Với công cụ, model tự đặt qua tham số `purpose`; thiếu thì dùng tên mặc định.
- summary: một dòng tóm tắt do CODE ghép từ tham số và kết quả thật (không để model tự kể).

Mỗi lần một bước bắt đầu hoặc thay đổi, `emit` được gọi với bản sao của bước đó để stream về giao diện ngay.
"""

import json
import logging
import re
import time
from collections.abc import Callable

from app.core.config import settings

logger = logging.getLogger("app.chat")

TOOL_LABELS = {
    "search_documents": "Tra cứu tài liệu",
    "web_search": "Tìm trên web",
    "calculate": "Tính toán",
    "compare_numbers": "So sánh",
    "project_gpa": "Dự phóng ĐTBCTL",
    "plan_gpa_grades": "Tính số tín chỉ theo điểm chữ",
    "rank_scholarship": "Xếp mức học bổng",
}
RESULT_CHARS = 1500  # kết quả công cụ lưu lại để xem chi tiết; dài hơn thì cắt
THOUGHT_CHARS = 4000
_ARTICLE = re.compile(r"(?m)^\s*(?:#+\s*)?Điều\s+(\d{1,3})\b")
_BOLD_TITLE = re.compile(r"^\s*\*\*(.{3,80}?)\*\*\s*")


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else ""


def summarize_tool(name: str, args: dict, result: str, labels: dict[str, str] | None = None) -> str:
    """Dòng tóm tắt của một lần gọi công cụ, ghép từ tham số và kết quả thật."""
    if result.startswith("LỖI"):
        return _clip(_first_line(result), 160)
    if name == "calculate":
        return _clip(_first_line(result), 160)
    if name == "compare_numbers":
        return _clip(_first_line(result), 160)
    if name == "search_documents":
        query = str(args.get("query", "")).strip()
        document = (labels or {}).get(str(args.get("document", "")), str(args.get("document", "")))
        articles = list(dict.fromkeys(f"Điều {n}" for n in _ARTICLE.findall(result)))
        nothing_new = next((line for line in result.splitlines() if line.startswith("Không có Điều nào mới")), None)
        found = ", ".join(articles[:6]) if articles else "không có Điều mới" if nothing_new else _clip(_first_line(result), 80)
        where = f" trong {document}" if document else ""
        return _clip(f"“{query}”{where} → {found}", 200)
    if name == "web_search":
        query = str(args.get("query", "")).strip()
        count = len(re.findall(r"(?m)^\[\d+\]", result))
        return _clip(f"“{query}” → {count} kết quả" if count else f"“{query}” → không có kết quả", 200)
    return _clip(_first_line(result), 160)


class Trace:
    def __init__(self, emit: Callable[[dict], None] | None = None, document_labels: dict[str, str] | None = None):
        self.steps: list[dict] = []
        self._emit = emit
        self._started: dict[str, float] = {}
        self._thinking: dict | None = None
        self._idle_since = time.monotonic()  # lúc bước gần nhất kết thúc (hoặc lúc bắt đầu lượt)
        self.document_labels = document_labels or {}

    def _send(self, step: dict) -> None:
        if self._emit is not None:
            try:
                self._emit(dict(step))
            except Exception:  # noqa: BLE001 - mất một sự kiện hiển thị không được làm hỏng lượt chat
                logger.warning("Không gửi được bước suy luận", exc_info=True)

    def start(self, kind: str, label: str, *, since_idle: bool = False, **fields) -> dict:
        """since_idle: tính giờ từ lúc bước trước kết thúc, để bước gồm cả thời gian chờ model."""
        if kind != "think":
            self.end_thought()
        step = {"id": f"s{len(self.steps) + 1}", "kind": kind, "label": label, "status": "running", "ms": None, **fields}
        self.steps.append(step)
        self._started[step["id"]] = self._idle_since if since_idle else time.monotonic()
        self._send(step)
        return step

    def finish(self, step: dict, status: str = "done", **fields) -> dict:
        step.update(fields)
        step["status"] = status
        began = self._started.pop(step["id"], None)
        if began is not None:
            step["ms"] = int((time.monotonic() - began) * 1000)
        self._idle_since = time.monotonic()
        self._send(step)
        return step

    # --- suy nghĩ của model (thought summaries của Gemini) ---
    def thought(self, text: str) -> None:
        if not text:
            return
        if self._thinking is None:
            self._thinking = self.start("think", "Suy nghĩ", thought="")
        step = self._thinking
        step["thought"] = _clip(step["thought"] + text, THOUGHT_CHARS)
        title = _BOLD_TITLE.match(step["thought"])
        if title:
            step["label"] = title.group(1).strip()
        self._send(step)

    def end_thought(self) -> None:
        if self._thinking is not None:
            step, self._thinking = self._thinking, None
            step["thought"] = _BOLD_TITLE.sub("", step["thought"], count=1).strip()
            self.finish(step)

    # --- công cụ ---
    def tool_start(self, name: str, args: dict) -> dict:
        purpose = str(args.get("purpose") or "").strip()
        label = _clip(purpose, 80) if purpose else TOOL_LABELS.get(name, name)
        shown = {key: value for key, value in args.items() if key != "purpose"}
        return self.start("tool", label, tool=name, args=shown)

    def tool_end(self, step: dict, result: str) -> None:
        name, args = step.get("tool", ""), step.get("args") or {}
        status = "error" if result.startswith("LỖI") else "done"
        self.finish(
            step, status,
            result=_clip(result, RESULT_CHARS),
            summary=summarize_tool(name, args, result, self.document_labels),
        )
        if settings.env == "dev":  # tham số chứa số liệu của người dùng: chỉ ghi log ở máy dev; trace vẫn lưu kèm tin nhắn
            logger.info(
                "Bước suy luận: tool=%s args=%s ms=%s summary=%s",
                name, json.dumps(args, ensure_ascii=False)[:300], step["ms"], step["summary"],
            )

    def close_running(self, status: str = "error") -> None:
        """Lượt chat dừng giữa chừng: đóng các bước còn đang chạy để nhật ký không treo ở trạng thái running."""
        self.end_thought()
        for step in self.steps:
            if step["status"] == "running":
                self.finish(step, status)
