import os
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from app.services.llm import gemini as gemini_module
from app.services.llm.gemini import (
    GeminiClient,
    LLMError,
    LLMNotConfigured,
    LLMUnavailable,
    _daily_quota_cooldown,
    classify_error,
    retry_delay_seconds,
)
from app.services.llm.key_pool import GeminiKeyQueue, KeyPool
from tests.fakes import FakeApiError

RATE_LIMIT = FakeApiError(429, "429 RESOURCE_EXHAUSTED. Quota exceeded for metric")
BAD_KEY = FakeApiError(400, "400 INVALID_ARGUMENT. API key not valid. Please pass a valid API key. API_KEY_INVALID")
SERVER_ERROR = FakeApiError(500, "500 INTERNAL. Something broke")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeModel:
    """Thay ChatGoogleGenerativeAI: mỗi key có một kịch bản (lỗi hoặc trả lời)."""

    def __init__(self, key: str, script: dict[str, Exception | str], log: list[str]):
        self.key, self.script, self.log = key, script, log

    def invoke(self, messages):
        self.log.append(self.key)
        outcome = self.script[self.key]
        if isinstance(outcome, Exception):
            raise outcome
        return AIMessage(content=outcome)

    def stream(self, messages):
        # Hàm sinh: lỗi chỉ nổ ra khi lấy đoạn đầu tiên, giống SDK thật. `outcome` là chuỗi, lỗi,
        # hoặc danh sách đoạn (phần tử là Exception thì nổ giữa chừng).
        self.log.append(self.key)
        outcome = self.script[self.key]
        if isinstance(outcome, Exception):
            raise outcome
        for item in outcome if isinstance(outcome, list) else [outcome]:
            if isinstance(item, Exception):
                raise item
            yield AIMessageChunk(content=item)


def make_client(monkeypatch, keys, script, clock=None, cooldown=60, rpm=15):  # script: key -> chuỗi | lỗi | [đoạn, ...]
    log: list[str] = []
    client = GeminiClient(keys=keys, model="m", timeout=5, cooldown=cooldown, rpm=rpm)
    if clock is not None:
        client._pool = GeminiKeyQueue(keys, rpm=rpm, clock=clock)
    monkeypatch.setattr(client, "_client", lambda idx, key: FakeModel(key, script, log))
    return client, log


MESSAGES = [HumanMessage("xin chào")]


@pytest.mark.parametrize("model", ["gemini-3.5-flash-lite", "models/gemini-3.6-flash-001", "gemini-3.5-flash"])
def test_gemini_request_only_sets_temperature_for_supported_models(model):
    client = GeminiClient(keys=["test"], model=model, timeout=5, cooldown=60)
    sdk = client._client(0, "test")
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        request = sdk._prepare_request(MESSAGES)
    expected = 0.2 if model == "gemini-3.5-flash" else None
    assert request["config"].temperature == expected
    assert not any("fixed sampling defaults" in str(item.message) for item in captured)


def test_classify_error():
    assert classify_error(RATE_LIMIT) == "rate_limited"
    assert classify_error(FakeApiError(0, "You exceeded your current quota")) == "rate_limited"
    assert classify_error(BAD_KEY) == "invalid_key"
    assert classify_error(FakeApiError(403, "PERMISSION_DENIED")) == "invalid_key"
    assert classify_error(SERVER_ERROR) == "other"
    assert classify_error(ValueError("lỗi lạ")) == "other"


def test_classify_looks_through_wrapped_exceptions():
    try:
        try:
            raise RATE_LIMIT
        except FakeApiError as inner:
            raise RuntimeError("wrapped by langchain") from inner
    except RuntimeError as wrapped:
        assert classify_error(wrapped) == "rate_limited"


def test_retry_delay_parsing():
    assert retry_delay_seconds(FakeApiError(429, "Please retry in 34.5s."), default=60) == 35
    assert retry_delay_seconds(FakeApiError(429, "{'retryDelay': '12s'}"), default=60) == 13
    assert retry_delay_seconds(FakeApiError(429, "no hint here"), default=60) == 60
    assert retry_delay_seconds(FakeApiError(429, "GenerateRequestsPerDayPerProjectPerModel"), default=60) > 0
    assert retry_delay_seconds(FakeApiError(429, "GenerateRequestsPerMinutePerProjectPerModel"), default=60) == 60
    assert retry_delay_seconds(FakeApiError(429, "retryDelay: 90000s GenerateRequestsPerDay"), default=60) == 86400


def test_daily_quota_cooldown_waits_until_next_pacific_midnight():
    now = datetime(2026, 6, 1, 23, 30, tzinfo=ZoneInfo("America/Los_Angeles"))
    assert _daily_quota_cooldown(now) == 30 * 60


def test_not_configured_without_keys():
    client = GeminiClient(keys=[], model="m", timeout=5, cooldown=60)
    with pytest.raises(LLMNotConfigured):
        client.invoke(MESSAGES)


