# OpenAI-compatible Gateway cho Gemini

Proxy HTTP độc lập cho Gemini. Ứng dụng gửi yêu cầu bằng một `PROXY_LLM_KEY` dùng chung. Proxy chọn key Gemini theo vòng quay FIFO, với hàng đợi riêng cho từng model trên mỗi route. Có thể gọi bằng OpenAI SDK qua `/v1` hoặc Google Gen AI SDK qua `/gemini`.

## Chạy local

Cần Python 3.10 trở lên. Mở PowerShell tại thư mục `ctu-chatbot/api-key-round-robin`. Tạo `.env` từ [`.env.example`](.env.example) nếu chưa có, rồi điền cấu hình.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe server.py
```

Server mặc định chạy tại `http://127.0.0.1:8001`. `GET /health` trả `{"status":"ok"}` khi tiến trình sẵn sàng. `GET /routes` cần xác thực và trả danh sách model, model mặc định, số key và mức quota đã cấu hình trên mỗi route.

| Biến trong `.env` của proxy | Ý nghĩa |
| --- | --- |
| `ENV` | `dev` bật Swagger UI tại `/docs` và log mỗi lần gọi Google. `prod` giữ log khởi động và cảnh báo theo slot key. |
| `HOST`, `PORT` | Host và cổng lắng nghe. Khi để trống, proxy dùng `127.0.0.1:8001` ở cả dev và prod. |
| `PROXY_LLM_KEY` | Token bí mật dùng chung cho mọi route. Bắt buộc có ở cả hai môi trường. |
| `GEMINI_API_KEY`, `GEMINI_API_KEY_N` | Key cho `/gemini`. Số thứ tự có thể nhảy cóc, ví dụ `2`, `20`, `100`. |
| `GEMINI_MODELS` | Danh sách model sinh nội dung, phân cách bằng dấu phẩy. Có thể dùng `GEMINI_MODEL` nếu chỉ có một model. Khi để trống, proxy lấy `LLM_MODEL` và `INGEST_MODEL`, mặc định là `gemini-3.5-flash-lite` và `gemini-3.5-flash`. |
| `EMBEDDING_MODEL_API_KEY`, `EMBEDDING_MODEL_API_KEY_N` | Key dành cho `/gemini/embedding`. Khi để trống cả nhóm, route embedding dùng danh sách key `GEMINI_API_KEY*` với hàng đợi riêng. |
| `EMBEDDING_MODELS` hoặc `EMBEDDING_MODEL` | Danh sách hoặc tên model embedding. Mặc định `gemini-embedding-2`. |
| `DECISION_MODEL`, `DECISION_MODEL_API_KEY_N` | Đặt `DECISION_MODEL=gemini-decision-1` để gọi Gemini Decisions API qua `/gemini/decision`. Nếu thiếu key riêng, route dùng danh sách key Gemini với hàng đợi riêng. |
| `<NHÓM>_MODEL_API_KEY_N` và `<NHÓM>_MODELS` hoặc `<NHÓM>_MODEL` | Thêm route sinh nội dung theo nhóm. Ví dụ `PDF_OCR_MODEL_API_KEY_20` và `PDF_OCR_MODEL` tạo `/gemini/pdf-ocr`. |
| `<NHÓM>_UPSTREAM_MODEL` | Ánh xạ tên client gửi sang model upstream khi route riêng chỉ có một tên model. |
| `<NHÓM>_QUOTA_RPM_PER_PROJECT` | Trần số lần gửi HTTP của mỗi slot key trên từng model, tính trong 60 giây gần nhất. Dùng nhóm `GEMINI`, `EMBEDDING` hoặc tên nhóm đã cấu hình. Mặc định 15 cho sinh nội dung và 0 cho embedding. Giá trị 0 tắt trần tại proxy. |
| `<NHÓM>_QUOTA_RPD_PER_PROJECT` | Mức quota ngày dùng cho ước tính trên dashboard. Mặc định 500 cho sinh nội dung và 0 cho embedding. |
| `UPSTREAM_TIMEOUT_SECONDS`, `QUOTA_COOLDOWN_SECONDS` | Timeout HTTP tới Google và thời gian nghỉ mặc định khi nhận 429. Mặc định 180 và 60 giây. |

