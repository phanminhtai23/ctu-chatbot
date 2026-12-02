import logging
from contextlib import asynccontextmanager

import anyio.to_thread
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.api.v1 import api_router
from app.core.config import settings
from app.services.chat import route_catalog
from app.services.chat.graph import build_chat_graph
from app.services.llm.gemini import GeminiClient
from app.services.llm.proxy import log_proxy_routes
from app.services.ingest import storage
from app.services.ingest.manager import JobManager
from app.services.ingest.catalog import DocumentCatalog
from app.services.ingest.vision import GeminiVision
from app.services.rag.embeddings import CachedQueryEmbedder, GeminiEmbedder
from app.services.rag.knowledge import KnowledgeStore
from app.services.rag.store import Retriever, VectorStore, default_chroma_path, ensure_index

logger = logging.getLogger("app")
if not logger.handlers:  # uvicorn chỉ cấu hình logger của nó; không có dòng này thì log INFO của app.* (thời gian từng bước...) bị nuốt
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)


def _document_label(node: dict) -> str:
    number = node.get("decision_no")
    return f"{node['label']} - {number}" if number else node["label"]


def _log_rag_documents(store: VectorStore, article_count: int, active: dict | None = None) -> None:
    try:
        catalog = route_catalog.load_config()
    except ValueError:
        logger.warning("RAG: không đọc được cấu hình tuyến tài liệu", exc_info=True)
        catalog = route_catalog.DEFAULT_CONFIG

    primary_collection = store.collection_name
    primary_route = next((node for node in catalog["nodes"] if node.get("collection") == primary_collection), None)
    if active is not None:
        primary_label = active.get("filename") or f"Quy chế học vụ (phiên bản {active['version']})"
    else:
        primary_label = _document_label(primary_route) if primary_route is not None else primary_collection

    documents: dict[str, tuple[str, int]] = {}
    if article_count:
        documents[primary_collection] = (primary_label, article_count)
    else:
        logger.warning("RAG tài liệu: %s | 0 Điều | collection=%s", primary_label, primary_collection)

    for node in route_catalog.enabled_nodes(catalog):
        if node["kind"] != "document":
            continue
        if active is not None and node["id"] == "regulation" and not node.get("document_slug"):
            continue  # Tuyến quy chế mặc định dùng phiên bản đang kích hoạt, đã tính ở trên.
        collection = node["collection"]
        if collection == primary_collection or collection in documents:
            continue
        label = _document_label(node)
        try:
            count = store.count(collection=collection)
        except Exception:  # Log bổ sung không được làm tắt RAG khi một collection không đọc được.
            logger.warning("RAG: không đếm được số Điều của %s | collection=%s", label, collection, exc_info=True)
            continue
        if count:
            documents[collection] = (label, count)
        else:
            logger.warning("RAG tài liệu: %s | 0 Điều | collection=%s | chưa có chỉ mục", label, collection)

    logger.info(
        "RAG sẵn sàng: %d tài liệu, %d Điều trong ChromaDB",
        len(documents), sum(count for _, count in documents.values()),
    )
    for collection, (label, count) in documents.items():
        logger.info("RAG tài liệu: %s | %d Điều | collection=%s", label, count, collection)


def build_retriever() -> Retriever | None:
    """Kho vector ChromaDB (nhúng, không cần server) chứa các Điều của quy định.

    Lỗi ở đây (thiếu key embedding, mất mạng...) không được làm app chết: chatbot vẫn chạy nhưng không có ngữ cảnh.
    """
    try:
        embedder = CachedQueryEmbedder(GeminiEmbedder.from_settings())  # cùng một câu hỏi chỉ nhúng một lần cho cả quy chế lẫn kiến thức bổ sung
        knowledge = KnowledgeStore(embedder, path=default_chroma_path())
        active = storage.read_active()
        if active is not None:
            # Admin đã nạp tài liệu mới qua trang quản trị: dùng collection của phiên bản đó (đã vector hóa sẵn).
            store = VectorStore(embedder, path=default_chroma_path(), collection=active["collection"])
            count = store.count()
            if count > 0:
                _log_rag_documents(store, count, active)
                return Retriever(store, knowledge=knowledge)
            logger.warning("Collection của phiên bản %s trống, quay về tài liệu mặc định", active["version"])
        store = VectorStore(embedder, path=default_chroma_path())
        count = ensure_index(store)
        _log_rag_documents(store, count)
        return Retriever(store, knowledge=knowledge)
    except Exception:  # noqa: BLE001
        logger.exception("Không dựng được RAG; chatbot chạy không có ngữ cảnh quy định")
        return None


def apply_worker_threads() -> None:
    # Mọi endpoint `def` và lượt chat stream dùng chung threadpool mặc định của AnyIO; phải đặt trong event loop đang chạy.
    anyio.to_thread.current_default_thread_limiter().total_tokens = settings.worker_threads


@asynccontextmanager
async def lifespan(app: FastAPI):
    apply_worker_threads()
    # Checkpointer Postgres của LangGraph: lưu lịch sử chat theo thread_id (= id cuộc trò chuyện).
    # Kết nối bắt buộc autocommit + dict_row + prepare_threshold=0 (theo yêu cầu của PostgresSaver).
    pool = ConnectionPool(
        conninfo=settings.database_url.replace("postgresql+psycopg2://", "postgresql://"),
        min_size=1,
        max_size=settings.checkpoint_pool_size,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False,
    )
    pool.open(wait=True)
    checkpointer = PostgresSaver(pool)
    checkpointer.setup()  # tạo bảng checkpoint nếu chưa có (chạy an toàn nhiều lần)

    log_proxy_routes()
    retriever = build_retriever()
    app.state.retriever = retriever  # trang quản trị kiến thức bổ sung dùng chung kho vector này
    llm = GeminiClient.from_settings()
    app.state.llm = llm  # trang quản trị nhờ LLM viết lại prompt phân loại
    app.state.chat_graph = build_chat_graph(llm, checkpointer, retriever, decision_llm=GeminiClient.for_decisions())
    app.state.ingest_manager = JobManager(retriever, GeminiVision.from_settings, GeminiEmbedder.from_settings)
    app.state.document_catalog = DocumentCatalog(GeminiVision.from_settings, GeminiEmbedder.from_settings)
    try:
        yield
    finally:
        pool.close()


app = FastAPI(title="CTU Chatbot API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)
