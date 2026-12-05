import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from contextvars import ContextVar
from functools import cached_property

import httpx
from google.genai import types
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_google_genai import ChatGoogleGenerativeAI

from app.core.config import settings
from app.services.llm.diagnostics import GeminiRequestTiming, current_step
from app.services.llm.proxy import proxy_error, proxy_url

FIXED_SAMPLING_MODELS = {"gemini-3.5-flash-lite", "gemini-3.6-flash"}
DISABLE_AFC = {"disable": True}
_request_context: ContextVar[tuple[GeminiRequestTiming | None, Callable[[], None] | None] | None] = ContextVar(
    "proxy_llm_request", default=None,
)


class LLMNotConfigured(Exception):
    """The LLM proxy credentials are missing."""


class LLMUnavailable(Exception):
    """The proxy has no available key for this model."""

    def __init__(self, retry_after: int):
        super().__init__("No LLM proxy key is available for this model")
        self.retry_after = retry_after


class LLMError(Exception):
    """The LLM proxy request failed."""


class _AFCNoProgress(Exception):
    """Stop the SDK before it resends a tool result already in the conversation."""


def _request_hook(request: httpx.Request) -> None:
    context = _request_context.get()
    if context is None or request.method != "POST":
        return
    timing, before_request = context
    if before_request is not None and request.url.path.endswith(":streamGenerateContent"):
        before_request()
    if timing is not None:
        timing.start()
        request.extensions["ctu_gemini_timing"] = timing


def _response_hook(response: httpx.Response) -> None:
    timing = response.request.extensions.pop("ctu_gemini_timing", None)
    if timing is not None:
        timing.response(response)


@contextmanager
def _trace_requests(mode: str, before_request: Callable[[], None] | None = None):
    step = current_step.get() if settings.env == "dev" else None
    timing = GeminiRequestTiming(step, mode) if step is not None else None

    def call(operation):
        # Iterators may be resumed on another thread, so bind the hooks only for each SDK call.
        token = _request_context.set((timing, before_request))
        try:
            return operation()
        finally:
            _request_context.reset(token)

    try:
        yield call
    except _AFCNoProgress:
        raise
    except BaseException as exc:
        if timing is not None:
            timing.finish(exc)
        raise
    finally:
        if timing is not None:
            timing.finish()


def _translate_error(exc: Exception) -> Exception:
    status, delay = proxy_error(exc)
    if status == 429:
        return LLMUnavailable(retry_after=delay or 60)
    if status == 401:
        return LLMNotConfigured("The LLM proxy rejected PROXY_LLM_KEY")
    return LLMError(f"Gemini proxy request failed (HTTP {status})" if status else "Gemini proxy request failed")


class DecisionClient:
    def __init__(self, token: str, model: str, timeout: float):
        self._token = token
        self._model = model
        self._timeout = timeout
        self._url = proxy_url("gemini/decision")

    def choose(self, text: str, instructions: str, criteria: dict[str, str]) -> str:
        if not self._token:
            raise LLMNotConfigured("Set PROXY_LLM_KEY to connect to the LLM proxy")
        payload = {
            "model": self._model,
            "input": text,
            "questions": {"route": {"type": "choice", "instructions": instructions, "criteria": criteria}},
        }
        try:
            with httpx.Client(timeout=self._timeout, event_hooks={"request": [_request_hook], "response": [_response_hook]}) as http:
                with _trace_requests("direct") as call:
                    response = call(lambda: http.post(
                        self._url, json=payload, headers={"Authorization": f"Bearer {self._token}"},
                    ))
                    response.raise_for_status()
            choice = response.json()["answers"]["route"]["choice"]
        except httpx.HTTPStatusError as exc:
            raise LLMError(f"Gemini Decisions proxy request failed (HTTP {exc.response.status_code})") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise LLMError("Gemini Decisions proxy request failed") from None
        if not isinstance(choice, str) or choice not in criteria:
            raise LLMError("Gemini Decisions proxy returned an invalid choice")
        return choice