Biến môi trường của tiến trình được ưu tiên hơn `.env`. Proxy lấy model đầu tiên của route làm mặc định. Key trống bị bỏ qua, key trùng chỉ xuất hiện một lần, và key có hậu tố số được xếp theo thứ tự số. Ở cả `dev` và `prod`, log khởi động mức INFO ghi tổng số route và hiển thị model, model mặc định, số key, RPM và RPD của từng route. Log dùng số thứ tự slot và trạng thái HTTP. Giá trị key, nội dung prompt và phản hồi không được ghi log.

Khi một key bị Google trả 429 hoặc từ chối, proxy cho slot đó nghỉ rồi thử slot kế tiếp. Khi mọi slot đang bận hoặc nghỉ, proxy trả `429` kèm `Retry-After` tính bằng giây. Quota Google áp dụng theo project, nên nhiều key thuộc cùng một project vẫn chia sẻ hạn mức. Hàng đợi nằm trong bộ nhớ của một tiến trình. Chạy một worker cho mỗi bộ key để giữ vòng quay và cửa sổ quota nhất quán.

## API tương thích OpenAI

Dùng base URL `http://localhost:8001/v1` và truyền `PROXY_LLM_KEY` vào tham số `api_key` của SDK. Với REST, gửi `Authorization: Bearer <PROXY_LLM_KEY>`.

| Endpoint | Input và output |
| --- | --- |
| `POST /v1/chat/completions` | Nhận `model`, `messages` và các trường như `tools`, `tool_choice`, `response_format`, `max_completion_tokens` và `stream`. Trả Chat Completion hoặc SSE gồm các Chat Completion Chunk và `[DONE]`. |
| `POST /v1/embeddings` | Nhận `model`, `input` là một chuỗi hoặc mảng chuỗi. Có thể gửi `dimensions` và `encoding_format` theo khả năng model. Vector nằm trong `data[i].embedding`. |
| `GET /v1/models` | Trả danh sách model và alias đã cấu hình tại `data[].id`. |
| `GET /v1/models/{model}` | Trả metadata của một model hoặc alias. |

Nếu bỏ `model` khi gọi REST, gateway chọn model đầu tiên của loại thao tác. Nếu nhiều route có cùng tên model, gateway chọn route đăng ký đầu tiên, ưu tiên `/gemini` khi model cũng được khai báo ở đó. Dùng alias riêng để chọn nhóm key riêng. Các API dùng chung hàng đợi và cooldown của từng route/model. Khi hết slot, gateway trả lỗi OpenAI `rate_limit_exceeded` kèm `Retry-After`. Model `gemini-decision-1` dùng route `/gemini/decision`.