def test_distributes_requests_across_keys(monkeypatch):
    client, log = make_client(monkeypatch, ["k1", "k2"], {"k1": "ok1", "k2": "ok2"})
    assert client.invoke(MESSAGES).content == "ok1"
    assert client.invoke(MESSAGES).content == "ok2"
    assert log == ["k1", "k2"]


def test_rate_limited_key_is_skipped_and_next_success_moves_to_the_tail(monkeypatch):
    client, log = make_client(monkeypatch, ["k1", "k2", "k3"], {"k1": RATE_LIMIT, "k2": "ok2", "k3": "ok3"})
    assert client.invoke(MESSAGES).content == "ok2"
    assert log == ["k1", "k2"]
    log.clear()
    assert client.invoke(MESSAGES).content == "ok3"  # k1 đang nghỉ, k2 đã về cuối hàng
    assert log == ["k3"]


def test_skips_invalid_key(monkeypatch):
    client, log = make_client(monkeypatch, ["bad", "good"], {"bad": BAD_KEY, "good": "ok"})
    assert client.invoke(MESSAGES).content == "ok"
    assert log == ["bad", "good"]


def test_all_keys_exhausted_raises_with_retry_after(monkeypatch):
    longer_wait = FakeApiError(429, "Please retry in 75s.")
    client, log = make_client(monkeypatch, ["k1", "k2"], {"k1": longer_wait, "k2": RATE_LIMIT}, clock=Clock(), cooldown=45)
    with pytest.raises(LLMUnavailable) as info:
        client.invoke(MESSAGES)
    assert info.value.retry_after == 60
    assert log == ["k1", "k2"]

    log.clear()
    with pytest.raises(LLMUnavailable):  # đều đang nghỉ: không gọi Gemini nữa
        client.invoke(MESSAGES)
    assert log == []


def test_key_comes_back_after_cooldown(monkeypatch):
    clock = Clock()
    script: dict[str, Exception | str] = {"k1": RATE_LIMIT, "k2": "ok2"}
    client, log = make_client(monkeypatch, ["k1", "k2"], script, clock=clock, cooldown=60)
    assert client.invoke(MESSAGES).content == "ok2"

    script["k1"] = "ok1"  # k1 hết limit
    clock.now += 61
    log.clear()
    # k1 hết cooldown và được đưa vào cuối hàng, sau k2.
    script["k2"] = RATE_LIMIT
    assert client.invoke(MESSAGES).content == "ok1"
    assert log == ["k2", "k1"]


def test_late_success_does_not_cancel_cooldown():
    clock = Clock()
    pool = KeyPool(["k1", "k2"], clock=clock)
    pool.block(0, 60)
    pool.mark_ok(0)
    assert list(pool.candidates()) == [(1, "k2")]
    clock.now += 61
    assert len(list(pool.candidates())) == 2


def test_20_keys_share_300_requests_and_cool_down_without_sending_an_extra_request(monkeypatch):
    clock = Clock()
    keys = [f"key-{i}" for i in range(20)]
    client, log = make_client(monkeypatch, keys, dict.fromkeys(keys, "ok"), clock=clock)
    for _ in range(15):
        for i in range(20):
            if i % 2:
                assert collect(client) == "ok"
            else:
                assert client.invoke(MESSAGES).content == "ok"
    assert log == keys * 15

    clock.now += 59
    with pytest.raises(LLMUnavailable) as info:
        client.invoke(MESSAGES)
    assert info.value.retry_after == 1
    assert len(log) == 300

    clock.now += 1
    assert client.invoke(MESSAGES).content == "ok"
    assert log[-1] == keys[0]


def test_old_requests_drop_out_of_the_rolling_minute(monkeypatch):
    clock = Clock()
    client, log = make_client(monkeypatch, ["k1"], {"k1": "ok"}, clock=clock, rpm=2)
    client.invoke(MESSAGES)
    clock.now += 60
    client.invoke(MESSAGES)
    client.invoke(MESSAGES)
    assert log == ["k1", "k1", "k1"]
    with pytest.raises(LLMUnavailable):
        client.invoke(MESSAGES)


def test_concurrent_checkouts_never_lease_the_same_key():
    pool = GeminiKeyQueue([f"k{i}" for i in range(20)], rpm=15)
    checked_out = Barrier(21)

    def borrow():
        key = pool.take()
        try:
            checked_out.wait(timeout=5)
            return key
        finally:
            if key is not None:
                pool.release(key[0])

    with ThreadPoolExecutor(max_workers=21) as workers:
        leases = list(workers.map(lambda _: borrow(), range(21)))
    assert leases.count(None) == 1
    assert len(set(leases) - {None}) == 20


def test_cooldown_deadlines_are_independent_and_ready_keys_join_the_tail():
    clock = Clock()
    pool = GeminiKeyQueue(["a", "b", "c"], rpm=15, clock=clock)
    assert pool.take() == (0, "a")
    assert pool.take() == (1, "b")
    pool.release(0, cooldown=90)
    pool.release(1, cooldown=60)
    clock.now += 60
    assert pool.take() == (2, "c")
    assert pool.take() == (1, "b")
    assert pool.take() is None
    assert pool.seconds_until_available() == 0  # một request đang chạy có thể kết thúc trước cooldown
    pool.release(2, cooldown=60)
    pool.release(1, cooldown=60)
    assert pool.seconds_until_available() == 30
    clock.now += 30
    assert pool.take() == (0, "a")


