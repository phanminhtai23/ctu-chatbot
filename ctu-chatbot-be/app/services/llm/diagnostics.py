"""Development-only timings for Gemini HTTP requests in a chat turn."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter

import httpx

logger = logging.getLogger("app.llm")


@dataclass(slots=True)
class LLMTurn:
    id: str
    calls: int = 0


@dataclass(frozen=True, slots=True)
class LLMStep:
    turn: LLMTurn
    name: str
    round_number: int | None


current_step: ContextVar[LLMStep | None] = ContextVar("llm_step", default=None)


@contextmanager
def llm_step(turn: LLMTurn | None, name: str, *, round_number: int | None = None) -> Iterator[None]:
    if turn is None:
        yield
        return
    token = current_step.set(LLMStep(turn, name, round_number))
    try:
        yield
    finally:
        current_step.reset(token)


def current_turn() -> LLMTurn | None:
    step = current_step.get()
    return step.turn if step is not None else None


@dataclass(slots=True)
class _Request:
    call: int
    started: float
    status_code: int | None = None
    duration: float = 0.0


class _TimedStream(httpx.SyncByteStream):
    def __init__(self, stream: httpx.SyncByteStream, request: _Request):
        self._stream = stream
        self._request = request

    def __iter__(self) -> Iterator[bytes]:
        chunks = iter(self._stream)
        while True:
            started = perf_counter()
            try:
                chunk = next(chunks)
            except StopIteration:
                return
            finally:
                self._request.duration += perf_counter() - started
            # The SDK may run a tool or yield to the browser before the next read.
            yield chunk

    def close(self) -> None:
        self._stream.close()


def _failure_status(error: BaseException | None) -> str:
    if isinstance(error, GeneratorExit):
        return "cancelled"
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, (httpx.TimeoutException, TimeoutError)):
            return "timeout"
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return "error"


class GeminiRequestTiming:
    """Observe HTTP I/O from the backend to the Gemini proxy."""

    def __init__(self, step: LLMStep, mode: str):
        self._step = step
        self._mode = mode
        self._afc_round = 0
        self._request: _Request | None = None

    def start(self) -> None:
        self.finish()
        self._step.turn.calls += 1
        self._afc_round += 1
        self._request = _Request(self._step.turn.calls, perf_counter())

    def response(self, response: httpx.Response) -> None:
        request = self._request
        if request is None:
            return
        request.status_code = response.status_code
        request.duration = perf_counter() - request.started
        if not response.is_closed and isinstance(response.stream, httpx.SyncByteStream):
            response.stream = _TimedStream(response.stream, request)

    def finish(self, error: BaseException | None = None) -> None:
        request = self._request
        if request is None:
            return
        self._request = None
        status: int | str | None = request.status_code
        if status is None:
            request.duration = perf_counter() - request.started
        if status is None or (status < 400 and error is not None):
            status = _failure_status(error)

        round_number = self._afc_round if self._mode == "afc" else self._step.round_number
        round_field = f" round={round_number}" if round_number is not None else ""
        logger.info(
            "turn=%s call=%d step=%s mode=%s%s duration_s=%.3f status=%s",
            self._step.turn.id, request.call, self._step.name, self._mode, round_field, request.duration, status,
        )
