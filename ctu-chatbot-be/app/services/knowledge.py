"""Kiến thức bổ sung do admin nhập: quy tắc dữ liệu và bước "embedding" đưa vào vector DB."""

import hashlib
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import KnowledgeEntry, KnowledgeVariant
from app.services.chat.route_catalog import vector_docs_root
from app.services.rag.knowledge import KnowledgeStore

EMBED_GROUP = 16  # embedding theo nhóm, lưu trạng thái sau từng nhóm: lỗi giữa chừng thì các nhóm trước vẫn giữ


def snapshot_path() -> Path:
    return vector_docs_root() / "knowledge.json"


def normalize_question(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower().rstrip(" ?!.")


def question_key(question: str) -> str:
    return hashlib.sha256(normalize_question(question).encode("utf-8")).hexdigest()


def content_hash(question: str, answer: str, variants: list[str] | None = None) -> str:
    """Không có cách hỏi khác thì trùng băm kiểu cũ, để các mục đã embedding trước đây không bị coi là đã sửa."""
    text = f"{question}\n{answer}"
    if variants:
        text += "\n" + "\n".join(sorted(variants))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def entry_hash(entry: KnowledgeEntry) -> str:
    return content_hash(entry.question, entry.answer, [v.question for v in entry.variants])


def questions_of(entry: KnowledgeEntry) -> list[tuple[str, str]]:
    """[(id vector, câu hỏi)]: câu hỏi chính rồi tới các cách hỏi khác."""
    return [(str(entry.id), entry.question), *((f"{entry.id}:{v.id}", v.question) for v in entry.variants)]


def keys_taken(db: Session, keys: list[str], own: KnowledgeEntry | None = None) -> bool:
    """Có câu hỏi nào (chính hoặc cách hỏi khác) đang thuộc mục KHÁC không."""
    own_id = own.id if own is not None else None
    mains = db.scalars(select(KnowledgeEntry.id).where(KnowledgeEntry.question_key.in_(keys)))
    others = db.scalars(select(KnowledgeVariant.entry_id).where(KnowledgeVariant.question_key.in_(keys)))
    return any(found != own_id for found in (*mains, *others))


def set_variants(entry: KnowledgeEntry, questions: list[str]) -> bool:
    """Thay danh sách cách hỏi khác, giữ nguyên id của câu còn lại (để dùng lại vector). Trả về True nếu có thay đổi."""
    before = [(v.question, v.position) for v in entry.variants]
    current = {v.question_key: v for v in entry.variants}
    kept = []
    for position, question in enumerate(questions):
        key = question_key(question)
        variant = current.get(key) or KnowledgeVariant(id=uuid.uuid4(), question_key=key)
        variant.question, variant.position = question, position
        kept.append(variant)
    entry.variants = kept
    return before != [(v.question, v.position) for v in kept]


def status_of(entry: KnowledgeEntry) -> str:
    """'embedded' (đã vào vector DB và nội dung chưa đổi) | 'pending' (chưa embedding, hoặc đã sửa sau lần embedding gần nhất)."""
    return "embedded" if entry.embedded_hash == entry_hash(entry) else "pending"


def embed_entries(db: Session, store: KnowledgeStore, entries: list[KnowledgeEntry]) -> int:
    """Embedding các mục vào vector DB và ghi nhận trạng thái. Ném EmbeddingError nếu API embedding lỗi
    (các nhóm đã xong trước đó vẫn được ghi nhận)."""
    done = 0
    for start in range(0, len(entries), EMBED_GROUP):
        group = entries[start : start + EMBED_GROUP]
        rows = [(vector_id, question, e.answer) for e in group for vector_id, question in questions_of(e)]
        stored = store.stored([vector_id for vector_id, _q, _a in rows])
        fresh = []
        for vector_id, question, answer in rows:
            old = stored.get(vector_id)
            if old is not None and old[0] == question:
                store.upsert_vector(vector_id, question, answer, old[1])  # câu hỏi không đổi: chỉ cập nhật câu trả lời
            else:
                fresh.append((vector_id, question, answer))
        for index in range(0, len(fresh), EMBED_GROUP):
            store.upsert(fresh[index : index + EMBED_GROUP])
        for entry in group:
            store.delete_entry(str(entry.id), keep={vector_id for vector_id, _q in questions_of(entry)})
        now = datetime.now(timezone.utc)
        for entry in group:
            entry.embedded_hash = entry_hash(entry)
            entry.embedded_at = now
        db.commit()
        done += len(group)
    return done
