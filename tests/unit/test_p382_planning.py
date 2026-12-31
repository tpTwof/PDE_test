"""Guard pairings independently of model output order and table vocabulary."""

import pytest

from backend.chat.nodes import intent
from backend.chat.planning import PlanningError
from backend.chat.schema import Subquery
from tests.unit.test_p38_planning import item, run


def pair(factory, **values):
    fields = dict(factory=factory, **values)
    return item({key: {"op": "include", "values": [value]} for key, value in fields.items()}, None)


@pytest.mark.parametrize("raw", ["南港第2行、北湖第3行", "第2行查南港，第3行查北湖"])
def test_row_pairs(raw):
    with pytest.raises(PlanningError, match="工厂与行号"):
        run(raw, pair("南港", row_no=3), pair("北湖", row_no=2))
    assert len(run(raw, pair("北湖", row_no=3), pair("南港", row_no=2))) == 2


@pytest.mark.parametrize("raw", ["南港收货和发货、北湖审批", "收货和发货查南港，审批查北湖"])
def test_one_to_many(raw):
    first = pair("南港", stage="收货")
    with pytest.raises(PlanningError, match="工厂与环节"):
        run(raw, first, pair("南港", stage="审批"), pair("北湖", stage="发货"))
    assert len(run(raw, first, pair("北湖", stage="审批"), pair("南港", stage="发货"))) == 3


def test_grouped_rows():
    raw = "南港第2、3行，北湖第4行"
    with pytest.raises(PlanningError, match="工厂与行号"):
        run(raw, pair("南港", row_no=2), pair("南港", row_no=4), pair("北湖", row_no=3))
    assert (
        len(run(raw, pair("南港", row_no=2), pair("南港", row_no=3), pair("北湖", row_no=4))) == 3
    )


def test_different_stages_cannot_collapse():
    with pytest.raises(PlanningError, match="工厂与环节"):
        run("南港收货、北湖发货的时限", pair("南港", stage="收货"), pair("北湖", stage="收货"))


def test_shared_stage():
    for raw in ("南港和北湖的收货时限", "收货时限，南港和北湖分别多久"):
        assert len(run(raw, pair("南港", stage="收货"), pair("北湖", stage="收货"))) == 2


def test_table_stage_missing_before_clarification(monkeypatch):
    from types import SimpleNamespace

    docs = [SimpleNamespace(kb_id="kb", factory="北湖", version_id="v", topic="配送", kind="手册")]
    monkeypatch.setattr(intent.knowledge, "list_visible_documents", lambda ctx: docs)
    monkeypatch.setattr(
        intent.knowledge, "table_stages", lambda *args: {"签收": {"时限"}, "补签收": {"时限"}}
    )
    q = Subquery(text="表7补签收时限", intent="lookup", kb_ids=["kb"], constraints={"table_no": 7})
    intent._bind_document_bases([q], None, ["kb"], q.text)
    assert q.constraints.stage == "补签收"
    q.constraints.stage = None
    intent._bind_document_bases([q], None, ["kb"], "表7有哪些步骤")
    assert q.constraints.stage is None


def test_missing_stage_and_parallel_lists():
    with pytest.raises(PlanningError):
        run("南港工厂收货、北湖工厂发货的时限", pair("南港工厂", stage="收货"), pair("北湖工厂"))
    raw = "南港和北湖分别查第2行和第3行"
    with pytest.raises(PlanningError):
        run(raw, pair("南港", row_no=3), pair("北湖", row_no=2))
    assert len(run(raw, pair("南港", row_no=2), pair("北湖", row_no=3))) == 2
    assert len(run("南港第2行和北湖的同一行", pair("南港", row_no=2), pair("北湖", row_no=2))) == 2
    assert (
        len(run("南港收货时限与北湖相同吗", pair("南港", stage="收货"), pair("北湖", stage="收货")))
        == 2
    )


@pytest.mark.parametrize("raw", ["用印申请手册表7全部内容", "表7的申请人应提交哪些资料？"])
def test_topic_or_role_not_a_stage(monkeypatch, raw):
    from types import SimpleNamespace

    docs = [
        SimpleNamespace(kb_id="kb", factory="北湖", version_id="v", topic="用印申请", kind="手册")
    ]
    monkeypatch.setattr(intent.knowledge, "list_visible_documents", lambda ctx: docs)
    monkeypatch.setattr(intent.knowledge, "table_stages", lambda *args: {"申请": {"时限", "材料"}})
    q = Subquery(text=raw, intent="lookup", kb_ids=["kb"], constraints={"table_no": 7})
    intent._bind_document_bases([q], None, ["kb"], raw)
    assert q.constraints.stage is None


def test_explicit_row_owns_missing_factory(monkeypatch):
    from types import SimpleNamespace

    docs = [SimpleNamespace(kb_id="kb", factory=f) for f in ("西山工厂", "东海工厂")]
    monkeypatch.setattr(intent.knowledge, "list_visible_documents", lambda ctx: docs)
    raw = "表8西山工厂第4行和东海工厂第6行"
    a = pair("西山工厂", table_no=8, row_no=4)
    b = item(
        {"table_no": {"op": "include", "values": [8]}, "row_no": {"op": "include", "values": [6]}},
        None,
        "表8第6行",
    )
    queries = run(raw, b, a)
    intent._bind_document_bases(queries, None, ["kb"], raw)
    assert queries[0].constraints.factory == "东海工厂"
    assert "东海工厂" in queries[0].scope_label
    for unclear in ("表8西山工厂和东海工厂第4、6行", "表8西山工厂第4行和东海工厂第4行"):
        with pytest.raises(PlanningError):
            intent._bind_document_bases(run(unclear, b, a), None, ["kb"], unclear)


