import json
import math
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ValidationError, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.config import settings
from app.db.session import get_db
from app.models import KnowledgeEntry, KnowledgeVariant, User
from app.services import knowledge as kb
from app.services.chat import route_catalog
from app.services.ingest.storage import atomic_write_text
from app.services.rag.embeddings import EmbeddingError
from app.services.rag.knowledge import MAX_VARIANTS, KnowledgeStore

router = APIRouter(prefix="/admin/knowledge", tags=["admin"], dependencies=[Depends(require_admin)])

MAX_QUESTION = 500
MAX_ANSWER = 4000


def get_knowledge_store_optional(request: Request) -> KnowledgeStore | None:
    retriever = getattr(request.app.state, "retriever", None)
    return getattr(retriever, "knowledge", None)


def require_knowledge_store(store: KnowledgeStore | None = Depends(get_knowledge_store_optional)) -> KnowledgeStore:
    if store is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="KNOWLEDGE_UNAVAILABLE")
    return store


def clean_variants(values: list[str]) -> list[str]:
    """Bỏ khoảng trắng và ô trống; báo lỗi nếu quá dài, quá nhiều hoặc tự trùng nhau."""
    cleaned = [v.strip() for v in values if v.strip()]
    if len(cleaned) > MAX_VARIANTS or any(len(v) > MAX_QUESTION for v in cleaned):
        raise ValueError(f"at most {MAX_VARIANTS} variants of 1-{MAX_QUESTION} characters")
    return cleaned


class EntryIn(BaseModel):
    question: str
    answer: str
    variants: list[str] = []

    @field_validator("variants")
    @classmethod
    def _variants(cls, v: list[str]) -> list[str]:
        return clean_variants(v)

    @property
    def keys(self) -> list[str]:
        return [kb.question_key(q) for q in (self.question, *self.variants)]

    @field_validator("question", "answer")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("question")
    @classmethod
    def _question(cls, v: str) -> str:
        if not v or len(v) > MAX_QUESTION:
            raise ValueError(f"question must be 1-{MAX_QUESTION} characters")
        return v

    @field_validator("answer")
    @classmethod
    def _answer(cls, v: str) -> str:
        if not v or len(v) > MAX_ANSWER:
            raise ValueError(f"answer must be 1-{MAX_ANSWER} characters")
        return v


class EntryPatch(BaseModel):
    question: str | None = None
    answer: str | None = None
    variants: list[str] | None = None

    @field_validator("variants")
    @classmethod
    def _variants(cls, v: list[str] | None) -> list[str] | None:
        return clean_variants(v) if v is not None else v

    @field_validator("question", "answer")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return v.strip() if v is not None else v


class KnowledgeSnapshot(BaseModel):
    version: Literal[1] = 1
    entries: list[EntryIn]


class TransferEntry(EntryIn):
    vector: list[float] | None = None
    variant_vectors: list[list[float] | None] = []


class KnowledgeTransfer(BaseModel):
    version: Literal[1] = 1
    model: str
    dimension: int
    entries: list[TransferEntry]


