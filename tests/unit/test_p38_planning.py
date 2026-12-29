import pytest
from pydantic import ValidationError

from backend.chat.planning import PlanningError, has_multiple_identifiers, resolve_plan
from backend.chat.schema import QueryPlanResult, Subquery


def context(*, complete=True, selected=True):
    options = [
        {
            "id": key,
            "label": label,
            "delta": {"factory": label},
            "versions": {key: 2},
            "external_allowed": True,
            "embedding_allowed": False,
            "refs": [{"evidence_id": key, "version_id": key, "revision": 2}],
        }
        for key, label in [("a", "南区"), ("b", "北区")]
    ]
    q = Subquery(
        text="报销表3的复核时限",
        intent="lookup",
        kb_ids=["kb"],
        constraints={"table_no": 3, "stage": "复核", "factory": "南区" if selected else None},
        pinned_versions={"a": 2} if selected else {},
    )
    return {"id": "q", "query": q.model_dump(), "options": options, "complete": complete}


def item(changes, base="q", text="报销时限"):
    return {"base_query_id": base, "text": text, "intent": "lookup", "constraints": changes}


def run(question, *items, ctx=None):
    return resolve_plan(
        QueryPlanResult(subqueries=list(items)), question, [ctx or context()], {"kb"}
    )


def test_single_switch_rebinds_without_literal_label():
    (q,) = run("北边的片区呢", item({"factory": {"op": "include", "candidate_ids": ["b"]}}))
    assert q.constraints.factory == "北区" and q.constraints.table_no == 3
    assert q.constraints.stage == "复核" and q.kb_ids == ["kb"]
    assert q.pinned_versions == {"b": 2} and q.source_refs[0].version_id == "b"
    assert q.embedding_restricted and not q.local_only


def test_complete_scope_and_exclusion():
    a, b = run("都查", item({"factory": {"op": "all"}}), ctx=context(selected=False))
    assert a.scope_label and b.scope_label and a.scope_label != b.scope_label
    assert [a.pinned_versions, b.pinned_versions] == [{"a": 2}, {"b": 2}]
    assert [a.part_no, b.part_no] == [1, 2]
    (remaining,) = run("排除南区", item({"factory": {"op": "exclude", "candidate_ids": ["a"]}}))
    assert remaining.constraints.factory == "北区"
    assert "北区" in remaining.scope_label and "南区" not in remaining.scope_label


def test_clear_and_replace_remove_old_version():
    (q,) = run("解除区域限制", item({"factory": {"op": "clear"}}))
    assert q.constraints.factory is None and not q.pinned_versions
    (q,) = run("换成西区", item({"factory": {"op": "include", "values": ["西区"]}}))
    assert q.constraints.factory == "西区" and not q.pinned_versions


def test_mixed_scope_and_multiple_tables():
    assert has_multiple_identifiers("表1、2")
    assert not has_multiple_identifiers("表1第2行")
    a, b, c = run(
        "再查表1、2，还有采购标准",
        item({"table_no": {"op": "include", "values": [1, 2]}}, text="报销表1、2"),
        item({}, None, "采购标准"),
    )
    assert [q.constraints.table_no for q in [a, b, c]] == [1, 2, None]
    assert a.pinned_versions == b.pinned_versions == {"a": 2}
    assert not c.pinned_versions and c.constraints.factory is None


@pytest.mark.parametrize(
    "question,changes",
    [
        ("南区", {"factory": {"op": "include", "candidate_ids": ["b"]}}),
        ("北区", {}),
        ("北区", {"factory": {"op": "include", "candidate_ids": ["unknown"]}}),
        ("北区", {"stage": {"op": "include", "candidate_ids": ["b"]}}),
        ("都查", {"factory": {"op": "all"}}),
        ("表1", {}),
        ("表11", {"table_no": {"op": "include", "values": [1]}}),
        ("表1", {"table_no": {"op": "include", "values": ["1"]}}),
        ("审核", {"stage": {"op": "include", "values": [1]}}),
        ("审核", {"stage": {"op": "include", "values": ["办结"]}}),
        (
            "表1、2申请和审核",
            {
                "table_no": {"op": "include", "values": [1, 2]},
                "stage": {"op": "include", "values": ["申请", "审核"]},
            },
        ),
        (
            "表1、2、3、4、5、6、7、8、9",
            {"table_no": {"op": "include", "values": list(range(1, 10))}},
        ),
    ],
)
def test_reject_unverified_plan(question, changes):
    with pytest.raises(PlanningError):
        run(question, item(changes), ctx=context(complete=False))