def test_non_key_errors_do_not_burn_other_keys(monkeypatch):
    client, log = make_client(monkeypatch, ["k1", "k2"], {"k1": SERVER_ERROR, "k2": "ok2"})
    with pytest.raises(LLMError):
        client.invoke(MESSAGES)
    assert log == ["k1"]  # không thử k2 vì lỗi này không phải do key


def test_empty_and_duplicate_keys_are_ignored(monkeypatch, tmp_path):
    from app.core.config import settings

    monkeypatch.chdir(tmp_path)
    # Xoá sạch mọi ô key (kể cả các ô 5-9 mà .env của máy có thể đã điền) rồi mới đặt giá trị thử.
    monkeypatch.setattr(settings, "gemini_api_key", "")
    for i in range(1, 10):
        monkeypatch.setattr(settings, f"gemini_api_key_{i}", "")
    monkeypatch.setattr(settings, "gemini_api_key_1", "A")
    monkeypatch.setattr(settings, "gemini_api_key_3", "A")
    monkeypatch.setattr(settings, "gemini_api_key_4", " B ")
    assert settings.gemini_api_keys == ["A", "B"]


def test_api_keys_beyond_nine_are_loaded_in_numeric_order(monkeypatch, tmp_path):
    from app.core.config import Settings

    for name in list(os.environ):
        if name.upper().startswith("GEMINI_API_KEY_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GEMINI_API_KEY_10=K10\nGEMINI_API_KEY_2=K2\nGEMINI_API_KEY_100=K100\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GEMINI_API_KEY_10", "OVERRIDE")

    configured = Settings()

    assert configured.gemini_api_keys == ["K2", "OVERRIDE", "K100"]


def test_module_exposes_logger_without_leaking_keys():
    assert gemini_module.logger.name == "app.llm"


def test_startup_reports_the_actual_queue_size_without_key_values(monkeypatch, caplog):
    keys = ["dummy-key-one", "dummy-key-one", "dummy-key-two"]
    monkeypatch.setattr(type(gemini_module.settings), "gemini_api_keys", property(lambda _: keys))
    with caplog.at_level("INFO", logger="app.llm"):
        GeminiClient.from_settings()
    assert caplog.messages == ["Gemini key queue initialized | available=2"]


def collect(client) -> str:
    return "".join(chunk.content for chunk in client.stream(MESSAGES))


def test_stream_rotates_when_first_chunk_is_rate_limited(monkeypatch):
    client, log = make_client(monkeypatch, ["k1", "k2"], {"k1": RATE_LIMIT, "k2": ["xin ", "chào"]})
    assert collect(client) == "xin chào"
    assert log == ["k1", "k2"]
    log.clear()
    assert collect(client) == "xin chào"
    assert log == ["k2"]  # k1 đang nghỉ


def test_active_stream_keeps_the_key_until_closed(monkeypatch):
    client, log = make_client(monkeypatch, ["k1"], {"k1": "ok"}, clock=Clock())
    stream = client.stream(MESSAGES)
    assert next(stream).content == "ok"
    with pytest.raises(LLMUnavailable) as info:
        client.invoke(MESSAGES)
    assert info.value.retry_after == 1
    assert log == ["k1"]
    stream.close()
    assert client.invoke(MESSAGES).content == "ok"


def test_stream_skips_invalid_key(monkeypatch):
    client, log = make_client(monkeypatch, ["bad", "good"], {"bad": BAD_KEY, "good": ["ok"]})
    assert collect(client) == "ok"
    assert log == ["bad", "good"]


def test_stream_all_keys_exhausted(monkeypatch):
    client, _ = make_client(monkeypatch, ["k1", "k2"], {"k1": RATE_LIMIT, "k2": RATE_LIMIT})
    with pytest.raises(LLMUnavailable):
        collect(client)


def test_stream_non_key_error_does_not_rotate(monkeypatch):
    client, log = make_client(monkeypatch, ["k1", "k2"], {"k1": SERVER_ERROR, "k2": ["ok"]})
    with pytest.raises(LLMError):
        collect(client)
    assert log == ["k1"]


def test_stream_error_after_first_chunk_cannot_rotate_but_blocks_exhausted_key(monkeypatch):
    client, log = make_client(monkeypatch, ["k1", "k2"], {"k1": ["một ", RATE_LIMIT], "k2": ["hai"]})
    got = []
    with pytest.raises(LLMError):
        for chunk in client.stream(MESSAGES):
            got.append(chunk.content)
    assert got == ["một "]  # đã lỡ gửi một phần nên không đổi key giữa chừng được
    log.clear()
    assert collect(client) == "hai"  # nhưng lần sau k1 đã bị cho nghỉ
    assert log == ["k2"]


def test_stream_not_configured():
    client = GeminiClient(keys=[], model="m", timeout=5, cooldown=60)
    with pytest.raises(LLMNotConfigured):
        collect(client)
