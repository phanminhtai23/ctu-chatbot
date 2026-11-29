"""Gọi Gemini qua proxy để chép chữ và khoanh vị trí từng Điều."""

import json
import re
import time
from typing import Protocol

from app.core.config import settings
from app.services.llm.proxy import proxy_error, proxy_sdk

OCR_PROMPT = """Đây là các trang ảnh (scan) của một văn bản quy định tiếng Việt, theo thứ tự: trang {pages}.
Hãy chép lại CHÍNH XÁC toàn bộ chữ trên từng trang.
- Trước nội dung mỗi trang ghi một dòng riêng đúng dạng `--- Trang N ---` (N là số trang ở trên).
- Giữ nguyên từng đoạn, từng khoản (1., 2., a), b)...), mỗi đoạn một dòng. Tiêu đề "Chương ..." và "Điều N. ..." nằm ở dòng riêng.
- Bảng: viết dạng Markdown (| cột 1 | cột 2 |, kèm dòng | --- | --- |). Công thức: viết bằng chữ và ký hiệu thường, KHÔNG dùng LaTeX.
- Giữ cả số trang nếu có. Không tóm tắt, không bình luận, không thêm ``` hay lời dẫn."""

LOCATE_PROMPT = """Đây là trang {page} của một văn bản quy định tiếng Việt (bản scan).
Hãy xác định MỌI khối văn bản trên trang theo thứ tự đọc: tiêu đề "Điều N. ...", từng đoạn văn, từng khoản (1., 2., a), b)...), và từng bảng.
Với mỗi khối trả về:
- "box_2d": [ymin, xmin, ymax, xmax] chuẩn hoá về 0-1000, ôm sát khối chữ.
- "article": số N của "Điều N." mà khối đó thuộc về. Khối thuộc Điều gần nhất phía trên nó. Các khối nằm đầu trang, trước mọi tiêu đề "Điều", là phần tiếp theo của Điều {previous}.
Quy tắc:
- Bỏ qua số trang, dòng đầu/cuối trang, tiêu đề "Chương ..." (article = null).
- Mỗi khoản/đoạn là một khối riêng; một bảng là một khối.
- KHÔNG chép lại nội dung chữ.
Chỉ trả JSON: {{"blocks": [{{"article": 12, "box_2d": [ymin, xmin, ymax, xmax]}}, ...]}}"""


class VisionError(Exception):
    """Gemini không đọc được ảnh (hết hạn mức ở mọi key, lỗi mạng kéo dài, phản hồi hỏng...)."""


class VisionBlocked(VisionError):
    """Gemini trả rỗng / bị chặn (thường là bộ lọc trích dẫn nguyên văn khi gửi nhiều trang một lúc)."""


class Vision(Protocol):
    def ocr(self, images: list[bytes], page_numbers: list[int]) -> str: ...

    def locate(self, image: bytes, page: int, previous_article: int | None) -> list[dict]: ...


class GeminiVision:
    def __init__(self, client, model: str, interval: float = 0.0):
        self._client = client
        self._model = model
        self._interval = interval
        self._last_call = 0.0

    @classmethod
    def from_settings(cls) -> "GeminiVision":
        try:
            client = proxy_sdk(settings.proxy_llm_ingest_route, timeout=195)
        except ValueError as exc:
            raise VisionError(str(exc)) from exc
        return cls(client, settings.ingest_model, settings.ingest_call_interval_seconds)

    def _generate(self, contents: list, json_mode: bool) -> str:
        from google.genai import types

        config = types.GenerateContentConfig(
            temperature=0, response_mime_type="application/json" if json_mode else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        for attempt in range(4):
            wait = self._interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()
            try:
                response = self._client.models.generate_content(model=self._model, contents=contents, config=config)
                break
            except Exception as exc:
                status, delay = proxy_error(exc)
                if attempt < 3:
                    if status == 429 and delay is not None and delay <= 30:
                        time.sleep(delay)
                        continue
                    if status in {502, 503, 504}:
                        time.sleep(5 * (attempt + 1))
                        continue
                raise VisionError(f"Proxy Gemini thất bại (HTTP {status})" if status else "Proxy Gemini thất bại") from exc
        text = response.text or ""
        if not text.strip():
            raise VisionBlocked("Gemini trả về rỗng (có thể bị chặn nội dung)")
        return text

    def ocr(self, images: list[bytes], page_numbers: list[int]) -> str:
        from google.genai import types

        parts = [types.Part.from_bytes(data=img, mime_type="image/jpeg") for img in images]
        prompt = OCR_PROMPT.format(pages=", ".join(str(n) for n in page_numbers))
        return self._generate([*parts, prompt], json_mode=False)

    def locate(self, image: bytes, page: int, previous_article: int | None) -> list[dict]:
        from google.genai import types

        previous = previous_article if previous_article is not None else "(chưa có, trang đầu của Quy định)"
        text = self._generate(
            [types.Part.from_bytes(data=image, mime_type="image/jpeg"), LOCATE_PROMPT.format(page=page, previous=previous)],
            json_mode=True,
        )
        try:
            data = json.loads(re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE))
        except ValueError as exc:
            raise VisionError(f"Phản hồi khoanh vùng trang {page} không phải JSON") from exc
        blocks = data.get("blocks") if isinstance(data, dict) else data
        return blocks if isinstance(blocks, list) else []
