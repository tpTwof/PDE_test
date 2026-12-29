import pytest

from backend.chat.schema import QueryConstraints, Subquery
from tests.evaluation.p37_live import _duration, _matches_answers


@pytest.mark.parametrize(
    "text",
    [
        "申请为13个工作日",
        "时限1.3个工作日",
        "时限2 至 3个工作日",
        "两至三个工作日",
        "2或3个工作日",
        "两或者 **3** 个工作日",
        "3个工作日到四",
        "不是3个工作日",
        "并非三个工作日",
        "时限不为3个工作日",
        "3个工作日或4个工作日",
        "三工作日或四工作日",
        "没有时限",
    ],
)
def test_duration_rejects_ambiguous_or_wrong_answers(text):
    assert not _duration(text, 3)


@pytest.mark.parametrize(
    "text", ["表3第2行，时限为三个工作日。", "申请应在 **3** 个工作日内完成。"]
)
def test_duration_accepts_clear_answers(text):
    assert _duration(text, 3)


@pytest.fixture
def case():
    versions = {"甲厂": "east", "乙厂": "west"}
    expected = {"east": 3, "west": 4}
    targets = []
    parts = []
    for no, (factory, version) in enumerate(versions.items(), 1):
        targets.append(
            Subquery(
                text="申请时限",
                intent="lookup",
                kb_ids=["hr"],
                base_query_id="base",
                part_no=no,
                scope_label=factory,
                pinned_versions={version: 1},
                constraints=QueryConstraints(factory=factory, table_no=3, stage="申请"),
            )
        )
        parts.append(
            {
                "part_no": no,
                "status": "answered",
                "text": f"【{factory}】申请 **{expected[version]}** 个工作日",
                "citations": [{"version_id": version, "location": {"table_no": 3, "row_no": 2}}],
            }
        )
    return parts, targets, versions, expected


def test_live_matches_out_of_order_completion(case):
    parts, targets, versions, _ = case
    targets.reverse()
    assert _matches_answers(*case)
    parts[0]["text"] = "【甲厂】审批六个工作日"
    parts[0]["citations"][0]["location"]["row_no"] = 3
    targets[1].constraints.stage = "审批"
    assert _matches_answers(parts[:1], targets[1:], versions, {"east": 6}, "审批")


@pytest.mark.parametrize(
    "error",
    [
        "wrong_scope",
        "extra_factory",
        "wrong_stage",
        "wrong_pin",
        "wrong_row",
        "wrong_table",
        "wrong_version",
        "duplicate_citation",
        "swapped_parts",
        "lost_filter",
        "extra_part",
    ],
)
def test_live_rejects_mismatched_scope_or_citation(case, error):
    parts, targets, _, _ = case
    part = parts[0]
    citation = part["citations"][0]
    if error == "wrong_scope":
        part["text"] = "【乙厂】申请3个工作日"
    elif error == "extra_factory":
        part["text"] += "（乙厂）"
    elif error == "wrong_stage":
        part["text"] = "【甲厂】审批3个工作日"
    elif error == "wrong_pin":
        targets[0].pinned_versions = {"east": 2}
    elif error == "wrong_row":
        citation["location"]["row_no"] = 3
    elif error == "wrong_table":
        citation["location"]["table_no"] = 2
    elif error == "wrong_version":
        citation["version_id"] = "west"
    elif error == "duplicate_citation":
        part["citations"].append(citation)
    elif error == "swapped_parts":
        parts[0]["part_no"], parts[1]["part_no"] = 2, 1
    elif error == "lost_filter":
        targets[0].constraints.stage = None
    elif error == "extra_part":
        parts.append(part)
    assert not _matches_answers(*case)