class TestIn(BaseModel):
    query: str

    @field_validator("query")
    @classmethod
    def _query(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > MAX_QUESTION:
            raise ValueError("query must be 1-500 characters")
        return v


def _item(entry: KnowledgeEntry) -> dict:
    return {
        "id": str(entry.id),
        "question": entry.question,
        "variants": [v.question for v in entry.variants],
        "answer": entry.answer,
        "status": kb.status_of(entry),
        "embedded_at": entry.embedded_at.isoformat() if entry.embedded_at else None,
        "created_at": entry.created_at.isoformat(),
        "updated_at": entry.updated_at.isoformat() if entry.updated_at else None,
    }


def _stats(db: Session, store: KnowledgeStore | None) -> dict:
    entries = db.scalars(select(KnowledgeEntry)).all()
    ready = [e for e in entries if kb.status_of(e) == "embedded"]
    embedded = len(ready)
    return {
        "total": len(entries),
        "embedded": embedded,
        "pending": len(entries) - embedded,
        # Số vector phải có (mỗi cách hỏi một vector) và số thật trong ChromaDB; thiếu nghĩa là kho vector bị mất/đổi
        # (cần "Nhúng lại tất cả").
        "expected_vectors": sum(1 + len(e.variants) for e in ready),
        "vector_count": store.count() if store is not None else None,
    }


@router.get("")
def list_entries(
    q: str = Query("", max_length=100),
    state: Literal["all", "pending", "embedded"] = "all",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    store: KnowledgeStore | None = Depends(get_knowledge_store_optional),
) -> dict:
    conditions = []
    if q.strip():
        like = f"%{q.strip().lower()}%"
        conditions.append(or_(func.lower(KnowledgeEntry.question).like(like), func.lower(KnowledgeEntry.answer).like(like), KnowledgeEntry.variants.any(func.lower(KnowledgeVariant.question).like(like))))
    rows = db.scalars(select(KnowledgeEntry).where(*conditions).order_by(KnowledgeEntry.created_at.desc())).all()
    if state != "all":
        rows = [e for e in rows if kb.status_of(e) == state]
    return {
        "total": len(rows),
        "items": [_item(e) for e in rows[offset : offset + limit]],
        "stats": _stats(db, store),
        "min_score": settings.kb_min_score,
        "snapshot": {
            "can_export": route_catalog.editable(),
            "sync_enabled": settings.document_catalog_sync_enabled,
            "available": kb.snapshot_path().is_file(),
        },
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create_entry(body: EntryIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    if len(set(body.keys)) != len(body.keys) or kb.keys_taken(db, body.keys):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="DUPLICATE_QUESTION")
    entry = KnowledgeEntry(question=body.question, answer=body.answer, question_key=kb.question_key(body.question), created_by=admin.id)
    kb.set_variants(entry, body.variants)
    db.add(entry)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="DUPLICATE_QUESTION") from None
    db.refresh(entry)
    return _item(entry)


@router.patch("/{entry_id}")
def update_entry(
    entry_id: uuid.UUID,
    body: EntryPatch,
    db: Session = Depends(get_db),
    store: KnowledgeStore | None = Depends(get_knowledge_store_optional),
) -> dict:
    entry = db.get(KnowledgeEntry, entry_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Entry not found")
    changes = body.model_dump(exclude_unset=True)
    variants = changes.pop("variants", None)
    if (not changes and variants is None) or any(v is None or not v for v in changes.values()):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="EMPTY_FIELD")
    question = changes.get("question", entry.question)
    answer = changes.get("answer", entry.answer)
    if len(question) > MAX_QUESTION or len(answer) > MAX_ANSWER:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="TOO_LONG")
    all_questions = [question, *(variants if variants is not None else [v.question for v in entry.variants])]
    keys = [kb.question_key(q) for q in all_questions]
    if len(set(keys)) != len(keys) or kb.keys_taken(db, keys, entry):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="DUPLICATE_QUESTION")
    entry.question, entry.answer, entry.question_key = question, answer, kb.question_key(question)
    if variants is not None:
        kb.set_variants(entry, variants)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="DUPLICATE_QUESTION") from None
    db.refresh(entry)
    if store is not None and variants is not None:
        store.delete_entry(str(entry.id), keep={vector_id for vector_id, _q in kb.questions_of(entry)})  # bỏ cách hỏi đã gỡ ngay
    return _item(entry)


@router.delete("/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_entry(
    entry_id: uuid.UUID,
    db: Session = Depends(get_db),
    store: KnowledgeStore | None = Depends(get_knowledge_store_optional),
) -> Response:
    entry = db.get(KnowledgeEntry, entry_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Entry not found")
    if store is not None:
        store.delete_entry(str(entry.id))  # gỡ mọi cách hỏi khỏi vector DB để chatbot không còn trả lời theo mục này
    db.delete(entry)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _embed(db: Session, store: KnowledgeStore, entries: list[KnowledgeEntry]) -> dict:
    try:
        done = kb.embed_entries(db, store, entries)
    except EmbeddingError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="EMBEDDING_UNAVAILABLE") from None
    return {"embedded": done, "stats": _stats(db, store)}


