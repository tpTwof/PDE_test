import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import HumanMessage
from pydantic import SecretStr

from backend.chat.nodes import intent
from backend.chat.schema import QueryPlanResult, Selection, Subquery
from backend.core.config import settings
from backend.infrastructure import llm
from backend.knowledge_base.schema import KnowledgeBaseEntry

CATALOG = [KnowledgeBaseEntry(kb_id="kb", name="采购", scope="采购", examples=[])]


def test_json_redaction_keeps_structure(monkeypatch):
    role = SimpleNamespace(
        enabled=True,
        is_external=True,
        api_key=SecretStr("test"),
        model="test",
        base_url="",
        timeout=1,
    )
    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(llm, "_get_client", lambda **kwargs: SimpleNamespace(async_client=None))
    payload = {
        "question": "电话：123456789",
        "messages": ["abc@example.com"],
        "contexts": [{"base_query_id": "Q1", "text": "采购规则"}],
    }
    _, request = llm._request(
        role, QueryPlanResult, "test", json.dumps(payload, ensure_ascii=False)
    )
    content = request["messages"][-1]["content"]
    assert "123456789" not in content and "example.com" not in content
    assert json.loads(content)["contexts"] == payload["contexts"]


def test_invalid_plan_then_timeout_does_not_broaden(monkeypatch):
    monkeypatch.setattr(settings, "query_plan_mode", "contract")
    invalid = QueryPlanResult.model_validate(
        {
            "subqueries": [
                {
                    "base_query_id": None,
                    "text": "采购表2",
                    "intent": "lookup",
                    "constraints": {"stage": {"op": "include", "values": ["审核"]}},
                }
            ]
        }
    )
    planner = AsyncMock(side_effect=[invalid, TimeoutError()])
    monkeypatch.setattr(intent, "structured", planner)
    queries, _ = asyncio.run(intent._plan_queries_with_llm("采购表2", None, CATALOG, "", [], []))
    assert planner.await_count == 2 and queries[0].plan_invalid
    for call in planner.await_args_list:
        instruction = call.args[1]
        assert "当前没有候选" in instruction
        assert instruction.count(intent.QUERY_PLAN_CONTRACT) == 1
    assert "超时" in queries[0].clarify_prompt and not queries[0].kb_ids
    assert intent._fallback_subquery("采购表2、3", None, CATALOG)[0].plan_invalid


@pytest.fixture
def pending(monkeypatch):
    ctx = SimpleNamespace(can_send_query_externally=True)
    runtime = SimpleNamespace(context=ctx)
    options = [
        {
            "id": f"button-{v}",
            "label": v,
            "delta": {"factory": v},
            "versions": {v: 1},
            "refs": [{"evidence_id": v, "version_id": v, "revision": 1}],
            "external_allowed": False,
            "embedding_allowed": False,
        }
        for v in ("东区", "西区")
    ]
    query = Subquery(text="采购表2", intent="lookup", kb_ids=["kb"], constraints={"table_no": 2})
    item = {
        "id": "id123456789",
        "complete": True,
        "query": query.model_dump(),
        "epoch": 1,
        "options": options,
        "field": "factory",
        "prompt": "选择区域",
    }
    state = {
        "messages": [HumanMessage(content="全部")],
        "scoped_memory": True,
        "clarification_contexts": [item],
    }
    monkeypatch.setattr(intent, "recheck_turn", lambda ctx: None)
    monkeypatch.setattr(intent.knowledge, "list_visible_bases", lambda ctx: CATALOG)
    monkeypatch.setattr(
        intent.knowledge,
        "list_visible_documents",
        lambda ctx: [SimpleNamespace(version_id=o["label"], revision=1) for o in options],
    )
    monkeypatch.setattr(
        intent.knowledge,
        "allowed_groups",
        lambda ctx, groups, purpose: set(groups) if purpose == "read" else set(),
    )
    return runtime, state, item


