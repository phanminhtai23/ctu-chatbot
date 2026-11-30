"""Prompt hệ thống lấy tài liệu từ danh mục tuyến, không gắn cứng một quy chế."""

import pytest

from app.services.chat.prompts import (
    ENGLISH_DIRECTIVE,
    REGULATION_RULES,
    SMALLTALK_PROMPT,
    SYSTEM_PROMPT,
    WEB_PROMPT,
    build_route_prompt,
    build_system_prompt,
)
from app.services.chat.text import is_english

REGULATION = {"id": "regulation", "label": "Quy chế học vụ", "kind": "document", "prompt": "Học vụ.", "decision_no": "9999/QĐ-ĐHCT"}
DORM = {"id": "ktx", "label": "Nội quy ký túc xá", "kind": "document", "prompt": "Nội trú.", "decision_no": "1944/QĐ-ĐHCT"}
WEB = {"id": "external", "label": "Tìm kiếm web", "kind": "web", "prompt": "Thông báo."}


def test_shared_prompts_do_not_name_a_fixed_decision():
    for prompt in (SYSTEM_PROMPT, REGULATION_RULES.replace("được QĐ 3266 viện dẫn", ""), WEB_PROMPT, SMALLTALK_PROMPT):
        assert "3266" not in prompt


def test_regulation_prompt_takes_its_document_from_the_catalog():
    prompt = build_system_prompt([], node=REGULATION)
    assert "TÀI LIỆU ĐANG DÙNG: Quy chế học vụ, số 9999/QĐ-ĐHCT" in prompt
    assert REGULATION_RULES in prompt


def test_other_documents_share_the_style_without_regulation_rules():
    prompt = build_system_prompt([], node=DORM)
    assert prompt.startswith(SYSTEM_PROMPT)
    assert "Nội quy ký túc xá, số 1944/QĐ-ĐHCT" in prompt and "Phạm vi tài liệu: Nội trú." in prompt
    assert REGULATION_RULES not in prompt and "ĐTBCTL tối đa" not in prompt


def test_smalltalk_lists_the_enabled_sources_only():
    prompt = build_route_prompt("smalltalk", None, [DORM, WEB])
    assert "Nội quy ký túc xá (1944/QĐ-ĐHCT)" in prompt and "Tìm kiếm web" in prompt
    assert "Quy chế học vụ" not in prompt


@pytest.mark.parametrize("text,expected", [
    ("What is the highest graduation rank I can get?", True),
    ("My program has 136 credits, can I graduate with Excellent?", True),
    ("Mình đạt loại xuất sắc được không?", False),
    ("da hoc 110 chi, tong 151 chi, hien tai 3.4", False),
    ("GPA 3.4", False),
])
def test_english_is_detected_conservatively(text, expected):
    assert is_english(text) is expected


def test_english_directive_is_the_last_instruction_only_for_english():
    assert build_system_prompt([], "KẾT QUẢ", english=True).endswith(ENGLISH_DIRECTIVE)
    assert ENGLISH_DIRECTIVE not in build_system_prompt([], "KẾT QUẢ")