Gateway chuyển request đến endpoint OpenAI-compatible của Gemini. Tập tham số và schema chấp nhận được phụ thuộc vào model Gemini. Các ví dụ LangChain dùng Chat Completions với `use_responses_api=False`. [Google Gemini OpenAI compatibility](https://aistudio.google.com/docs/openai), [LangChain ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai)

### LangChain và structured output

Cài `langchain-openai` ở phía ứng dụng. Đặt `PROXY_LLM_KEY` trong môi trường của ứng dụng trước khi chạy.

```python
import asyncio
import os

from langchain_openai import ChatOpenAI
from pydantic import BaseModel

llm = ChatOpenAI(
    base_url="http://localhost:8001/v1",
    api_key=os.environ["PROXY_LLM_KEY"],
    model="gemini-3.5-flash-lite",
    use_responses_api=False,
)

class Summary(BaseModel):
    summary: str

print(llm.with_structured_output(Summary, method="json_schema").invoke("Tóm tắt lợi ích của thư viện."))

for chunk in llm.stream("Chào sinh viên CTU."):
    print(chunk.content, end="", flush=True)

async def main():
    reply = await llm.ainvoke("Giới thiệu ngắn về thư viện.")
    print(reply.content)
    async for chunk in llm.astream("Cho ví dụ về tra cứu tài liệu."):
        print(chunk.content, end="", flush=True)

asyncio.run(main())
```

### Tool calling, agent loop và multi-agent

`bind_tools` gửi khai báo tool cho model. Ứng dụng thực thi tool rồi gửi `ToolMessage` có cùng `tool_call_id` để model tiếp tục. Ví dụ dưới đây dùng `llm` ở trên.

```python
from langchain_core.messages import HumanMessage, ToolMessage

def total_credits(completed: int, current: int) -> int:
    """Tính tổng số tín chỉ."""
    return completed + current

agent = llm.bind_tools([total_credits])
history = [HumanMessage(content="Đã hoàn thành 90 tín chỉ, kỳ này học 15. Tổng là bao nhiêu?")]
for _ in range(4):
    reply = agent.invoke(history)
    history.append(reply)
    if not reply.tool_calls:
        print(reply.content)
        break
    for call in reply.tool_calls:
        if call["name"] != "total_credits":
            raise ValueError(f"Tool chưa được khai báo: {call['name']}")
        result = total_credits(**call["args"])
        history.append(ToolMessage(content=str(result), tool_call_id=call["id"]))
```

Với multi-agent, mỗi agent dựng một `ChatOpenAI` trỏ tới cùng base URL và chọn model hoặc alias của mình. Ứng dụng điều phối các agent và giữ lịch sử để đưa kết quả tool về đúng lượt gọi. Gateway có thể khôi phục chữ ký tool call của Gemini từ ID khi SDK bỏ trường mở rộng. Chữ ký có hiệu lực trong tối đa một giờ trong bộ nhớ của tiến trình proxy. [Google Gemini thought signatures](https://aistudio.google.com/docs/thought-signatures?generate-content=true#openai)

## API Gemini gốc

Gửi `Authorization: Bearer <PROXY_LLM_KEY>` hoặc `x-goog-api-key: <PROXY_LLM_KEY>`. Các request POST dùng `Content-Type: application/json`.

| Endpoint | Chức năng |
| --- | --- |
| `POST /gemini` | Sinh nội dung, có thể stream SSE. |
| `POST /gemini/embedding` | Tạo một vector hoặc một batch vector. |
| `POST /gemini/decision` | Đánh giá lựa chọn cố định qua Gemini Decisions API. |
| `POST /gemini/<nhóm>` | Sinh nội dung bằng các model và key riêng của nhóm. |
| `GET /routes` | Xem cấu hình công khai với client đã xác thực. |
| `GET /health` | Kiểm tra tiến trình, không cần token. |

### Sinh nội dung

| Trường | Kiểu và cách dùng |
| --- | --- |
| `model` | Tên model đã đăng ký cho route. Nhận cả `gemini-3.5-flash-lite` và `models/gemini-3.5-flash-lite`. Bỏ trường này để dùng mặc định. |
| `prompt` hoặc `contents` | Một chuỗi prompt hoặc mảng có cấu trúc Gemini `[{"role":"user","parts":[{"text":"..."}]}]`. Dùng `contents` cho lịch sử hội thoại, ảnh/PDF base64 qua `inlineData` hoặc kết quả của tool. |
| `system_instruction` | Chuỗi hoặc đối tượng Gemini Content. |
| `config` | Nhận `temperature`, `top_p`, `top_k`, `max_output_tokens`, `stop_sequences`, `candidate_count`, `seed`, `presence_penalty`, `frequency_penalty`, `thinking_config`, `response_modalities`, `response_mime_type` và schema. |
| `tools`, `tool_config`, `safety_settings`, `cached_content` | Các trường Gemini gốc. Với function calling, ứng dụng thực thi tool và gửi `functionResponse` trong lượt tiếp theo. |
| `stream` | Mặc định `false`. Đặt `true` để nhận từng sự kiện SSE `data: {...}`. |

Các trường được định nghĩa nhận cả snake_case và camelCase. `generationConfig` hoặc `generation_config` có thể dùng thay cho `config`. Các object Gemini lồng nhau, như `thinking_config` và `tools`, sử dụng tên trường theo REST của Gemini. Tham số được hỗ trợ tùy model. [Tài liệu Gemini Generate Content](https://aistudio.google.com/api-reference/generate-content)

Ví dụ structured output với PowerShell. Đặt `$env:PROXY_LLM_KEY` trong phiên PowerShell trước khi gửi request.

```powershell
$base = "http://127.0.0.1:8001"
$headers = @{ Authorization = "Bearer $env:PROXY_LLM_KEY" }
$body = @{
    model = "gemini-3.5-flash-lite"
    prompt = "Tóm tắt lợi ích của thư viện trường trong một câu."
    config = @{
        max_output_tokens = 512
        response_json_schema = @{
            type = "object"
            properties = @{ summary = @{ type = "string" } }
            required = @("summary")
        }
    }
} | ConvertTo-Json -Depth 15
$reply = Invoke-RestMethod "$base/gemini" -Method Post -Headers $headers `
    -ContentType "application/json; charset=utf-8" -Body $body
$reply.candidates[0].content.parts[0].text | ConvertFrom-Json
```

Gửi `response_json_schema` cho JSON Schema hoặc `response_schema` cho schema kiểu Gemini. Proxy đặt `response_mime_type` thành `application/json` nếu có schema và client chưa khai báo MIME. JSON theo schema nằm trong trường `text` của các part trả lời. Ví dụ response rút gọn.

```json
{
  "candidates": [
    {
      "content": {
        "role": "model",
        "parts": [{"text": "{\"summary\":\"Thư viện hỗ trợ tra cứu tài liệu và cung cấp không gian học tập.\"}"}]
      },
      "finishReason": "STOP"
    }
  ],
  "usageMetadata": {"promptTokenCount": 17, "candidatesTokenCount": 20, "totalTokenCount": 37}
}
```

Khi stream, ghép các phần `text` theo thứ tự trước khi phân tích JSON. Nếu kết nối Google ngắt sau khi stream bắt đầu, stream hiện tại kết thúc và proxy trả slot về hàng đợi.

### Embedding

Gửi đúng một trong ba trường `text` (một chuỗi), `texts` (1–100 chuỗi) hoặc `content` (đối tượng Gemini Content). `model` có thể bỏ để dùng mặc định. `output_dimensionality` chỉ định số chiều. Có thể truyền `task_type` và `title` cho model có hỗ trợ. Với `gemini-embedding-2`, đặt chỉ dẫn tác vụ trong nội dung. [Tài liệu Gemini Embeddings](https://aistudio.google.com/api-reference/embeddings)

```json
{
  "model": "gemini-embedding-2",
  "texts": ["Quy định học vụ", "Thủ tục đăng ký học phần"],
  "output_dimensionality": 768
}
```

Với `text` hoặc `content`, vector nằm tại `embedding.values`. Với `texts`, `embeddings[i].values` tương ứng với `texts[i]`. Các vector dưới đây đã được rút gọn để minh họa.

```json
{"embeddings":[{"values":[0.018,-0.023,0.011]},{"values":[0.009,0.044,-0.016]}]}
```

### Gemini Decisions API

`POST /gemini/decision` nhận `model`, `input` và `questions`. Gateway gửi payload tới `POST /v1beta/decisions` của Google với key của nhóm decision và trả nguyên đối tượng `answers`. [Tài liệu Gemini Decisions API](https://aistudio.google.com/docs/decisions-api)

```json
{
  "model": "gemini-decision-1",
  "input": "Học phí năm nay bao nhiêu?",
  "questions": {
    "route": {
      "type": "choice",
      "instructions": "Tuyến dữ liệu nào phù hợp với câu hỏi?",
      "criteria": {
        "external": "Thông tin cụ thể về trường, như mức học phí hiện tại.",
        "regulation": "Nguyên tắc hoặc cách tính theo quy chế học vụ."
      }
    }
  }
}
```

Tuyến do model chọn nằm tại `answers.route.choice`. Với client Gemini SDK hỗ trợ Decisions API, gateway cũng nhận `POST /gemini/decision/v1beta/decisions`.

### Gọi bằng Google Gen AI SDK

Đặt `base_url` tới đường dẫn route. Với sinh nội dung, dùng `http://127.0.0.1:8001/gemini`. Với embedding, dùng `http://127.0.0.1:8001/gemini/embedding`. Truyền `PROXY_LLM_KEY` ở tham số `api_key` và tên model khi gọi SDK.

```python
import os
from google import genai

with genai.Client(
    vertexai=False,
    api_key=os.environ["PROXY_LLM_KEY"],
    http_options={"base_url": "http://127.0.0.1:8001/gemini", "api_version": "v1beta"},
) as client:
    response = client.models.generate_content(model="gemini-3.5-flash-lite", contents="Xin chào")
    print(response.text)
```

Proxy nhận `POST {route}/{version}/models/{model}:{operation}`. Route sinh nội dung hỗ trợ `generateContent` và `streamGenerateContent` dạng SSE. Route embedding hỗ trợ `embedContent` và `batchEmbedContents`.

### Lỗi HTTP

| HTTP | Khi xảy ra |
| --- | --- |
| `400` / `422` | Gemini từ chối yêu cầu hoặc JSON gửi lên proxy sai định dạng. |
| `401` | Thiếu token hoặc token sai. |
| `404` | Route hoặc model không được cấu hình, hoặc thao tác SDK không được hỗ trợ. |
| `429` | Mọi slot key của model đang bận hoặc nghỉ. Dùng header `Retry-After` để lên lịch thử lại. |
| `502` / `504` | Lỗi kết nối, lỗi phía Google hoặc hết thời gian chờ. |

Các lỗi của proxy dùng dạng `{"error":{"code":429,"status":"RESOURCE_EXHAUSTED","message":"...","details":[...]}}`. Lỗi 429 có thêm `RetryInfo` trong `details`.

## Kết nối CTU Chatbot

Đặt các biến key Gemini và quota của provider trong `.env` của proxy. Trong `../ctu-chatbot-be/.env`, cấu hình URL proxy và cùng giá trị `PROXY_LLM_KEY`.

```dotenv
PROXY_LLM_URL=http://127.0.0.1:8001
PROXY_LLM_KEY=
LLM_MODEL=gemini-3.5-flash-lite
EMBEDDING_MODEL=gemini-embedding-2
EMBEDDING_DIM=768
DECISION_MODEL=gemini-decision-1
```

`LLM_MODEL` dùng `/gemini` để trả lời. `EMBEDDING_MODEL` dùng `/gemini/embedding` để tạo vector. Khi đặt `DECISION_MODEL=gemini-decision-1`, backend gửi câu hỏi dạng `choice` tới `/gemini/decision` và lấy ID tuyến từ kết quả. Để trống biến này để dùng `LLM_MODEL` cho phân loại.

Để ví dụ trên hoạt động, cấu hình thêm trong `.env` của proxy.

```dotenv
DECISION_MODEL=gemini-decision-1
```

Nếu OCR có route riêng, đặt `PROXY_LLM_INGEST_ROUTE=/gemini/ocr` ở backend và cấu hình `OCR_MODEL` cùng `OCR_MODEL_API_KEY_N` ở proxy. Giữ model và số chiều embedding đang dùng nếu muốn truy vấn các vector ChromaDB đã tạo.

## Production

CI/CD build image ARM64 và triển khai service `llm-proxy` bằng Docker Compose. Compose nạp key từ `api-key-round-robin/.env` trên server, đặt rõ `HOST=0.0.0.0` trong container và dùng cổng `8001` trong mạng nội bộ. Backend truy cập `http://llm-proxy:8001`. Khi sửa `.env`, dùng `docker compose up -d` với manifest production để nạp cấu hình mới. [Hướng dẫn triển khai CTU Chatbot](../DEPLOY.md#33-cấu-hình-env-trên-server)

## Kiểm thử

Cài `pytest` vào môi trường Python của proxy rồi chạy `python -m pytest -q` tại thư mục dự án. Suite dùng cấu hình và phản hồi Gemini giả lập. Cài thêm `langchain-openai` để chạy bài kiểm thử tích hợp bằng SDK thật.
