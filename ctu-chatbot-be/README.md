# Luồng xử lý tin nhắn chat

Tài liệu mô tả luồng gửi tin hiện tại. Code chính: `app/api/v1/conversations.py` (quyền truy cập, lọc trước, hàng đợi và stream), `app/services/chat/graph.py` (LangGraph), `app/services/chat/route_catalog.py` (cấu hình tuyến), `app/services/chat/gatekeeper.py` (lọc đầu vào bằng LLM), `app/services/rag/` (truy xuất tài liệu).

Backend gọi Gemini qua [Gemini Key Proxy](../api-key-round-robin/README.md#kết-nối-ctu-chatbot) trong cùng repo. Cấu hình `PROXY_LLM_URL` và `PROXY_LLM_KEY` trong `.env` của backend khi chạy local. Compose production dùng địa chỉ nội bộ `http://llm-proxy:8001`. Khi khởi động, backend gọi `GET /routes` và ghi log INFO ở cả dev và prod với tổng số route, model, model mặc định và số key. Backend ghi WARNING nếu kết nối thất bại hoặc thiếu model cần dùng.

## 1. Từ request đến câu trả lời

```mermaid
flowchart TD
    A([Gửi tin nhắn]) --> B{Có quyền chat<br/>với cuộc trò chuyện?}
    B -- Không --> B1([HTTP 404 hoặc 403])
    B -- Có --> C[Kiểm tra attachment thuộc người gửi]
    C --> D{Tin nhắn có chửi thề?}
    D -- Có --> D1[Cộng lượt rate limit nếu còn chỗ<br/>Ghi bộ đếm vi phạm]
    D1 --> D2([HTTP 422 PROFANITY<br/>không vào hàng đợi, không gọi LLM])
    D -- Không --> E{Có attachment?}
    E -- Có --> Q
    E -- Không --> F{Khớp câu hỏi gợi ý?}
    F -- Có --> F1[Trả lời đã lưu<br/>không tính rate limit, không vào hàng đợi]
    F -- Không --> G{Khớp chào hỏi xã giao?}
    G -- Có --> H{Còn trong rate limit?}
    H -- Không --> H1([HTTP 429 RATE_LIMITED])
    H -- Có --> G1[Trả lời có sẵn<br/>không vào hàng đợi, không gọi LLM]
    G -- Không --> Q{Vào được hàng đợi?}
    Q -- Hàng đầy --> Q1([HTTP 503 SERVER_BUSY])
    Q -- User đã có lượt khác --> Q2([HTTP 429 TURN_IN_PROGRESS])
    Q -- Có --> R{Còn trong rate limit?}
    R -- Không --> R1[Trả chỗ trong hàng đợi]
    R1 --> R2([HTTP 429 RATE_LIMITED])
    R -- Có --> S[Chờ đến lượt]
    S -- Hết thời gian chờ --> S1([HTTP/SSE 503 SERVER_BUSY])
    S -- Đến lượt --> S2{Khóa được cuộc trò chuyện?}
    S2 -- Không --> S3([HTTP/SSE 409 CONVERSATION_BUSY])
    S2 -- Có --> T[[LangGraph: node generate]]
    T --> U{Gửi kiểu nào?}
    U -- Stream --> U1([SSE start, rồi step + token trong lúc graph chạy])
    U1 --> V[Lưu lịch sử trong checkpoint Postgres<br/>cập nhật cuộc trò chuyện và thống kê]
    V --> U2([SSE done])
    U -- Request thường --> U3[Lưu checkpoint và cập nhật cuộc trò chuyện]
    U3 --> U4([JSON có tin nhắn người dùng và bot])
    F1 --> C1[Lưu lượt có sẵn vào checkpoint<br/>cập nhật cuộc trò chuyện và thống kê]
    G1 --> C1
    C1 --> C2{Gửi kiểu nào?}
    C2 -- Stream --> C3([SSE start → token... → done])
    C2 -- Request thường --> C4([JSON có tin nhắn người dùng và bot])
    U2 --> W[Trả chỗ queue nếu đã xin<br/>nhả khóa nếu đã lấy]
    U4 --> W
```

Các kiểm tra quyền và attachment diễn ra trước lọc nội dung. Chửi thề luôn trả `422 PROFANITY`; lượt này chỉ được ghi vào rate limit nếu cửa sổ còn chỗ, và không bị đổi thành lỗi 429. Tin có attachment bỏ qua câu trả lời gợi ý/chào hỏi để nội dung tệp được xử lý trong graph. Câu hỏi gợi ý không tính rate limit; chào hỏi có sẵn thì có tính. Tin bình thường xin chỗ trong queue trước rồi mới tính rate limit; nếu rate limit từ chối, chỗ queue được trả ngay. Giới hạn lấy từ `CHAT_RATE_LIMIT` (mặc định `10/5m`, hỗ trợ nhiều cửa sổ hoặc `off`).

Với endpoint stream, lỗi kiểm tra trước khi stream được trả dưới dạng HTTP bình thường. Trong stream, queue có thể phát `queued`; lượt xử lý tiếp tục bằng `start`, các `step` (timeline suy luận) và `token`, rồi `done`, hoặc `error` nếu lỗi. Request thường chờ queue mà không phát sự kiện vị trí. Queue và khóa cuộc trò chuyện được nhả trong mọi trường hợp.

## 2. Bên trong node `generate` (gatekeeper + Agent CTU)

```mermaid
flowchart TD
    A([Bắt đầu generate]) --> B[Lấy cửa sổ lịch sử gần nhất<br/>+ tài liệu/tuyến đang bật]
    B --> B1[Tra kiến thức bổ sung song song<br/>bằng tin mới nhất]
    B --> C{Có retriever<br/>và không có attachment?}
    C -- Không --> G
    C -- Có --> D[Bước 'Phân tích câu hỏi':<br/>gatekeeper LLM đọc lịch sử + tin mới]
    D --> E{Nhóm}
    E -- profanity --> E1([BlockedMessage → lỗi PROFANITY<br/>ghi bộ đếm vi phạm])
    E -- smalltalk / offtopic / prompt_injection --> E2([Câu trả lời cố định<br/>injection ghi log PROMPT_INJECTION])
    E -- in_scope --> G[Bước 'Tra kiến thức bổ sung']
    B1 --> G
    G --> H[Agent CTU: prompt + danh sách tài liệu<br/>+ kiến thức khớp + lịch sử]
    H --> I{Model gọi công cụ?}
    I -- search_documents --> I1[Tìm trong 1 tài liệu<br/>hoặc tất cả nếu để trống]
    I -- calculate / compare_numbers --> I2[Tính toán chính xác]
    I -- web_search --> I3[Tìm web ctu.edu.vn]
    I1 --> I
    I2 --> I
    I3 --> I
    I -- Không, viết trả lời --> J[Bước 'Viết câu trả lời': stream token]
    J --> K[Lưu câu trả lời + metadata<br/>route, sources, tools, trace vào checkpoint]
```

Mỗi bước được phát ngay cho client qua sự kiện SSE `step` (`{id, kind, label, status, ms, summary, tool, args, result, thought}`), cập nhật theo `id` khi bước chạy xong; FE hiện thành timeline suy luận (`ReasoningPanel`). Tên bước công cụ lấy từ tham số `purpose` model tự ghi, thiếu thì dùng tên mặc định (`app/services/chat/trace.py`); phần tóm tắt kết quả do code tạo. Toàn bộ `trace` được lưu trong metadata tin bot nên xem lại được khi tải lại cuộc trò chuyện. Log tham số công cụ chỉ ghi khi `ENV=dev`.

Gatekeeper gọi Decisions API của proxy (`DecisionClient`); lỗi thì thử model trả lời, vẫn lỗi hoặc đầu ra lạ thì coi là `in_scope`. Không có đoạn code nào đọc câu chữ để quyết định tuyến hay câu trả lời. Danh sách tài liệu lấy từ `vector-docs/routes.json` (edge đang bật, node không `pending`); người dùng chọn tuyến thì chỉ những tài liệu đó được đưa cho Agent. `web_search` chỉ có khi `WEB_SEARCH_ENABLED=true` và có node web đang bật. Retriever lỗi không làm hỏng lượt chat: công cụ trả "LỖI" để model trả lời bằng những gì đã có.

## 3. Công cụ của Agent CTU (`app/services/tools/agent_tools.py`)

| Công cụ            | Tham số                              | Ghi chú                                                                                 |
| ------------------ | ------------------------------------ | --------------------------------------------------------------------------------------- |
| `search_documents` | `query`, `document` (id hoặc trống), `purpose` | Trống = tìm trong mọi tài liệu, xếp theo độ giống; tối đa 4 lần/lượt; gom Điều để gắn tham chiếu |
| `calculate`        | `expression`, `purpose`              | Máy tính an toàn, mọi phép tính điểm                                                     |
| `project_gpa`      | `total_credits`, `earned_credits`, `current_gpa`, `target_gpa`, `purpose` | Dự phóng ĐTBCTL: kết luận, mức tối đa, điểm cần đạt, mức nếu chỉ đạt D |
| `compare_numbers`  | `a`, `b`, `purpose`                  | So với ngưỡng ("từ ... trở lên", "vượt quá"...)                                          |
| `web_search`       | `query`, `purpose`                   | Thông tin hiện hành không có trong tài liệu (học phí, lịch, thông báo)                   |

## 4. Lớp trả lời có sẵn trước graph

- `suggested.lookup`: câu hỏi gợi ý có câu trả lời được lưu sẵn; bỏ qua rate limit, queue và LLM.
- `smalltalk.lookup`: câu chào/cảm ơn/tạm biệt thuần xã giao khớp nguyên văn; tính rate limit nhưng bỏ queue và LLM.
- `moderation.is_profane`: lọc từ chửi thề rõ ràng → 422 trước khi tốn lượt LLM. Những câu lách bộ lọc vẫn bị gatekeeper bắt.
- Còn lại (hoặc có attachment) đi qua graph như mục 2.

Code triển khai: `app/api/v1/conversations.py`, `app/services/chat/graph.py`, `app/services/chat/gatekeeper.py`, `app/services/chat/trace.py`, `app/services/tools/agent_tools.py`, `app/services/chat/prompts.py`.

.\venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
