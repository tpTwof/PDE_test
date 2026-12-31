import pytest

from backend.chat.plan_evidence import validate_named_factories
from backend.chat.planning import PlanningError, resolve_plan
from backend.chat.schema import QueryPlanResult, Subquery
from tests.unit.test_p38_planning import context, item, run


def select(key, base="q"):
    return item({"factory": {"op": "include", "candidate_ids": [key]}}, base)


@pytest.mark.parametrize("question", ["不要南区", "不查南区，北区要查", "南区不要，查北区"])
def test_negated_choice(question):
    assert run(question, select("b"))[0].constraints.factory == "北区"
    with pytest.raises(PlanningError):
        run(question, select("a"))


@pytest.mark.parametrize(
    "question",
    [
        "南区不用查",
        "南区不需要查",
        "南区先不查",
        "南区就算了",
        "南区别查",
        "南区之外的",
        "南区不用看",
        "暂时不用查询南区",
        "南区不在查询范围内",
        "南区除外",
        "排除南区",
        "不要看南区",
        "南区不要了",
        "请先别查看南区",
        "南区别查询了吧",
        "南区不用查看了",
    ],
)
def test_exclusion_checks_both_directions(question):
    exclude = item({"factory": {"op": "exclude", "candidate_ids": ["a"]}})
    assert run(question, exclude)[0].constraints.factory == "北区"
    with pytest.raises(PlanningError):
        run(question, select("a"))


@pytest.mark.parametrize(
    "question",
    [
        "只看南区",
        "南区不用审批吗",
        "南区不需要材料吗",
        "南区别的规定呢",
        "南区不含税的金额",
        "南区不需要查看原文，只要时限",
        "南区先不查金额，只问岗位",
        "南区不用看附件，给我摘要",
        "南区别选旧版本",
    ],
)
def test_negation_of_business_content_does_not_reverse_selection(question):
    assert run(question, select("a"))[0].constraints.factory == "南区"
    with pytest.raises(PlanningError):
        run(question, select("b"))


@pytest.mark.parametrize("action", ["分别查", "分别查询", "分别看", "特别关注并分别查看"])
def test_distributive_request_preserves_all_named_targets(action):
    raw = f"{action}南区和北区的时限"
    queries = run(raw, select("a"), select("b"))
    assert [q.constraints.factory for q in queries] == ["南区", "北区"]
    validate_named_factories(raw, queries, {"南区", "北区"})
    with pytest.raises(PlanningError):
        validate_named_factories(raw, queries[:1], {"南区", "北区"})


def test_negated_action_with_its_own_object_does_not_exclude_the_factory():
    validate_named_factories(
        "南港工厂不需要查看原文，只要时限", [factory_query("南港工厂")], {"南港工厂"}
    )


@pytest.mark.parametrize("question", ["南区、北区都不用查", "别选南区和北区", "南区与北区之外"])
def test_exclusion_applies_to_coordinated_candidates(question):
    ctx = context(selected=False)
    ctx["options"].append(
        dict(ctx["options"][0], id="c", label="中区", delta={"factory": "中区"}, versions={"c": 2})
    )
    exclude = item({"factory": {"op": "exclude", "candidate_ids": ["a", "b"]}})
    assert run(question, exclude, ctx=ctx)[0].constraints.factory == "中区"
    with pytest.raises(PlanningError):
        run(question, select("a"), select("b"), ctx=ctx)


def test_incomplete_options_require_explicit_choice():
    with pytest.raises(PlanningError):
        run("全部", select("a"), ctx=context(complete=False))


def test_incomplete_options_cannot_be_inverted_via_literal_value():
    choice = item({"factory": {"op": "include", "values": ["北区"]}})
    with pytest.raises(PlanningError):
        run("南区不用查，其余都查", choice, ctx=context(complete=False))
    explicit = run("南区不用查，只看北区", choice, ctx=context(complete=False))
    assert explicit[0].constraints.factory == "北区"


def test_two_bases_share_names_but_resolve_separately():
    plan = QueryPlanResult(subqueries=[select("a"), select("b", "second")])
    queries = resolve_plan(
        plan, "第一个查南区，第二个查北区", [context(), dict(context(), id="second")], {"kb"}
    )
    assert [q.constraints.factory for q in queries] == ["南区", "北区"]


@pytest.mark.parametrize(
    "change,text",
    [({}, "报销审批时限"), ({}, "报销表3的复核时限"), ({"stage": {"op": "clear"}}, "报销时限")],
)
def test_stage_replacement_cannot_be_lost(change, text):
    with pytest.raises(PlanningError):
        run("改查审批环节", item(change, text=text))


def test_full_factory_coverage_ignores_nested_and_excluded_names():
    labels = {"西区", "西区工厂", "南区工厂"}
    validate_named_factories("西区工厂配送", [], labels)
    validate_named_factories("排除南区工厂，查询西区工厂", [factory_query("西区工厂")], labels)
    with pytest.raises(PlanningError):
        validate_named_factories("西区工厂和南区工厂配送", [], labels)


def test_literal_name_wins_over_another_candidates_abbreviation():
    ctx = context(selected=False)
    ctx["options"][1].update(label="南区工厂", delta={"factory": "南区工厂"})
    assert run("只查南区", select("a"), ctx=ctx)[0].constraints.factory == "南区"
    assert run("只查南区工厂", select("b"), ctx=ctx)[0].constraints.factory == "南区工厂"


def factory_query(label):
    return Subquery(text="配送", intent="lookup", kb_ids=["kb"], constraints={"factory": label})


@pytest.mark.parametrize(
    "raw,selected",
    [
        ("排除南区工厂，只查西区工厂", ["西区工厂"]),
        ("西区工厂和北区工厂的配送，南区工厂不用查", ["西区工厂", "北区工厂"]),
        ("南区工厂、北区工厂都不查，只看西区工厂", ["西区工厂"]),
    ],
)
def test_initial_exclusion_requires_exact_positive_scope(raw, selected):
    labels = {"南区工厂", "北区工厂", "西区工厂"}
    valid = [factory_query(label) for label in selected]
    validate_named_factories(raw, valid, labels)
    for invalid in (
        valid[:-1],
        [factory_query("南区工厂")],
        valid + [factory_query("南区工厂")],
        valid + [factory_query(None)],
    ):
        with pytest.raises(PlanningError):
            validate_named_factories(raw, invalid, labels)


@pytest.mark.parametrize("factory", [None, "南区工厂", "北区工厂"])
def test_initial_exclusion_has_no_implicit_candidate_set(factory):
    with pytest.raises(PlanningError):
        validate_named_factories(
            "除了南区工厂，其他都查", [factory_query(factory)], {"南区工厂", "北区工厂"}
        )
