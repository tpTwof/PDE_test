from types import SimpleNamespace

import pytest

from backend.chat import query_context as history
from backend.chat.planning import PlanningError, resolve_plan
from backend.chat.schema import QueryConstraints, QueryPlanResult, Subquery
from backend.conversation.schema import DraftAnswerPart
from backend.knowledge_base.schema import EvidenceRef


@pytest.fixture
def scope(monkeypatch):
    ctx = SimpleNamespace(can_send_query_externally=True)
    revisions = {"east": 3, "west": 5, "answer": 1}
    exportable = {"east", "west"}

    def allowed(ctx, groups, purpose):
        return {
            key
            for key, refs in groups.items()
            if all(
                revisions.get(r.version_id) == r.revision
                and (purpose == "read" or r.version_id in exportable)
                for r in refs
            )
        }

    monkeypatch.setattr(history.knowledge, "allowed_groups", allowed)
    refs = {
        key: EvidenceRef(evidence_id=f"fragment-{key}", version_id=key, revision=rev)
        for key, rev in revisions.items()
    }
    original = Subquery(
        text="巡检表3的负责人",
        intent="lookup",
        kb_ids=["ops"],
        constraints=QueryConstraints(table_no=3),
    )
    pending = {
        "id": "pick",
        "complete": True,
        "epoch": 2,
        "query": original.model_dump(),
        "field": "factory",
        "prompt": "选择东区或西区",
        "options": [
            {
                "id": f"option-{key}",
                "label": label,
                "delta": {"factory": label},
                "refs": [refs[key].model_dump()],
                "versions": {key: revisions[key]},
                "external_allowed": True,
            }
            for key, label in [("east", "东区"), ("west", "西区")]
        ],
    }
    selected = original.model_copy(
        update={
            "base_query_id": "pick",
            "constraints": QueryConstraints(table_no=3, factory="东区"),
            "source_refs": [refs["east"]],
            "pinned_versions": {"east": 3},
        }
    )
    state = {
        "scoped_memory": True,
        "topic_epoch": 2,
        "turn_id": "second",
        "resolved_contexts": [pending],
        "queries": [selected],
        "parts": [DraftAnswerPart(text="负责人", status="answered", refs=[refs["answer"]])],
    }
    state["query_contexts"] = history.remember(state, ctx)
    return state, ctx, revisions, exportable


def test_legacy_candidates_allow_explicit_choice_but_not_full_scope(scope):
    state, ctx, _, _ = scope
    (pending,) = state["resolved_contexts"]
    pending.pop("complete")
    state["query_contexts"] = []
    state["query_contexts"] = history.remember(state, ctx)
    for context in history.for_planner([pending, *history.available(state, ctx)], ctx):
        assert not context["complete"]
        candidate = context["options"][1]["id"]

        def plan(change, context=context):
            return QueryPlanResult.model_validate(
                {
                    "subqueries": [
                        {
                            "base_query_id": context["id"],
                            "text": "巡检表3的负责人",
                            "intent": "lookup",
                            "constraints": {"factory": change},
                        }
                    ]
                }
            )

        selected = plan({"op": "include", "candidate_ids": [candidate]})
        (q,) = resolve_plan(selected, "西区", [context], {"ops"})
        assert q.pinned_versions == {"west": 5}
        for change in ({"op": "all"}, {"op": "exclude", "candidate_ids": [candidate]}):
            with pytest.raises(PlanningError, match="范围不完整"):
                resolve_plan(plan(change), "其余", [context], {"ops"})


def test_completed_selection_has_fresh_ids_and_no_evidence_in_prompt(scope):
    state, ctx, _, _ = scope
    ready = history.for_planner(history.available(state, ctx), ctx)
    (item,) = history.project(ready)
    assert item["status"] == "answered" and item["base_query_id"] != "pick"
    assert item["constraints"] == {"factory": "东区", "table_no": 3}
    assert item["complete"] and [o["selected"] for o in item["candidates"]] == [True, False]
    assert all(set(o) == {"candidate_id", "label", "selected"} for o in item["candidates"])
    assert all(k not in str(item) for k in ("fragment-", "option-", "source_refs", "versions"))


@pytest.mark.parametrize("key", ["answer", "east", "west"])
def test_stale_revision_invalidates_entire_scope(scope, key):
    state, ctx, revisions, _ = scope
    revisions[key] += 1
    assert history.available(state, ctx) == []


