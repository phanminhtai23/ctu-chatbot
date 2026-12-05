"""Id của các tuyến mặc định trong danh mục tuyến (`vector-docs/routes.json`).

Việc chọn tuyến bằng bộ phân loại đã bỏ: bộ lọc đầu vào nằm ở `gatekeeper.py`, còn Agent CTU tự chọn tài liệu để tra
(xem `graph.py`). Các id này vẫn dùng để nhận ra tài liệu quy chế học vụ và các tuyến web / chào hỏi / ngoài phạm vi.
"""

from app.services.chat.text import message_text  # noqa: F401 - app.services.ingest.router_prompt dùng lại

REGULATION, EXTERNAL, OFFTOPIC, SMALLTALK = "regulation", "external", "offtopic", "smalltalk"
ROUTES = (REGULATION, EXTERNAL, OFFTOPIC, SMALLTALK)