@pytest.mark.parametrize(
    "raw",
    [
        "南港工厂和北湖工厂分别查第2、3行",
        "第2行和第3行分别对应南港工厂和北湖工厂",
        "第2、3行分别查南港工厂和北湖工厂",
    ],
)
def test_parallel_lists_preserve_order(raw):
    left, right = "南港工厂", "北湖工厂"
    assert len(run(raw, pair(right, row_no=3), pair(left, row_no=2))) == 2
    with pytest.raises(PlanningError):
        run(raw, pair(left, row_no=3), pair(right, row_no=2))


@pytest.mark.parametrize(
    "first,second", [("收货", "收货"), ("发货", "发货"), (None, "发货"), ("收货", None)]
)
@pytest.mark.parametrize("connector", ["和", "、"])
def test_partial_stage_coverage(first, second, connector):
    def target(factory, stage):
        return pair(factory, **({"stage": stage} if stage else {}))

    raw = f"南港工厂收货{connector}北湖工厂发货的时限"
    with pytest.raises(PlanningError):
        run(raw, target("南港工厂", first), target("北湖工厂", second))


def test_shared_row_is_not_changed_by_punctuation():
    raw = "南港工厂第2行，北湖工厂也查同一行"
    assert len(run(raw, pair("南港工厂", row_no=2), pair("北湖工厂", row_no=2))) == 2


def test_final_pairing_is_checked_after_repair(monkeypatch):
    from types import SimpleNamespace

    a, b = "南港工厂", "北湖工厂"
    docs = [SimpleNamespace(kb_id="kb", factory=f) for f in (a, b)]
    monkeypatch.setattr(intent.knowledge, "list_visible_documents", lambda ctx: docs)
    raw = "表3南港工厂第2行收货、北湖工厂第3行发货"

    def target(row, stage, text):
        fields = {"table_no": 3, "row_no": row, "stage": stage}
        return item({k: {"op": "include", "values": [v]} for k, v in fields.items()}, None, text)

    for first, second in [
        (target(2, "收货", "北湖收货"), target(3, "发货", "南港发货")),
        (target(2, "发货", "发货"), target(3, "收货", "收货")),
        (target(2, "收货", b + "收货"), target(3, "发货", a + "发货")),
    ]:
        qs = run(raw, first, second)
        with pytest.raises(PlanningError):
            intent._bind_document_bases(qs, None, ["kb"], raw)
    qs = run(raw, target(2, "收货", "收货"), target(3, "发货", "发货"))
    intent._bind_document_bases(qs, None, ["kb"], raw)
    assert [q.constraints.factory for q in qs] == [a, b]


def test_repeated_topic_does_not_hide_stage(monkeypatch):
    from types import SimpleNamespace

    doc = SimpleNamespace(kb_id="kb", factory="东区", version_id="v", topic="申请", kind="手册")
    monkeypatch.setattr(intent.knowledge, "list_visible_documents", lambda ctx: [doc])
    monkeypatch.setattr(intent.knowledge, "table_stages", lambda *args: {"申请": {"时限"}})
    q = Subquery(
        text="申请手册表3的申请时限", intent="lookup", kb_ids=["kb"], constraints={"table_no": 3}
    )
    intent._bind_document_bases([q], None, ["kb"], q.text)
    assert q.constraints.stage == "申请"


def test_shared_stage_with_paired_row_numbers():
    raw = "南港工厂第2行和北湖工厂第3行的收货时限"
    assert (
        len(
            run(
                raw,
                pair("南港工厂", row_no=2, stage="收货"),
                pair("北湖工厂", row_no=3, stage="收货"),
            )
        )
        == 2
    )


@pytest.mark.parametrize(
    "raw,fields",
    [
        ("南港和北湖都查表3第2行", {"table_no": 3, "row_no": 2}),
        ("南港和北湖都查第3行", {"row_no": 3}),
        ("南港和北湖的收货时限", {"stage": "收货"}),
    ],
)
def test_shared_fields_required_on_every_factory(raw, fields):
    with pytest.raises(PlanningError):
        run(raw, pair("南港", **fields), pair("北湖"))
    assert len(run(raw, pair("南港", **fields), pair("北湖", **fields))) == 2


@pytest.mark.parametrize(
    "raw", ["南港和北湖分别查收货和发货时限", "南港的收货时限和北湖的发货时限"]
)
def test_distinct_stages_never_reduced_to_one(raw):
    for stage in ("收货", "发货"):
        with pytest.raises(PlanningError):
            run(raw, pair("南港", stage=stage), pair("北湖", stage=stage))
    assert len(run(raw, pair("南港", stage="收货"), pair("北湖", stage="发货"))) == 2


def test_referenced_stage_shared_across_clauses():
    assert (
        len(run("南港收货，北湖的也一样", pair("南港", stage="收货"), pair("北湖", stage="收货")))
        == 2
    )


def test_parallel_stages_cannot_expand_into_unrequested_combinations():
    raw = "南港和北湖分别查收货和发货时限"
    targets = [pair(name, stage=stage) for name in ("南港", "北湖") for stage in ("收货", "发货")]
    both = item(
        {
            "factory": {"op": "include", "values": ["南港", "北湖"]},
            "stage": {"op": "include", "values": ["收货"]},
        },
        None,
    )
    with pytest.raises(PlanningError):
        run(raw, both, targets[1], targets[3])
    assert len(run(raw.replace("分别", "都"), both, targets[1], targets[3])) == 4
