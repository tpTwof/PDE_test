from backend.chat.nodes.intent import extract_constraints, field_name
from backend.infrastructure.llm import redact


def test_unset_chapter() -> None:
    c = extract_constraints("ABC-2021-333 表12第4行")
    assert c.chapter is None and c.table_no == 12 and c.row_no == 4


def test_last_field() -> None:
    assert field_name("责任岗位是什么 那时限呢 换成申请输入") == "输入"


def test_redaction() -> None:
    assert "12345678900" not in redact("手机12345678900")
    assert "person" not in redact("person@example.com")
    assert "名字" not in redact("经办人：名字")