def test_hidden_option_blocks_full_scope_operations_and_prompt(scope):
    state, ctx, _, exportable = scope
    exportable.remove("west")
    contexts = state["resolved_contexts"] + history.available(state, ctx)
    pending, answered = history.project(history.for_planner(contexts, ctx))
    for item in (pending, answered):
        assert not item["complete"] and "西区" not in str(item)
        assert len(item["candidates"]) == 1
    assert len(contexts[0]["options"]) == 2
    exportable.clear()
    assert history.for_planner(history.available(state, ctx), ctx) == []


def test_local_only_history_is_not_exported_after_permission_change(scope):
    state, ctx, _, _ = scope
    ctx.can_send_query_externally = False
    state["query_contexts"] = history.remember(state, ctx)[-1:]
    ctx.can_send_query_externally = True
    assert history.available(state, ctx)
    assert history.for_planner(history.available(state, ctx), ctx) == []
    state["query_contexts"][0].pop("answer_refs")
    assert not history.available(state, ctx)


def test_failed_followup_preserves_scope_until_topic_change(scope):
    state, ctx, _, _ = scope
    state["queries"][0].base_query_id = state["query_contexts"][0]["id"]
    state["parts"][0] = DraftAnswerPart(text="请确认", status="clarify")
    assert history.remember(state, ctx) == state["query_contexts"]
    state["topic_epoch"] += 1
    assert history.available(state, ctx) == history.remember(state, ctx) == []


def test_only_explicitly_linked_answer_is_replaced_and_history_is_bounded(scope):
    state, ctx, _, _ = scope
    first = state["query_contexts"][0]
    query = state["queries"][0]
    query.base_query_id = None
    state["query_contexts"] = history.remember(state, ctx)
    second = state["query_contexts"][1]
    query.base_query_id = first["id"]
    state["query_contexts"] = history.remember(state, ctx)
    assert state["query_contexts"][0] == second
    assert len(state["query_contexts"][1]["options"]) == 2
    query.base_query_id = None
    for _ in range(history.MAX_CONTEXTS):
        state["query_contexts"] = history.remember(state, ctx)
    assert len(state["query_contexts"]) == history.MAX_CONTEXTS
    assert second not in state["query_contexts"]


def test_query_without_external_answer_evidence_can_be_reused(scope):
    state, ctx, _, _ = scope
    state["query_contexts"] = []
    state["queries"] = [Subquery.model_validate(state["resolved_contexts"][0]["query"])]
    state["parts"][0].status = "evidence_only"
    state["query_contexts"] = history.remember(state, ctx)
    (item,) = history.project(history.for_planner(history.available(state, ctx), ctx))
    assert item["constraints"] == {"table_no": 3}
    assert "answer_refs" not in item and "fragment-" not in str(item)


@pytest.mark.parametrize(
    ("field", "old", "new"),
    [
        ("document_no", "OP-2026-001", "OP-2026-002"),
        ("document_no", "OP-2026-001", None),
        ("version", None, "V2"),
        ("version", "V1", "V2"),
        ("version", "V1", None),
        ("factory", "东区", None),
        ("factory", "东区", "北区"),
        ("factory", "东区", "西区"),  # Known label, but not bound to its original revision.
    ],
)
def test_changed_document_scope_drops_obsolete_candidates(scope, field, old, new):
    state, ctx, _, _ = scope
    (base,) = state["query_contexts"]
    base["query"]["constraints"][field] = old
    query = state["queries"][0]
    query.base_query_id = base["id"]
    query.constraints = query.constraints.model_copy(update={field: new})
    # Even if a candidate is selected again, an additional document change invalidates it.
    if field == "factory":
        query.pinned_versions = {}
    (updated,) = history.remember(state, ctx)
    assert updated["options"] == [] and updated["field"] is None
    assert updated["query"]["constraints"][field] == new


def test_switching_to_verified_candidate_preserves_siblings(scope):
    state, ctx, _, _ = scope
    (base,) = state["query_contexts"]
    west = base["options"][1]
    query = state["queries"][0]
    query.base_query_id = base["id"]
    query.constraints = QueryConstraints(factory="西区", table_no=4)
    query.pinned_versions = west["versions"]
    query.source_refs = [EvidenceRef.model_validate(r) for r in west["refs"]]
    state["query_contexts"] = history.remember(state, ctx)
    (item,) = history.project(history.for_planner(history.available(state, ctx), ctx))
    assert item["constraints"] == {"factory": "西区", "table_no": 4}
    assert [c["selected"] for c in item["candidates"]] == [False, True]
