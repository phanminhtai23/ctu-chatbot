import math
import time
from typing import Protocol

from app.core.config import settings
from app.services.llm.proxy import proxy_error, proxy_sdk

_BATCH = 16
_MAX_WAIT_FOR_KEY = 20


class Embedder(Protocol):
    """Thứ duy nhất kho vector cần từ embedding; GeminiEmbedder và bản giả trong test đều đáp ứng."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class EmbeddingError(Exception):
    pass


class CachedQueryEmbedder:
    """Bọc một embedder: nhớ vector của các câu hỏi vừa nhúng. Một lượt chat tra cứu cả văn bản quy chế lẫn kiến thức
    bổ sung (và có khi tra cứu lại riêng câu mới nhất để chọn tuyến), nên cùng một câu hỏi được nhúng nhiều lần;
    cache giúp chỉ tốn MỘT lần gọi API embedding cho mỗi câu."""

    def __init__(self, inner: Embedder, size: int = 64):
        self._inner = inner
        self._size = size
        self._cache: dict[str, list[float]] = {}

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._inner.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        cached = self._cache.get(text)
        if cached is None:
            cached = self._inner.embed_query(text)
            if len(self._cache) >= self._size:
                self._cache.pop(next(iter(self._cache)))  # bỏ câu cũ nhất
            self._cache[text] = cached
        return cached


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


class GeminiEmbedder:
    """Tạo embedding qua proxy với định dạng vector dùng trong ChromaDB.

    `gemini-embedding-2` không dùng `task_type`: chỉ dẫn nằm ngay trong nội dung.
    """

    def __init__(self, client, model: str, dim: int):
        self._client = client
        self._model = model
        self._dim = dim

    @classmethod
    def from_settings(cls) -> "GeminiEmbedder":
        try:
            client = proxy_sdk("gemini/embedding")
        except ValueError as exc:
            raise EmbeddingError(str(exc)) from exc
        return cls(client, settings.embedding_model, settings.embedding_dim)

    def _embed(self, contents: list[str]) -> list[list[float]]:
        from google.genai import types

        config = types.EmbedContentConfig(output_dimensionality=self._dim)
        # gemini-embedding-2 gộp một list chuỗi thành MỘT vector; bọc từng text trong Content để mỗi text một vector.
        wrapped = [types.Content(parts=[types.Part(text=text)]) for text in contents]
        for attempt in range(3):
            try:
                result = self._client.models.embed_content(model=self._model, contents=wrapped, config=config)
                break
            except Exception as exc:
                status, delay = proxy_error(exc)
                if attempt < 2:
                    if status == 429 and delay is not None and delay <= _MAX_WAIT_FOR_KEY:
                        time.sleep(delay)
                        continue
                    if status in {502, 503, 504}:
                        time.sleep(3 * (attempt + 1))
                        continue
                raise EmbeddingError(f"Proxy embedding thất bại (HTTP {status})" if status else "Proxy embedding thất bại") from exc
        values = [item.values for item in result.embeddings or []]
        if len(values) != len(contents) or any(not vector for vector in values):
            raise EmbeddingError("Proxy trả về thiếu vector embedding")
        return [_normalize(list(vector)) for vector in values]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _BATCH):
            vectors.extend(self._embed([f"title: none | text: {t}" for t in texts[start : start + _BATCH]]))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._embed([f"task: question answering | query: {text}"])[0]
