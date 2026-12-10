"""Gắn câu phủ định ngắn với phạm vi tín chỉ mà chatbot vừa hỏi."""

import re

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.services.chat.moderation import fold
from app.services.chat.text import message_text


_NO = re.compile(r"(?:khong(?: co)?|ko|k|hong)(?:\s+(?:a|nha|nhe))?\W*")
_INCLUDES = re.compile(r"\b(?:gom|tinh ca|tinh luon|tinh vao)\b")
_CONDITION = re.compile(r"\b(?:hoc phan|mon|tin chi) dieu kien\b")
_EXCLUSIONS = (
    (_CONDITION, "học phần điều kiện"),
    (re.compile(r"\b(?:diem|mon bi) f\b"), "môn bị F"),
    (re.compile(r"\b(?:diem m|mien hoc)\b"), "môn được miễn học điểm M"),
)


def clarify_projection_replies(history: list[BaseMessage]) -> list[BaseMessage]:
    """Làm rõ câu trả lời cho model, giữ nguyên lời người dùng trong checkpoint."""
    result = list(history)
    for index, (previous, message) in enumerate(zip(history, history[1:]), 1):
        if not isinstance(previous, AIMessage) or not isinstance(message, HumanMessage):
            continue
        if not _NO.fullmatch(fold(message_text(message)).strip()):
            continue
        question, marker, rest = fold(message_text(previous)).partition("?")
        if not marker or ("?" in rest and not rest.lstrip().startswith("neu co")):
            continue
        if "tin chi" not in question or not _INCLUDES.search(question):
            continue
        if "chuong trinh" in question and "da hoc" not in question and _CONDITION.search(question):
            clarification = "Tổng tín chỉ của chương trình đã nêu không bao gồm các học phần điều kiện."
        elif "da hoc" in question and "chuong trinh" not in question:
            exclusions = [label for pattern, label in _EXCLUSIONS if pattern.search(question)]
            if not exclusions:
                continue
            clarification = "Số tín chỉ đã học đã nêu không bao gồm " + ", ".join(exclusions) + "."
        else:
            continue
        result[index] = message.model_copy(update={"content": f"{message_text(message)}. {clarification}"})
    return result
