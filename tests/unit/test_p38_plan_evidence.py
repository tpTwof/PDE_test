import pytest

from backend.chat.plan_evidence import validate_named_factories
from backend.chat.planning import PlanningError, resolve_plan
from backend.chat.schema import QueryPlanResult
from tests.unit.test_p38_planning import context, item, run


def select(key, base="q"):
    return item({"factory": {"op": "include", "candidate_ids": [key]}}, base)


@pytest.mark.parametrize("question", ["不要南区", "不查南区，北区要查", "南区不要，查北区"])
def test_negated_choice(question):
    assert run(question, select("b"))[0].constraints.factory == "北区"
    with pytest.raises(PlanningError):
        run(question, select("a"))


def test_incomplete_options_require_explicit_choice():
    with pytest.raises(PlanningError):
        run("全部", select("a"), ctx=context(complete=False))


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
    validate_named_factories("排除南区工厂，查询西区工厂", [], labels)
    with pytest.raises(PlanningError):
        validate_named_factories("西区工厂和南区工厂配送", [], labels)