@router.post("/export")
def export_snapshot(db: Session = Depends(get_db)) -> dict:
    """Ghi các cặp hỏi đáp vào source để đóng gói cùng lần deploy tiếp theo."""
    if not route_catalog.editable():
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="KNOWLEDGE_EXPORT_UNAVAILABLE")
    rows = db.scalars(select(KnowledgeEntry).order_by(KnowledgeEntry.question_key))
    snapshot = KnowledgeSnapshot(entries=[EntryIn(question=row.question, answer=row.answer, variants=[v.question for v in row.variants]) for row in rows])
    data = snapshot.model_dump()
    for item in data["entries"]:
        if not item["variants"]:
            del item["variants"]
    try:
        atomic_write_text(kb.snapshot_path(), json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    except OSError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="KNOWLEDGE_EXPORT_UNAVAILABLE") from None
    return {"count": len(snapshot.entries)}


@router.get("/transfer")
def export_transfer(db: Session = Depends(get_db), store: KnowledgeStore = Depends(require_knowledge_store)) -> dict:
    rows = list(db.scalars(select(KnowledgeEntry).order_by(KnowledgeEntry.question_key)))
    vectors = store.vectors([vid for row in rows if kb.status_of(row) == "embedded" for vid, _q in kb.questions_of(row)])
    return KnowledgeTransfer(
        model=settings.embedding_model, dimension=settings.embedding_dim,
        entries=[
            TransferEntry(
                question=row.question, answer=row.answer, variants=[v.question for v in row.variants],
                vector=vectors.get(str(row.id)), variant_vectors=[vectors.get(f"{row.id}:{v.id}") for v in row.variants],
            )
            for row in rows
        ],
    ).model_dump()


@router.post("/transfer")
def import_transfer(
    body: KnowledgeTransfer, admin: User = Depends(require_admin), db: Session = Depends(get_db),
    store: KnowledgeStore = Depends(require_knowledge_store),
) -> dict:
    if body.model != settings.embedding_model or body.dimension != settings.embedding_dim:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="KNOWLEDGE_EMBEDDING_MISMATCH")
    keys = [kb.question_key(item.question) for item in body.entries]
    every_key = [key for item in body.entries for key in item.keys]
    every_vector = [v for item in body.entries for v in (item.vector, *item.variant_vectors) if v is not None]
    if (
        len(every_key) != len(set(every_key))
        or any(len(v) != body.dimension or not all(math.isfinite(x) for x in v) for v in every_vector)
        or any(item.variant_vectors and len(item.variant_vectors) != len(item.variants) for item in body.entries)
    ):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="KNOWLEDGE_SNAPSHOT_INVALID")
    existing = {row.question_key: row for row in db.scalars(select(KnowledgeEntry))}
    if any(kb.keys_taken(db, item.keys, existing.get(key)) for key, item in zip(keys, body.entries)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="KNOWLEDGE_SYNC_CONFLICT")
    added = updated = embedded = 0
    for key, item in zip(keys, body.entries):
        row = existing.get(key)
        if row is None:
            row = KnowledgeEntry(question_key=key, question=item.question, answer=item.answer, created_by=admin.id)
            db.add(row)
            added += 1
        else:
            updated += int((row.question, row.answer, [v.question for v in row.variants]) != (item.question, item.answer, item.variants))
            row.question, row.answer = item.question, item.answer
        kb.set_variants(row, item.variants)
        row.embedded_hash = None
        row.embedded_at = None
        db.commit()
        store.delete_entry(str(row.id))
        row_vectors = [item.vector, *(item.variant_vectors or [None] * len(item.variants))]
        if all(vector is not None for vector in row_vectors):
            for (vector_id, question), vector in zip(kb.questions_of(row), row_vectors):
                store.upsert_vector(vector_id, question, row.answer, vector)
            row.embedded_hash = kb.entry_hash(row)
            row.embedded_at = datetime.now(timezone.utc)
            db.commit()
            embedded += 1
    return {"added": added, "updated": updated, "embedded": embedded}


