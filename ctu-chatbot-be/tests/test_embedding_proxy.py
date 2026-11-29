import json

import httpx
import pytest
from google import genai
from google.genai import types

from app.services.rag import embeddings
from app.services.rag.embeddings import EmbeddingError, GeminiEmbedder


def make(handler):
    client = genai.Client(
        vertexai=False, api_key="test-token",
        http_options=types.HttpOptions(
            base_url="http://proxy.test/gemini/embedding", api_version="v1beta",
            client_args={"transport": httpx.MockTransport(handler)},
        ),
    )
    return GeminiEmbedder(client, "models/gemini-embedding-2", 2)


def test_documents_are_batched_and_keep_order():
    batches = []

    def handle(request):
        assert request.url.path == "/gemini/embedding/v1beta/models/gemini-embedding-2:batchEmbedContents"
        assert request.headers["x-goog-api-key"] == "test-token"
        requests = json.loads(request.content)["requests"]
        batches.append([entry["content"]["parts"][0]["text"] for entry in requests])
        assert all(entry["outputDimensionality"] == 2 for entry in requests)
        return httpx.Response(200, json={"embeddings": [{"values": [3, 4]} for _ in requests]})

    vectors = make(handle).embed_documents([f"đoạn {i}" for i in range(40)])
    assert vectors == [[0.6, 0.8]] * 40
    assert list(map(len, batches)) == [16, 16, 8]
    assert batches[0][0] == "title: none | text: đoạn 0"
    assert batches[-1][-1] == "title: none | text: đoạn 39"


def test_query_retries_short_proxy_cooldown(monkeypatch):
    responses = iter([
        httpx.Response(429, headers={"Retry-After": "2"}, json={"error": {"code": 429}}),
        httpx.Response(200, json={"embeddings": [{"values": [3, 4]}]}),
    ])
    sleeps = []
    monkeypatch.setattr(embeddings.time, "sleep", sleeps.append)

    def handle(request):
        item, = json.loads(request.content)["requests"]
        assert item["content"]["parts"][0]["text"] == "task: question answering | query: CTU"
        return next(responses)

    assert make(handle).embed_query("CTU") == [0.6, 0.8]
    assert sleeps == [2]


def test_rejects_response_missing_vectors():
    embedder = make(lambda _request: httpx.Response(200, json={"embeddings": []}))
    with pytest.raises(EmbeddingError, match="thiếu vector"):
        embedder.embed_query("CTU")
