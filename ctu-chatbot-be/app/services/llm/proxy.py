import logging
from datetime import datetime

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from app.core.config import settings

logger = logging.getLogger("app.llm")


class ProxyQuota(BaseModel):
    """Hạn mức và số request của một model, cộng mọi key. `None` = không đặt trần."""

    model: str
    rpm_per_project: int
    rpd_per_project: int
    ready_keys: int
    requests_minute: int
    requests_today: int
    remaining_minute: int | None
    remaining_today: int | None


class ProxyRoute(BaseModel):
    path: str
    models: list[str]
    default_model: str
    key_count: int
    rpm_per_project: int
    rpd_per_project: int
    quotas: list[ProxyQuota] = []


class ProxyRoutes(BaseModel):
    routes: list[ProxyRoute]
    day_reset_at: datetime | None = None


def proxy_url(route: str) -> str:
    return f"{settings.proxy_llm_url.rstrip('/')}/{route.strip('/')}"


def _fetch_routes() -> ProxyRoutes:
    response = httpx.get(
        proxy_url("routes"),
        headers={"Authorization": f"Bearer {settings.proxy_llm_key}"},
        timeout=2,
    )
    response.raise_for_status()
    return ProxyRoutes.model_validate_json(response.content)


def fetch_proxy_routes() -> list[ProxyRoute]:
    return _fetch_routes().routes


def missing_proxy_models(routes: list[ProxyRoute]) -> list[tuple[str, str]]:
    routes_by_path = {route.path: route.models for route in routes}
    required = [
        ("/gemini", settings.llm_model),
        ("/gemini/embedding", settings.embedding_model),
    ]
    if settings.decision_model:
        required.append(("/gemini/decision", settings.decision_model))
    if settings.document_ingest_enabled or settings.document_catalog_edit_enabled:
        required.append((f"/{settings.proxy_llm_ingest_route.strip('/')}", settings.ingest_model))
    return [(path, model) for path, model in required
            if model.removeprefix("models/") not in routes_by_path.get(path, [])]


def log_proxy_routes() -> None:
    if not settings.proxy_llm_key:
        logger.warning("LLM proxy | thiếu PROXY_LLM_KEY")
        return
    try:
        routes = fetch_proxy_routes()
    except httpx.HTTPStatusError as exc:
        logger.warning("LLM proxy | GET /routes trả HTTP %d", exc.response.status_code)
        return
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        logger.warning("LLM proxy | không kết nối được GET /routes (%s)", type(exc).__name__)
        return
    except ValueError:
        logger.warning("LLM proxy | GET /routes trả cấu hình không hợp lệ")
        return

    logger.info("LLM proxy | kết nối thành công | routes=%d", len(routes))
    for route in routes:
        logger.info(
            "LLM proxy | route=%s | models=%s | default=%s | keys=%d",
            route.path, ", ".join(route.models), route.default_model, route.key_count,
        )

    for path, model in missing_proxy_models(routes):
        logger.warning("LLM proxy | chưa đăng ký model=%s trên route=%s", model, path)


def proxy_sdk(route: str, timeout: float = 180) -> genai.Client:
    if not settings.proxy_llm_key:
        raise ValueError("Set PROXY_LLM_KEY to connect to the LLM proxy")
    return genai.Client(
        vertexai=False,
        api_key=settings.proxy_llm_key,
        http_options=types.HttpOptions(
            base_url=proxy_url(route), api_version="v1beta", timeout=int(timeout * 1000),
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


def proxy_error(exc: BaseException) -> tuple[int | None, int | None]:
    """Read status and retry delay through LangChain and SDK exception wrappers."""
    seen: set[int] = set()
    pending = [exc]
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, errors.APIError):
            response = item.response
            header = (getattr(response, "headers", None) or {}).get("Retry-After", "")
            if header.isdecimal() and len(header) <= 8:
                return item.code, max(1, int(header))
            return item.code, None
        if isinstance(item, httpx.TimeoutException):
            return 504, None
        if isinstance(item, httpx.TransportError):
            return 502, None
        pending.extend(parent for parent in (item.__context__, item.__cause__) if parent is not None)
    return None, None


def gemini_quota() -> tuple[ProxyRoute, datetime] | None:
    """Route /gemini kèm số request proxy đã đếm và giờ đặt lại quota ngày; None khi không đọc được."""
    if not settings.proxy_llm_key:
        return None
    try:
        reply = _fetch_routes()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None
    route = next((item for item in reply.routes if item.path == "/gemini"), None)
    if route is None or not route.quotas or reply.day_reset_at is None:
        return None
    return route, reply.day_reset_at
