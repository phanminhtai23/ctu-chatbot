import logging
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from secrets import compare_digest
from time import perf_counter
from zoneinfo import ZoneInfo

import anyio
import httpx
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from config import Config, Route, load_config, model_id
from key_queue import GeminiKeyQueue
from openai_api import ChatRequest, EmbeddingsRequest, OpenAIRequest, ToolSignatures, openai_error

logger = logging.getLogger("uvicorn.error")
GOOGLE_API = "https://generativelanguage.googleapis.com"
GENERATE = {"generateContent", "streamGenerateContent"}
EMBED = {"embedContent", "batchEmbedContents"}
bearer_auth = HTTPBearer(auto_error=False)
sdk_auth = APIKeyHeader(name="x-goog-api-key", auto_error=False)


class InvalidToken(Exception):
    pass


class GeminiFields(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, validate_by_name=True, extra="allow")


class GenerationConfig(GeminiFields):
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    max_output_tokens: int | None = None
    candidate_count: int | None = None
    stop_sequences: list[str] | None = None
    seed: int | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    response_mime_type: str | None = None
    response_schema: dict | None = None
    response_json_schema: dict | None = None
    thinking_config: dict | None = None
    response_modalities: list[str] | None = None


class GenerateRequest(GeminiFields):
    model: str | None = None
    prompt: str | None = Field(default=None, min_length=1)
    contents: list[dict] | None = Field(default=None, min_length=1)
    stream: bool = False
    generation_config: GenerationConfig | None = Field(
        default=None, validation_alias=AliasChoices("config", "generationConfig", "generation_config")
    )
    system_instruction: str | dict | None = None
    safety_settings: list[dict] | None = None
    tools: list[dict] | None = None
    tool_config: dict | None = None
    cached_content: str | None = None


class EmbeddingRequest(GeminiFields):
    model_config = ConfigDict(extra="forbid")
    model: str | None = None
    text: str | None = Field(default=None, min_length=1)
    texts: list[str] | None = Field(default=None, min_length=1, max_length=100)
    content: dict | None = None
    output_dimensionality: int | None = Field(default=None, ge=1)
    task_type: str | None = None
    title: str | None = None


class DecisionRequest(BaseModel):
    model: str | None = None
    input: str | dict | list[dict]
    questions: dict[str, dict] = Field(min_length=1, max_length=1000)


def text_content(text: str) -> dict:
    return {"parts": [{"text": text}]}


def error(status: int, reason: str, message: str, retry_after: int | None = None) -> JSONResponse:
    google_status = {
        400: "INVALID_ARGUMENT", 401: "UNAUTHENTICATED", 404: "NOT_FOUND", 422: "INVALID_ARGUMENT",
        429: "RESOURCE_EXHAUSTED", 502: "UNAVAILABLE", 503: "UNAVAILABLE", 504: "DEADLINE_EXCEEDED",
    }
    details = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason, "domain": "llm-proxy"}]
    headers = {}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
        details.append({"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": f"{retry_after}s"})
    return JSONResponse(
        {"error": {"code": status, "status": google_status[status], "message": message, "details": details}},
        status_code=status, headers=headers,
    )