class GeminiClient:
    """Send LangChain messages through the independent Gemini proxy."""

    supports_tools = True

    def __init__(self, token: str, model: str, timeout: float, base_url: str, *, temperature: float | None = 0.2):
        self._token = token
        self._model = model
        self._timeout = timeout
        self._base_url = base_url
        self._temperature = temperature

    @classmethod
    def from_settings(cls) -> "GeminiClient":
        return cls(settings.proxy_llm_key, settings.llm_model, settings.llm_timeout_seconds, proxy_url("gemini"))

    @classmethod
    def for_decisions(cls) -> "GeminiClient | DecisionClient | None":
        if not settings.decision_model:
            return None
        if settings.decision_model.removeprefix("models/") == "gemini-decision-1":
            return DecisionClient(settings.proxy_llm_key, settings.decision_model, settings.decision_timeout_seconds)
        return cls(
            settings.proxy_llm_key, settings.decision_model, settings.decision_timeout_seconds,
            proxy_url("gemini/decision"), temperature=None,
        )

    @cached_property
    def _client(self) -> ChatGoogleGenerativeAI:
        if not self._token:
            raise LLMNotConfigured("Set PROXY_LLM_KEY to connect to the LLM proxy")
        name = re.sub(r"-\d{3}$", "", self._model.lower().removeprefix("models/"))
        temperature = None if name in FIXED_SAMPLING_MODELS else self._temperature
        return ChatGoogleGenerativeAI(
            model=self._model, google_api_key=self._token, base_url=self._base_url,
            vertexai=False, api_version="v1beta", timeout=self._timeout, max_retries=0,
            client_args={"event_hooks": {"request": [_request_hook], "response": [_response_hook]}},
            temperature=temperature,
        )

    def stream_afc(
        self,
        messages: Sequence[BaseMessage],
        functions: Sequence[Callable[..., str]],
        max_remote_calls: int,
        result_count: Callable[[], int],
    ) -> Iterator[AIMessageChunk]:
        client = self._client
        request = client._prepare_request(list(messages))
        contents = request["contents"]
        config = request["config"]
        config.tools = list(functions)
        config.automatic_function_calling = types.AutomaticFunctionCallingConfig(maximum_remote_calls=max_remote_calls)
        if settings.llm_include_thoughts:
            # Tóm tắt suy nghĩ (part.thought) được trả riêng, không lẫn vào câu trả lời.
            thinking = config.thinking_config or types.ThinkingConfig()
            thinking.include_thoughts = True
            config.thinking_config = thinking
        config.http_options = types.HttpOptions(timeout=int(self._timeout * 1000),
                                                retry_options=types.HttpRetryOptions(attempts=1))
        chat = client.client.chats.create(model=request["model"], history=contents[:-1], config=config)
        previous_count = None

        def before_request() -> None:
            nonlocal previous_count
            count = result_count()
            if count == previous_count:
                raise _AFCNoProgress
            previous_count = count

        try:
            with _trace_requests("afc", before_request) as call:
                with closing(call(lambda: chat.send_message_stream(contents[-1].parts))) as chunks:
                    for chunk in iter(lambda: call(lambda: next(chunks, None)), None):
                        content = chunk.candidates[0].content if chunk.candidates else None
                        if content:
                            thought = "".join(part.text for part in content.parts or [] if part.text and part.thought)
                            if thought:
                                yield AIMessageChunk(content="", additional_kwargs={"thought": thought})
                            text = "".join(part.text for part in content.parts or [] if part.text and not part.thought)
                            if text:
                                yield AIMessageChunk(content=text)
        except _AFCNoProgress:
            return
        except Exception as exc:
            raise _translate_error(exc) from exc

    def stream(self, messages: Sequence[BaseMessage], tools: Sequence | None = None) -> Iterator[AIMessageChunk]:
        model = self._client
        if tools:
            model = model.bind_tools(list(tools))
        try:
            with _trace_requests("manual" if tools else "direct") as call:
                with closing(call(lambda: model.stream(list(messages), automatic_function_calling=DISABLE_AFC))) as chunks:
                    yield from iter(lambda: call(lambda: next(chunks, None)), None)
        except Exception as exc:
            raise _translate_error(exc) from exc

    def invoke(self, messages: Sequence[BaseMessage]) -> AIMessage:
        model = self._client
        try:
            with _trace_requests("direct") as call:
                reply = call(lambda: model.invoke(list(messages), automatic_function_calling=DISABLE_AFC))
        except Exception as exc:
            raise _translate_error(exc) from exc
        if not isinstance(reply, AIMessage):
            raise LLMError(f"Unexpected reply type {type(reply).__name__}")
        return reply
