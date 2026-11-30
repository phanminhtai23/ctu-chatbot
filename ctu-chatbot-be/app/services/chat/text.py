import re
from langchain_core.messages import BaseMessage


def message_text(message: BaseMessage) -> str:
    """Gemini có thể trả content là chuỗi hoặc danh sách khối; gom phần chữ lại."""
    content = message.content
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
    return "".join(parts)


_ENGLISH_WORDS = re.compile(
    r"\b(?:the|is|are|am|my|me|i|you|your|what|which|how|when|where|why|can|could|do|does|have|has|with|of|to|for|and|in|on|if|will|would|should)\b"
)


def is_english(text: str) -> bool:
    """Nhận diện tiếng Anh một cách bảo thủ: không có dấu tiếng Việt và có từ ba từ chức năng tiếng Anh khác nhau."""
    lowered = text.lower()
    if re.search(r"[à-ỹđ]", lowered):
        return False
    return len(set(_ENGLISH_WORDS.findall(lowered))) >= 3