def test_reject_unbound_or_conflicting_question():
    with pytest.raises(PlanningError):
        run("都查", item({}), ctx={**context(selected=False), "field": "factory", "options": []})
    with pytest.raises(PlanningError):
        run("继续", item({}, "expiry"))
    with pytest.raises(PlanningError):
        run("继续", item({}), ctx=context(selected=False))
    with pytest.raises(PlanningError):
        run("继续", item({}, text="报销表5"))
    with pytest.raises(PlanningError):
        run("北区", item({"factory": {"op": "include", "candidate_ids": ["b"]}}, text="南区报销"))


@pytest.mark.parametrize(
    "fields",
    [
        {"text": "主题", "intent": "lookup"},
        item({"stage": "申请"}),
        item({"stage": {"op": "all", "values": ["审核"]}}),
        item({"stage": {"op": "include", "values": ["审核"], "candidate_ids": ["a"]}}),
        {**item({}), "clarify_prompt": "补充条件"},
    ],
)
def test_contract_rejects_ambiguous_output(fields):
    with pytest.raises(ValidationError):
        QueryPlanResult(subqueries=[fields])


@pytest.mark.parametrize(
    "change",
    [
        {"op": "include", "candidate_ids": ["a", "b"]},
        {"op": "include", "values": ["南区", "南"]},
        {"op": "include", "values": ["南"]},
        {"op": "all"},
        {"op": "clear"},
    ],
)
def test_explicit_candidate_blocks_expansion(change):
    with pytest.raises(PlanningError):
        run("南区", item({"factory": change}))


def test_factory_short_name_resolves_only_unique_option():
    ctx = context()
    opt = ctx["options"][1]
    opt["label"] = opt["delta"]["factory"] = "北区工厂"
    plan = item({"factory": {"op": "include", "values": ["北区"]}}, text="北区报销")
    (q,) = run("查北区", plan, ctx=ctx)
    assert q.constraints.factory == "北区工厂" and q.pinned_versions == {"b": 2}
    ctx["options"].append(
        {**opt, "id": "duplicate", "label": "北 区", "delta": {"factory": "北 区"}}
    )
    with pytest.raises(PlanningError):
        run("查北区", plan, ctx=ctx)


def test_no_partial_rewrite_of_multiple_values():
    with pytest.raises(PlanningError):
        run("表1、2", item({"table_no": {"op": "include", "values": [1, 2]}}, text="报销表1"))
    with pytest.raises(PlanningError):
        run("均查", item({"factory": {"op": "all"}}, text="南区报销"))
    a, b = run("表1、2", item({"table_no": {"op": "include", "values": [1, 2]}}, text="报销"))
    assert "表号 1" in a.scope_label and "表号 2" in b.scope_label


def test_mixed_plan_does_not_disable_identifier_guard():
    with pytest.raises(PlanningError):
        run("你好，查表1", item({}, None), {**item({}, None, "你好"), "intent": "greeting"})


def test_stage_change_needs_no_candidate():
    ctx = {**context(), "options": [], "field": None}
    (q,) = run(
        "改查签收",
        item({"stage": {"op": "include", "values": ["签收"]}}, text="报销签收时限"),
        ctx=ctx,
    )
    assert q.constraints.stage == "签收" and q.constraints.table_no == 3


def test_exclusions_are_structured_without_negative_query_terms():
    changes = {"factory": {"op": "exclude", "candidate_ids": ["b"]}}
    with pytest.raises(PlanningError, match="排除") as error:
        run("不查北区", item(changes, text="除北区以外的报销时限"))
    assert "exclude" in error.value.correction and "exclude" not in str(error.value)
    (q,) = run("不查北区", item(changes, text="报销时限"))
    assert q.constraints.factory == "南区" and q.pinned_versions == {"a": 2}
    a, b = run("南区和北区都要", item({"factory": {"op": "all"}}))
    assert [a.constraints.factory, b.constraints.factory] == ["南区", "北区"]