@router.post("/sync")
def sync_snapshot(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    store: KnowledgeStore = Depends(require_knowledge_store),
) -> dict:
    """Nhập bản hỏi đáp đã deploy vào Postgres và xây các vector cần thiết."""
    if not settings.document_catalog_sync_enabled:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="KNOWLEDGE_SYNC_DISABLED")
    try:
        snapshot = KnowledgeSnapshot.model_validate_json(kb.snapshot_path().read_bytes())
    except FileNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="KNOWLEDGE_SNAPSHOT_MISSING") from None
    except (OSError, ValidationError):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="KNOWLEDGE_SNAPSHOT_INVALID") from None
    incoming = {kb.question_key(item.question): item for item in snapshot.entries}
    every_key = [key for item in snapshot.entries for key in item.keys]
    if len(every_key) != len(set(every_key)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="KNOWLEDGE_SNAPSHOT_INVALID")

    added = updated = 0
    existing = {row.question_key: row for row in db.scalars(select(KnowledgeEntry))}
    if any(kb.keys_taken(db, item.keys, existing.get(key)) for key, item in incoming.items()):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="KNOWLEDGE_SYNC_CONFLICT")
    synced = []
    for key, item in incoming.items():
        row = existing.get(key)
        if row is None:
            row = KnowledgeEntry(question_key=key, question=item.question, answer=item.answer, created_by=admin.id)
            db.add(row)
            added += 1
            kb.set_variants(row, item.variants)
        else:
            changed = (row.question, row.answer) != (item.question, item.answer)
            row.question, row.answer = item.question, item.answer
            # Bản deploy chưa có cách hỏi khác (file cũ) thì giữ các cách hỏi đã thêm trên server.
            if item.variants:
                changed = kb.set_variants(row, item.variants) or changed
            updated += int(changed)
        synced.append(row)

    # Lưu trước để các mục chờ có thể tiếp tục nhúng nếu API embedding lỗi giữa chừng.
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="KNOWLEDGE_SYNC_CONFLICT") from None
    indexed_ids = store.ids()
    pending = [row for row in synced if kb.status_of(row) == "pending" or any(vid not in indexed_ids for vid, _q in kb.questions_of(row))]
    return {"added": added, "updated": updated, **_embed(db, store, pending)}


@router.post("/embed")
def embed_pending(
    force: bool = Query(False, description="true = embedding lại TẤT CẢ (ví dụ sau khi đổi model embedding hoặc mất kho vector)"),
    db: Session = Depends(get_db),
    store: KnowledgeStore = Depends(require_knowledge_store),
) -> dict:
    """Đưa các mục chưa embedding (hoặc đã sửa) vào vector DB."""
    entries = db.scalars(select(KnowledgeEntry).order_by(KnowledgeEntry.created_at)).all()
    if force:
        store.clear()
    else:
        entries = [e for e in entries if kb.status_of(e) == "pending"]
    return _embed(db, store, list(entries))


@router.post("/{entry_id}/embed")
def embed_one(entry_id: uuid.UUID, db: Session = Depends(get_db), store: KnowledgeStore = Depends(require_knowledge_store)) -> dict:
    entry = db.get(KnowledgeEntry, entry_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Entry not found")
    return _embed(db, store, [entry])


@router.post("/test")
def test_query(body: TestIn, store: KnowledgeStore = Depends(require_knowledge_store)) -> dict:
    """Thử tra cứu như chatbot: mục nào khớp câu hỏi và độ giống bao nhiêu (`used` = đủ điểm để được đưa vào prompt)."""
    try:
        hits = store.search(body.query, 5)
    except EmbeddingError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="EMBEDDING_UNAVAILABLE") from None
    return {
        "min_score": settings.kb_min_score,
        "strong_score": settings.kb_strong_score,
        "hits": [
            {"id": h.id, "question": h.question, "answer": h.answer, "score": h.score, "used": h.score >= settings.kb_min_score}
            for h in hits
        ],
    }