def upstream_error(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    value = body.get("error") if isinstance(body, dict) else None
    return value if isinstance(value, dict) else {}


def quota_cooldown(response: httpx.Response, details: list[dict], message: str, default: int) -> int:
    retry = response.headers.get("Retry-After", "")
    if retry.isdecimal() and len(retry) <= 8:
        return max(1, min(int(retry), 86_400))
    for detail in details:
        delay = re.fullmatch(r"(\d{1,8}(?:\.\d+)?)s", str(detail.get("retryDelay", "")))
        if delay:
            return max(1, min(math.ceil(float(delay[1])), 86_400))
    delay = re.search(r"retry in (\d{1,8}(?:\.\d+)?)s", message, re.IGNORECASE)
    if delay:
        return max(1, min(math.ceil(float(delay[1])), 86_400))
    metrics = re.sub(r"[^a-z0-9]", "", f"{details} {message}".lower())
    if "perday" in metrics:
        now = datetime.now(ZoneInfo("America/Los_Angeles"))
        reset = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return math.ceil(reset.timestamp() - now.timestamp())
    if "perhour" in metrics:
        return 3600
    if "perminute" in metrics:
        return 60
    if "persecond" in metrics:
        return 1
    return default


async def close_response(response: httpx.Response) -> None:
    with anyio.CancelScope(shield=True):
        await response.aclose()


class UpstreamStream(StreamingResponse):
    def __init__(
        self, response: httpx.Response, queue: GeminiKeyQueue, idx: int, *, body: AsyncIterator[bytes] | None = None,
    ):
        super().__init__(
            response.aiter_bytes() if body is None else body,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self.upstream = response
        self.queue = queue
        self.idx = idx

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await close_response(self.upstream)
            finally:
                self.queue.release(self.idx)


async def forward(
    client: httpx.AsyncClient, config: Config, route: Route, queue: GeminiKeyQueue,
    model: str, operation: str, payload: dict, *, version: str = "v1beta", signatures: ToolSignatures | None = None,
) -> Response:
    tried: set[int] = set()
    upstream_model = route.upstream_model or model
    openai = operation in {"chat/completions", "embeddings"}
    fail = openai_error if openai else error
    gemini_stream = operation == "streamGenerateContent"
    stream = gemini_stream or (operation == "chat/completions" and payload.get("stream", False))
    scope = (route.path, model)
    if openai:
        url = f"{GOOGLE_API}/v1beta/openai/{operation}"
        payload["model"] = upstream_model
        if signatures is not None:
            signatures.restore(scope, payload["messages"])
    elif operation == "decisions":
        url = f"{GOOGLE_API}/v1beta/decisions"
        payload["model"] = upstream_model
    else:
        url = f"{GOOGLE_API}/{version}/models/{upstream_model}:{operation}"

    while (lease := queue.take(tried)) is not None:
        idx, key = lease
        tried.add(idx)
        response = None
        handed_off = False
        cooldown = 0
        started = perf_counter()
        upstream_status: int | str = "transport_error"
        try:
            headers = {"Authorization": f"Bearer {key}"} if openai else {"x-goog-api-key": key}
            try:
                outbound = client.build_request(
                    "POST", url, params={"alt": "sse"} if gemini_stream else None, json=payload, headers=headers,
                )
            except ValueError:
                upstream_status = "invalid_request"
                return fail(400 if openai else 422, "INVALID_REQUEST", "Could not encode the request as JSON.")
            response = await client.send(outbound, stream=True)
            upstream_status = response.status_code
            if response.is_success and stream:
                body = signatures.observe_stream(response, scope) if signatures is not None else None
                result = UpstreamStream(response, queue, idx, body=body)
                handed_off = True
                return result
            await response.aread()
            if response.is_success:
                if signatures is not None:
                    try:
                        reply = response.json()
                    except ValueError:
                        return fail(502, "UPSTREAM_FAILURE", "Gemini did not return a JSON completion.")
                    signatures.remember(scope, reply)
                return Response(response.content, status_code=response.status_code, media_type="application/json")

            upstream = upstream_error(response)
            message = str(upstream.get("message", ""))
            details = upstream.get("details")
            details = [detail for detail in details if isinstance(detail, dict)] if isinstance(details, list) else []
            if response.status_code == 429 or upstream.get("status") == "RESOURCE_EXHAUSTED":
                cooldown = quota_cooldown(response, details, message, config.cooldown)
            elif (
                response.status_code in {401, 403}
                or "api key not valid" in message.lower()
                or any(detail.get("reason") in ("API_KEY_INVALID", "API_KEY_EXPIRED", "API_KEY_SERVICE_BLOCKED")
                       for detail in details)
            ):
                cooldown = 3600
            if cooldown:
                logger.warning("route=%s model=%s slot=%d upstream_status=%d cooldown_s=%d",
                               route.path, model, idx + 1, response.status_code, cooldown)
                continue
            if response.status_code in {400, 404}:
                return fail(response.status_code, "UPSTREAM_REJECTED", "Gemini rejected the model or request parameters.")
            return fail(502, "UPSTREAM_FAILURE", "Gemini returned an upstream error.")
        except httpx.TimeoutException:
            return fail(504, "UPSTREAM_TIMEOUT", "Gemini timed out.")
        except httpx.HTTPError:
            return fail(502, "UPSTREAM_FAILURE", "Could not communicate with Gemini.")
        finally:
            if not handed_off:
                try:
                    if response is not None:
                        await close_response(response)
                finally:
                    queue.release(idx, cooldown)
            if config.env == "dev":
                logger.info("route=%s model=%s operation=%s slot=%d upstream_status=%s elapsed_ms=%.1f",
                            route.path, model, operation, idx + 1, upstream_status, (perf_counter() - started) * 1000)
    retry_after = max(1, math.ceil(queue.seconds_until_available()))
    if config.env == "dev":
        logger.info("route=%s model=%s operation=%s status=429 retry_after_s=%d", route.path, model, operation, retry_after)
    return fail(429, "PROXY_KEYS_UNAVAILABLE", "All keys for this model are busy or cooling down.", retry_after)


def router_for(
    route: Route, config: Config, authorize: Callable[..., Awaitable[None]], queues: dict[str, GeminiKeyQueue],
) -> APIRouter:
    router = APIRouter(dependencies=[Depends(authorize)], tags=[route.path])

    async def dispatch(request: Request, model: str | None, version: str, operation: str, payload: dict) -> Response:
        name = model_id(model) if model is not None else route.models[0]
        queue = queues.get(name)
        if queue is None:
            return error(404, "MODEL_NOT_CONFIGURED", "This model is not configured for the route.")
        if route.is_decision(name) != (operation == "decisions"):
            return error(400, "OPERATION_NOT_SUPPORTED", "Gemini Decision models require the Decisions API.")
        return await forward(request.app.state.http, config, route, queue, name, operation, payload, version=version)

    if route.embedding:
        @router.post(route.path)
        async def embed(request: Request, body: EmbeddingRequest) -> Response:
            if sum(value is not None for value in (body.text, body.texts, body.content)) != 1:
                return error(422, "INVALID_REQUEST", "Send exactly one of text, texts or content.")
            if body.texts is not None and any(not text for text in body.texts):
                return error(422, "INVALID_REQUEST", "Each item in texts must be non-empty.")
            options = body.model_dump(by_alias=True, exclude_none=True, include={"output_dimensionality", "task_type", "title"})
            if body.texts is not None:
                model = model_id(body.model) if body.model is not None else route.models[0]
                requests = [{"model": f"models/{model}", "content": text_content(text), **options} for text in body.texts]
                return await dispatch(request, model, "v1beta", "batchEmbedContents", {"requests": requests})
            content = body.content if body.content is not None else text_content(body.text)
            return await dispatch(request, body.model, "v1beta", "embedContent", {"content": content, **options})
    elif route.path == "/gemini/decision" and any(route.is_decision(model) for model in route.models):
        @router.post(route.path)
        @router.post(route.path + "/v1beta/decisions", include_in_schema=False)
        async def decide(request: Request, body: DecisionRequest) -> Response:
            return await dispatch(request, body.model, "v1beta", "decisions", body.model_dump(exclude_none=True))
    else:
        @router.post(route.path)
        async def generate(request: Request, body: GenerateRequest) -> Response:
            if (body.prompt is None) == (body.contents is None):
                return error(422, "INVALID_REQUEST", "Send exactly one of prompt or contents.")
            payload = body.model_dump(by_alias=True, exclude_none=True, exclude={"model", "prompt", "stream"})
            if body.prompt is not None:
                payload["contents"] = [{"role": "user", **text_content(body.prompt)}]
            if isinstance(body.system_instruction, str):
                payload["systemInstruction"] = text_content(body.system_instruction)
            generation = payload.get("generationConfig", {})
            if "responseSchema" in generation and "responseJsonSchema" in generation:
                return error(422, "INVALID_REQUEST", "Send only one response schema.")
            if "responseSchema" in generation or "responseJsonSchema" in generation:
                generation.setdefault("responseMimeType", "application/json")
            operation = "streamGenerateContent" if body.stream else "generateContent"
            return await dispatch(request, body.model, "v1beta", operation, payload)

    @router.post(route.path + "/{version}/models/{model}:{operation}", include_in_schema=False)
    async def native(request: Request, version: str, model: str, operation: str, body: dict) -> Response:
        operations = EMBED if route.embedding else GENERATE
        if version not in {"v1", "v1beta"} or operation not in operations:
            return error(404, "OPERATION_NOT_SUPPORTED", "This Gemini API operation is not supported.")
        if operation == "embedContent" and body.get("model", f"models/{model}") != f"models/{model}":
            return error(422, "INVALID_REQUEST", "The body must use the model in the request path.")
        if operation == "batchEmbedContents":
            entries = body.get("requests")
            if not isinstance(entries, list) or not entries or any(
                not isinstance(item, dict) or item.get("model", f"models/{model}") != f"models/{model}" for item in entries
            ):
                return error(422, "INVALID_REQUEST", "Batch items must use the model in the request path.")
        return await dispatch(request, model, version, operation, body)

    return router


def openai_router(
    config: Config, authorize: Callable[..., Awaitable[None]], queues: dict[str, dict[str, GeminiKeyQueue]],
) -> APIRouter:
    router = APIRouter(prefix="/v1", dependencies=[Depends(authorize)], tags=["OpenAI"])
    chat_models: dict[str, Route] = {}
    embedding_models: dict[str, Route] = {}
    signatures = ToolSignatures()
    for route in config.routes:
        models = embedding_models if route.embedding else chat_models
        for model in route.models:
            if not route.is_decision(model):
                models.setdefault(model, route)

    def model_object(name: str) -> dict:
        return {"id": name, "object": "model", "created": 0, "owned_by": "google"}

    @router.get("/models")
    async def list_models() -> dict:
        return {"object": "list", "data": [model_object(name) for name in chat_models | embedding_models]}

    @router.get("/models/{name}")
    async def retrieve_model(name: str):
        if name not in chat_models and name not in embedding_models:
            return openai_error(404, "MODEL_NOT_CONFIGURED", "This model is not configured.")
        return model_object(name)

    async def dispatch(request: Request, body: OpenAIRequest, operation: str) -> Response:
        chat = operation == "chat/completions"
        models = chat_models if chat else embedding_models
        name = model_id(body.model) if body.model is not None else next(iter(models), "")
        route = models.get(name)
        if route is None:
            return openai_error(404, "MODEL_NOT_CONFIGURED", "This model is not configured for this operation.")
        return await forward(
            request.app.state.http, config, route, queues[route.path][name], name, operation,
            body.model_dump(exclude_none=True), signatures=signatures if chat else None,
        )

    @router.post("/chat/completions")
    async def chat(request: Request, body: ChatRequest) -> Response:
        return await dispatch(request, body, "chat/completions")

    @router.post("/embeddings")
    async def embeddings(request: Request, body: EmbeddingsRequest) -> Response:
        if not body.input:
            return openai_error(400, "INVALID_REQUEST", "Send a text string or a non-empty array of strings.")
        return await dispatch(request, body, "embeddings")

    return router


def create_app(config: Config | None = None, *, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    config = config or load_config()
    queues = {route.path: {model: GeminiKeyQueue(route.keys, route.rpm) for model in route.models} for route in config.routes}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("LLM proxy env=%s host=%s port=%d model_routes=%d", config.env, config.host, config.port, len(config.routes))
        logger.info("OpenAI compatibility base_path=/v1")
        for route in config.routes:
            logger.info(
                "route=POST %s keys=%d models=%s default=%s rpm_per_key=%d rpd_per_project=%d",
                route.path, len(route.keys), ",".join(route.models), route.models[0], route.rpm, route.rpd,
            )
            if route.upstream_model:
                logger.info("route=%s model=%s upstream_model=%s", route.path, route.models[0], route.upstream_model)
        async with httpx.AsyncClient(timeout=config.timeout, transport=transport, follow_redirects=False, trust_env=False) as client:
            app.state.http = client
            yield

    app = FastAPI(
        title="Gemini Key Proxy", lifespan=lifespan,
        docs_url="/docs" if config.env == "dev" else None, redoc_url=None,
        openapi_url="/openapi.json" if config.env == "dev" else None,
    )

    async def authorize(
        bearer: HTTPAuthorizationCredentials | None = Depends(bearer_auth),
        sdk_token: str | None = Depends(sdk_auth),
    ) -> None:
        token = bearer.credentials if bearer is not None else sdk_token or ""
        if not compare_digest(token.encode(), config.token.encode()):
            raise InvalidToken

    @app.exception_handler(InvalidToken)
    async def unauthorized(request: Request, _exc: InvalidToken) -> Response:
        fail = openai_error if request.url.path.startswith("/v1/") else error
        return fail(401, "INVALID_PROXY_KEY", "A valid proxy key is required.")

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, _exc: RequestValidationError) -> Response:
        if request.url.path.startswith("/v1/"):
            return openai_error(400, "INVALID_REQUEST", "Request JSON is missing a required field or contains an invalid value.")
        return error(422, "INVALID_REQUEST", "Request JSON is missing a required field or contains an invalid value.")

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/routes", dependencies=[Depends(authorize)])
    async def routes() -> dict:
        return {"routes": [
            {"path": item.path, "models": item.models, "default_model": item.models[0], "key_count": len(item.keys),
             "rpm_per_project": item.rpm, "rpd_per_project": item.rpd}
            for item in config.routes
        ]}

    for route in config.routes:
        app.include_router(router_for(route, config, authorize, queues[route.path]))
    app.include_router(openai_router(config, authorize, queues))
    return app


if __name__ == "__main__":
    try:
        config = load_config()
    except ValueError as exc:
        raise SystemExit(f"LLM proxy configuration error: {exc}") from None
    uvicorn.run(create_app(config), host=config.host, port=config.port, access_log=False, workers=1)
