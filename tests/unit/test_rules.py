from backend.chat.nodes.intent import extract_constraints
from backend.chat.nodes.table import explicit_column, infer_local_column
from backend.infrastructure.llm import redact


def test_unset_chapter() -> None:
    c = extract_constraints("ABC-2021-333 表12第4行")
    assert c.chapter is None and c.table_no == 12 and c.row_no == 4


def test_dynamic_headers() -> None:
    cells = {"额定电压": "20V", "换货周期": "5天", "质检签字": "质检员"}
    assert explicit_column("额定电压是多少？", cells) == "额定电压"
    assert infer_local_column("要多久？", cells) == "换货周期"
    assert infer_local_column("要多久？", cells | {"交货期": "2天"}) is None
    assert explicit_column("不存在的列", cells) is None


def test_redaction() -> None:
    assert "12345678900" not in redact("手机12345678900")
    assert "person" not in redact("person@example.com")
    assert "名字" not in redact("经办人：名字")
