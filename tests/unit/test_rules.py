from langchain_core.messages import AIMessage, HumanMessage

from backend.chat.nodes.intent import extract_constraints, trim_history_messages
from backend.infrastructure.llm import redact


def test_unset_chapter() -> None:
    c = extract_constraints("ABC-2021-333 表12第4行")
    assert c.chapter is None and c.table_no == 12 and c.row_no == 4


def test_redaction() -> None:
    assert "12345678900" not in redact("手机12345678900")
    assert "person" not in redact("person@example.com")
    assert "张三" not in redact("姓名：张三")
    # Policy role labels in institutional documents must not be redacted.
    assert "部门经理" in redact("审批人：部门经理")
    assert "财务专员" in redact("经办人：财务专员")


def test_trim_history_messages() -> None:
    msgs = [
        HumanMessage(content=f"q{i}") if i % 2 == 0 else AIMessage(content=f"a{i}")
        for i in range(16)
    ]
    trimmed = trim_history_messages(msgs, max_messages=12)
    assert len(trimmed) == 12
    assert trimmed[0].text == "q4"
    assert trimmed[-1].text == "a15"