def test_partial_exclusion_cannot_restore_excluded_candidates():
    ctx = context()
    ctx["options"].append(
        {
            **ctx["options"][0],
            "id": "c",
            "label": "西区",
            "delta": {"factory": "西区"},
            "versions": {"c": 2},
        }
    )
    with pytest.raises(PlanningError):
        run("不查南区和北区", item({"factory": {"op": "exclude", "candidate_ids": ["a"]}}), ctx=ctx)
    (q,) = run(
        "不查南区和北区", item({"factory": {"op": "exclude", "candidate_ids": ["a", "b"]}}), ctx=ctx
    )
    assert q.constraints.factory == "西区"


@pytest.mark.parametrize(
    "question",
    [
        "南区查表4，北区查表8",
        "南区查表4，表8查北区",
        "表4查南区，表8查北区",
        "南 区 的 表 4 和北区的表 8",
    ],
)
def test_explicit_factory_table_pairs_must_match(question):
    def pair(candidate, table):
        return item(
            {
                "factory": {"op": "include", "candidate_ids": [candidate]},
                "table_no": {"op": "include", "values": [table]},
            }
        )

    with pytest.raises(PlanningError, match="工厂与表号"):
        run(question, pair("a", 8), pair("b", 4))
    with pytest.raises(PlanningError, match="工厂与表号"):
        run(question, pair("a", 4), pair("b", 8), pair("a", 8))
    first, second = run(question, pair("b", 8), pair("a", 4))
    assert first.constraints.factory == "北区" and first.constraints.table_no == 8
    assert second.constraints.factory == "南区" and second.constraints.table_no == 4


@pytest.mark.parametrize("question", ["南区查申请，北区查审批", "申请查南区，北区查审批"])
def test_explicit_factory_stage_pairs_must_match(question):
    def pair(candidate, stage):
        return item(
            {
                "factory": {"op": "include", "candidate_ids": [candidate]},
                "stage": {"op": "include", "values": [stage]},
            }
        )

    with pytest.raises(PlanningError, match="工厂与环节"):
        run(question, pair("a", "审批"), pair("b", "申请"))
    with pytest.raises(PlanningError, match="工厂与环节"):
        run(question, pair("a", "申请"), pair("b", "审批"), pair("a", "审批"))
    a, b = run(question, pair("a", "申请"), pair("b", "审批"))
    assert a.constraints.factory == "南区" and a.constraints.stage == "申请"
    assert b.constraints.factory == "北区" and b.constraints.stage == "审批"


def test_clear_cannot_excuse_another_target_missing_table():
    clear = item(
        {"factory": {"op": "include", "candidate_ids": ["a"]}, "table_no": {"op": "clear"}}
    )
    other = {"factory": {"op": "include", "candidate_ids": ["b"]}}
    question = "南区不限制表号，北区查表8"
    with pytest.raises(PlanningError, match="遗漏了表号"):
        run(question, clear, item(other))
    first, second = run(
        question, clear, item({**other, "table_no": {"op": "include", "values": [8]}})
    )
    assert first.constraints.table_no is None and second.constraints.table_no == 8


def test_exclusion_only_excuses_removed_document():
    ctx = context(selected=False)
    ctx["field"] = "document_no"
    for option, number in zip(ctx["options"], ["XX-2020-1", "XX-2020-2"], strict=True):
        option.update(label=number, delta={"document_no": number})
    excluded = item({"document_no": {"op": "exclude", "candidate_ids": ["a"]}})
    with pytest.raises(PlanningError, match="遗漏了文件编号"):
        run("排除XX-2020-1，另查XX-2020-3", excluded, ctx=ctx)
    (q,) = run("排除XX-2020-1", excluded, ctx=ctx)
    assert q.constraints.document_no == "XX-2020-2"