def test_local_planner_never_exports_protected_scope(monkeypatch, pending):
    runtime, state, item = pending
    monkeypatch.setattr(
        intent, "model_role", lambda name: SimpleNamespace(enabled=True, is_external=False)
    )
    checks = []
    monkeypatch.setattr(
        intent.knowledge, "verify_access", lambda ctx, refs, purpose: checks.append(purpose)
    )

    async def planner(schema, instruction, payload):
        assert "当前没有候选" not in instruction
        assert "追问已有完整候选" in instruction
        assert "button-" not in payload and item["id"] not in payload
        (c,) = json.loads(payload)["contexts"]
        assert c["complete"] and len(c["candidates"]) == 2
        return schema.model_validate(
            {
                "subqueries": [
                    {
                        "base_query_id": c["base_query_id"],
                        "text": "采购表2",
                        "intent": "lookup",
                        "constraints": {"factory": {"op": "all"}},
                    }
                ]
            }
        )

    monkeypatch.setattr(intent, "structured", planner)
    result = asyncio.run(intent.analyze_intent(state, runtime))
    assert checks == ["read"] and len(result["queries"]) == 2
    assert all(
        q.local_only and q.embedding_restricted and q.base_query_id == item["id"]
        for q in result["queries"]
    )


def test_pending_source_revoked_rejects_button(monkeypatch, pending):
    runtime, state, item = pending
    item["query"]["source_refs"] = [{"evidence_id": "old", "version_id": "old", "revision": 1}]
    monkeypatch.setattr(intent.knowledge, "allowed_groups", lambda *args: set())
    with pytest.raises(ValueError):
        intent.validate_selection(
            state,
            Selection(clarification_id=item["id"], option_id=item["options"][0]["id"]),
            runtime.context,
        )


def test_document_title_is_corrected_without_broadening_unknown_numbers(monkeypatch):
    doc = SimpleNamespace(
        document_no="DD-2026-1", title="东区配送规范", topic="配送", kind="规范", kb_id="kb"
    )
    monkeypatch.setattr(intent.knowledge, "list_visible_documents", lambda ctx: [doc])

    def query(number):
        return Subquery(
            text="配送规范", intent="lookup", kb_ids=[], constraints={"document_no": number}
        )

    with pytest.raises(intent.PlanningError) as err:
        intent._bind_document_bases([query("配送规范")], None, ["kb"])
    assert "document_no" in err.value.correction
    known, unknown = query(doc.document_no), query("DD-2026-2")
    intent._bind_document_bases([known, unknown], None, ["kb"])
    assert known.kb_ids == ["kb"] and unknown.kb_ids == []


@pytest.mark.parametrize("corrected", [True, False])
@pytest.mark.parametrize("missing", ["second", "collapsed", "short"])
def test_first_turn_missing_named_factory_is_replanned(monkeypatch, corrected, missing):
    monkeypatch.setattr(intent, "recheck_turn", lambda ctx: None)
    factories = ["南港工厂", "待定工厂"]
    docs = [
        SimpleNamespace(factory=f, kb_id="kb", title=f, document_no=f, topic="配送", kind="手册")
        for f in factories
    ]
    monkeypatch.setattr(intent.knowledge, "list_visible_documents", lambda ctx: docs)

    def plan(complete):
        items = []
        for i, stage in enumerate(["收货", "发货"]):
            fields = {"stage": stage}
            if not i or complete:
                fields["factory"] = factories[i]
            items.append(
                {
                    "base_query_id": None,
                    "text": stage + "时限",
                    "intent": "lookup",
                    "kb_ids": ["kb"],
                    "constraints": {k: {"op": "include", "values": [v]} for k, v in fields.items()},
                }
            )
        if not complete and missing == "collapsed":
            items = [dict(items[0], constraints={})]
        elif not complete and missing == "short":
            items[1]["constraints"]["factory"] = {"op": "include", "values": ["待定"]}
        return QueryPlanResult(subqueries=items)

    planner = AsyncMock(side_effect=[plan(False), plan(corrected)])
    monkeypatch.setattr(intent, "structured", planner)
    queries, _ = asyncio.run(
        intent._plan_queries_with_llm(
            "南港工厂收货和待定工厂发货的时限",
            SimpleNamespace(),
            CATALOG,
            "",
            [],
            [
                {
                    "id": "old",
                    "field": None,
                    "prompt": None,
                    "query": Subquery(text="其他", intent="lookup", kb_ids=["kb"]).model_dump(),
                    "options": [],
                    "status": "answered",
                    "complete": True,
                }
            ]
            if missing == "collapsed"
            else [],
        )
    )
    assert planner.await_count == 2
    if corrected:
        assert [q.constraints.factory for q in queries] == factories
    else:
        assert len(queries) == 1 and queries[0].plan_invalid
