"""Prompt của Agent CTU lấy danh sách tài liệu (id, tên, mô tả ngắn) từ danh mục tuyến, không gắn cứng một quy chế."""

import pytest

from app.services.chat.prompts import (
    AGENT_RULES,
    ENGLISH_DIRECTIVE,
    KNOWLEDGE_INTRO,
    REGULATION_RULES,
    SYSTEM_PROMPT,
    build_agent_prompt,
)
from app.services.chat.text import is_english
from app.services.rag.knowledge import KbHit

REGULATION = {"id": "regulation", "label": "Quy chế học vụ", "kind": "document", "prompt": "Học vụ.", "decision_no": "9999/QĐ-ĐHCT"}
DORM = {"id": "ktx", "label": "Nội quy ký túc xá", "kind": "document", "prompt": "Nội trú.", "decision_no": "1944/QĐ-ĐHCT"}


def test_shared_prompts_do_not_name_a_fixed_decision():
    for prompt in (SYSTEM_PROMPT, AGENT_RULES, REGULATION_RULES.replace("được QĐ 3266 viện dẫn", "")):
        assert "3266" not in prompt


def test_agent_prompt_lists_every_enabled_document_with_its_id_and_description():
    prompt = build_agent_prompt([REGULATION, DORM])
    assert prompt.startswith(SYSTEM_PROMPT)
    assert '- id "regulation" - Quy chế học vụ (9999/QĐ-ĐHCT): Học vụ.' in prompt
    assert '- id "ktx" - Nội quy ký túc xá (1944/QĐ-ĐHCT): Nội trú.' in prompt
    assert REGULATION_RULES in prompt


def test_regulation_rules_only_when_that_document_is_enabled():
    prompt = build_agent_prompt([DORM])
    assert REGULATION_RULES not in prompt and "ĐTBCTL tối đa" not in prompt
    assert "(không có tài liệu nào đang bật)" in build_agent_prompt([])


def test_web_step_only_when_web_search_is_enabled():
    assert "`web_search`" in build_agent_prompt([REGULATION], web=True)
    assert "`web_search`" not in build_agent_prompt([REGULATION], web=False)


def test_knowledge_entries_are_listed():
    prompt = build_agent_prompt([], [KbHit("1", "Học phí?", "500k/TC", 0.9)])
    assert KNOWLEDGE_INTRO in prompt and "[Mục 1] Hỏi: Học phí?\nĐáp: 500k/TC" in prompt
    assert KNOWLEDGE_INTRO not in build_agent_prompt([])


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
    assert build_agent_prompt([], english=True).endswith(ENGLISH_DIRECTIVE)
    assert ENGLISH_DIRECTIVE not in build_agent_prompt([])
