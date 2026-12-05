"""Exercise the installed Google SDK's native Chat AFC loop over mocked HTTP."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.core.config import settings
from app.services.chat import route_catalog, tooling
from app.services.chat.graph import build_chat_graph
from app.services.chat.tooling import stream_with_tools
from app.services.llm import diagnostics, gemini as gemini_module
from app.services.llm.diagnostics import LLMTurn, llm_step
from app.services.llm.gemini import GeminiClient, LLMError, LLMUnavailable
from app.services.tools import agent_tools
from app.services.tools.calculator import calculate
from app.services.tools.web_search import WebResult, WebSearchSession


def model_reply(part):
    data = {"candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}]}
    return httpx.Response(200, content=f"data: {json.dumps(data)}\n\n", headers={"Content-Type": "text/event-stream"})


def fake_client(monkeypatch, replies):
    calls = []
    constructor = gemini_module.ChatGoogleGenerativeAI

    def respond(request):
        calls.append((request.headers["x-goog-api-key"], json.loads(request.content)))
        assert request.url.host == "proxy.test"
        assert request.url.path.startswith("/gemini/v1beta/models/")
        assert request.url.path.endswith(":streamGenerateContent")
        reply = next(responses)
        return reply(request) if callable(reply) else reply

    responses = iter(replies)

    def build(**kwargs):
        kwargs["client_args"]["transport"] = httpx.MockTransport(respond)
        return constructor(**kwargs)

    monkeypatch.setattr(gemini_module, "ChatGoogleGenerativeAI", build)
    return GeminiClient("test-proxy-token", "gemini-3.5-flash-lite", 5, "http://proxy.test/gemini"), calls


def answer(client, **kwargs):
    messages = [SystemMessage("Trả lời theo kết quả công cụ."), HumanMessage("Xin chào"), AIMessage("Chào bạn"), HumanMessage("Giúp mình với")]
    return "".join(chunk.content for chunk in stream_with_tools(client, messages, **kwargs))


def test_sdk_runs_calculator_then_sends_its_result_and_counts_both_requests(monkeypatch, caplog):
    monkeypatch.setattr(settings, "env", "dev")
    caplog.set_level(logging.INFO, logger="app.chat")
    client, calls = fake_client(monkeypatch, [
        model_reply({"functionCall": {"name": "calculate", "args": {"expression": "533.8/148"}}}),
        model_reply({"text": "Điểm tối đa là 3,61."}),
    ])
    log = []
    assert answer(client, tool_log=log) == "Điểm tối đa là 3,61."
    assert len(calls) == 2 and [entry["name"] for entry in log] == ["calculate"]
    assert caplog.text.count("Thời gian chạy công cụ: tool=calculate duration_ms=") == 1
    assert len(calls[0][1]["contents"]) == 3  # giữ lịch sử và lượt mới nhất
    assert "3,6068" in calls[1][1]["contents"][-1]["parts"][0]["functionResponse"]["response"]["result"]
    assert all(token == "test-proxy-token" for token, _ in calls)
    assert "Direct use of automatic function calling" not in caplog.text


def test_sdk_keeps_the_web_tool_name_and_citation_session(monkeypatch):
    class Searcher:
        def search(self, query):
            assert query == "CTU"
            return [WebResult("Trang CTU", "https://www.ctu.edu.vn/", "Thông tin của trường")]

    session = WebSearchSession(Searcher())
    client, calls = fake_client(monkeypatch, [
        model_reply({"functionCall": {"name": "web_search", "args": {"query": "CTU"}}}),
        model_reply({"text": "Xem thông báo [1]."}),
    ])
    text = answer(client, tools=[session.as_tool()])
    assert text == "Xem thông báo [1]."
    assert calls[0][1]["tools"][0]["functionDeclarations"][0]["name"] == "web_search"
    assert session.sources_for(text) == [{"title": "Trang CTU", "url": "https://www.ctu.edu.vn/", "n": 1}]


def test_repeated_tool_call_finishes_without_another_tool_enabled_request(monkeypatch, caplog):
    monkeypatch.setattr(settings, "env", "dev")
    caplog.set_level(logging.INFO, logger="app.llm")
    tool = {"functionCall": {"name": "calculate", "args": {"expression": "1+1"}}}
    client, calls = fake_client(monkeypatch, [model_reply(tool), model_reply(tool), model_reply({"text": "Kết quả là 2."})])
    log = []
    with llm_step(LLMTurn("repeated"), "tra_loi"):
        assert answer(client, tool_log=log) == "Kết quả là 2."
    assert len(calls) == 3 and len(log) == 1
    assert "tools" not in calls[-1][1]
    assert llm_log_fields(caplog) == [
        ("repeated", "1", "tra_loi", "afc", "1", "200"),
        ("repeated", "2", "tra_loi", "afc", "2", "200"),
        ("repeated", "3", "tong_hop_tool", "direct", None, "200"),
    ]


def test_afc_preserves_inline_attachment(monkeypatch):
    client, calls = fake_client(monkeypatch, [model_reply({"text": "Đã đọc."}), model_reply({"text": "Đã đọc."})])
    message = HumanMessage(content=[
        {"type": "text", "text": "Đọc tệp"},
        {"type": "file", "base64": "JVBERg==", "mime_type": "application/pdf"},
    ])
    assert "".join(chunk.content for chunk in client.stream([message])) == "Đã đọc."
    assert "".join(chunk.content for chunk in stream_with_tools(client, [message])) == "Đã đọc."
    plain, afc = [body["contents"][-1]["parts"][-1]["inlineData"] for _, body in calls]
    assert afc == plain == {"data": "JVBERg==", "mime_type": "application/pdf"}


def test_429_before_first_chunk_exposes_proxy_retry_delay(monkeypatch):
    rate_limit = httpx.Response(429, headers={"Retry-After": "42"},
                                json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}})
    client, calls = fake_client(monkeypatch, [rate_limit])
    with pytest.raises(LLMUnavailable) as exc:
        answer(client)
    assert exc.value.retry_after == 42 and len(calls) == 1


def test_429_after_tool_uses_saved_result_without_running_tool_again(monkeypatch, caplog):
    monkeypatch.setattr(settings, "env", "dev")
    caplog.set_level(logging.INFO, logger="app.llm")
    tool = {"functionCall": {"name": "calculate", "args": {"expression": "1+1"}}}
    rate_limit = httpx.Response(429, json={"error": {"code": 429, "message": "Please retry in 60s", "status": "RESOURCE_EXHAUSTED"}})
    client, calls = fake_client(monkeypatch, [model_reply(tool), rate_limit, model_reply({"text": "Kết quả là 2."})])
    log = []
    with llm_step(LLMTurn("rotate"), "tra_loi"):
        assert answer(client, tool_log=log) == "Kết quả là 2."
    assert len(calls) == 3
    assert "tools" not in calls[-1][1] and len(log) == 1
    assert llm_log_fields(caplog) == [
        ("rotate", "1", "tra_loi", "afc", "1", "200"),
        ("rotate", "2", "tra_loi", "afc", "2", "429"),
        ("rotate", "3", "tong_hop_tool", "direct", None, "200"),
    ]


def llm_log_fields(caplog):
    rows = (r.getMessage().split() for r in caplog.records if r.name == "app.llm" and r.getMessage().startswith("turn="))
    fields = (dict(part.split("=", 1) for part in row) for row in rows)
    return [tuple(row.get(key) for key in ("turn", "call", "step", "mode", "round", "status")) for row in fields]


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def timed_reply(part, clock):
    reply = model_reply(part)

    class DelayedBody(httpx.SyncByteStream):
        def __iter__(self):
            clock.now += 0.2
            yield reply.content
            clock.now += 0.1

    def send(_request):
        clock.now += 0.1
        return httpx.Response(200, headers=reply.headers, stream=DelayedBody())

    return send


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_graph_logs_each_gemini_request_and_excludes_tool_time(monkeypatch, caplog, env):
    monkeypatch.setattr(settings, "env", env)
    monkeypatch.setattr(route_catalog, "load_config", lambda: route_catalog.DEFAULT_CONFIG)
    caplog.set_level(logging.INFO, logger="app")
    clock = Clock()
    monkeypatch.setattr(diagnostics, "perf_counter", clock)
    monkeypatch.setattr(tooling, "perf_counter", clock)
    original_calculate = agent_tools.CALCULATE_TOOL.func

    def slow_calculate(expression: str, purpose: str = "") -> str:
        clock.now += 5
        return original_calculate(expression)

    monkeypatch.setattr(agent_tools.CALCULATE_TOOL, "func", slow_calculate)

    class Retriever:
        def retrieve(self, question, **kwargs):
            return []

    replies = [
        {"text": "in_scope"},
        {"functionCall": {"name": "calculate", "args": {"expression": "1+1", "purpose": "Cộng thử"}}},
        {"text": "Kết quả là 2."},
    ]
    client, calls = fake_client(monkeypatch, [timed_reply(part, clock) for part in replies])
    graph = build_chat_graph(client, InMemorySaver(), Retriever())
    question = HumanMessage("Môn Toán 3 tín chỉ điểm A, môn Lý 2 tín chỉ điểm B, tính điểm trung bình.", id="gpa-question")
    result = graph.invoke({"messages": [question]}, {"configurable": {"thread_id": "gpa-chat"}})
    assert result["messages"][-1].content == "Kết quả là 2."
    assert len(calls) == 3
    thinking = calls[1][1]["generationConfig"]["thinkingConfig"]
    assert thinking.get("includeThoughts", thinking.get("include_thoughts")) is True  # xin tóm tắt suy nghĩ để hiện trên timeline
    trace = result["messages"][-1].additional_kwargs["trace"]
    assert [(s["kind"], s["label"]) for s in trace] == [
        ("analyze", "Phân tích câu hỏi"), ("knowledge", "Tra kiến thức bổ sung"), ("tool", "Cộng thử"), ("answer", "Viết câu trả lời"),
    ]
    if env == "dev":
        assert llm_log_fields(caplog) == [
            ("gpa-question", "1", "phan_loai", "direct", None, "200"),
            ("gpa-question", "2", "tra_loi", "afc", "1", "200"),
            ("gpa-question", "3", "tra_loi", "afc", "2", "200"),
        ]
        assert caplog.text.count("duration_s=0.400") == 3
        assert "tool=calculate duration_ms=5000.000 turn=gpa-question after_call=2" in caplog.text
        assert "tuyến=agent" in caplog.text and "turn=gpa-question" in caplog.text
        assert 'Bước suy luận: tool=calculate args={"expression": "1+1"}' in caplog.text  # dev: ghi đủ tham số từng bước
        assert "test-proxy-token" not in caplog.text and question.content not in caplog.text
    else:
        assert llm_log_fields(caplog) == []
        assert "duration_ms=" not in caplog.text and "turn=gpa-question" not in caplog.text


@pytest.mark.parametrize("failure, status", [(httpx.ConnectTimeout, "timeout"), (httpx.ConnectError, "error")])
def test_failed_request_before_headers_is_logged_once(monkeypatch, caplog, failure, status):
    monkeypatch.setattr(settings, "env", "dev")
    caplog.set_level(logging.INFO, logger="app.llm")
    clock = Clock()
    monkeypatch.setattr(diagnostics, "perf_counter", clock)

    def fail(request):
        clock.now += 1.5
        raise failure("Connection failed", request=request)

    client, calls = fake_client(monkeypatch, [fail])
    with llm_step(LLMTurn("failed"), "tra_loi"), pytest.raises(LLMError):
        list(client.stream([HumanMessage("Xin chào")]))
    assert len(calls) == 1
    assert llm_log_fields(caplog) == [("failed", "1", "tra_loi", "direct", None, status)]
    assert "duration_s=1.500" in caplog.text


def test_cancelled_stream_excludes_time_between_reads(monkeypatch, caplog):
    monkeypatch.setattr(settings, "env", "dev")
    caplog.set_level(logging.INFO, logger="app.llm")
    clock = Clock()
    monkeypatch.setattr(diagnostics, "perf_counter", clock)
    client, calls = fake_client(monkeypatch, [timed_reply({"text": "Phần đầu"}, clock)])
    with llm_step(LLMTurn("closed"), "tra_loi"):
        stream = client.stream([HumanMessage("Xin chào")])
        assert next(stream).content == "Phần đầu"
        clock.now += 5
        stream.close()
    assert len(calls) == 1
    assert llm_log_fields(caplog) == [("closed", "1", "tra_loi", "direct", None, "cancelled")]
    assert "duration_s=0.300" in caplog.text


def test_concurrent_quick_routes_keep_request_logs_in_their_own_turn(monkeypatch, caplog):
    monkeypatch.setattr(settings, "env", "dev")
    monkeypatch.setattr(route_catalog, "load_config", lambda: route_catalog.DEFAULT_CONFIG)
    caplog.set_level(logging.INFO, logger="app.llm")
    barrier = Barrier(2, timeout=5)

    def respond(_request):
        barrier.wait()
        return model_reply({"text": "Quy định học vụ."})

    class Retriever:
        def retrieve(self, question, **kwargs):
            return []

    client, calls = fake_client(monkeypatch, [respond, respond, respond, respond])
    graph = build_chat_graph(client, InMemorySaver(), Retriever())

    def run(turn):
        question = HumanMessage("Điều 24 quy định gì?", id=turn)
        return graph.invoke({"messages": [question]}, {"configurable": {"thread_id": turn}})

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(run, ("turn-a", "turn-b")))
    assert [result["messages"][-1].content for result in results] == ["Quy định học vụ."] * 2
    assert len(calls) == 4
    assert sorted(llm_log_fields(caplog)) == [
        ("turn-a", "1", "phan_loai", "direct", None, "200"),
        ("turn-a", "2", "tra_loi", "afc", "1", "200"),
        ("turn-b", "1", "phan_loai", "direct", None, "200"),
        ("turn-b", "2", "tra_loi", "afc", "1", "200"),
    ]
