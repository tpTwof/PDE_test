import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage

from backend.chat.nodes import answer, intent
from backend.chat.schema import QueryConstraints, Selection, Subquery
from backend.core.schema import new_id
from backend.knowledge_base.schema import (
    DocumentVersion,
    EvidenceRef,
    KnowledgeBaseEntry,
    RetrievalResult,
)


@pytest.fixture(autouse=True)
def contract_mode(monkeypatch):
    monkeypatch.setattr(intent.settings, "query_plan_mode", "contract")


@pytest.fixture
def scenario(monkeypatch):
    docs = {
        v: DocumentVersion(
            document_id=v,
            version_id=v,
            document_no=f"AA-2026-{v}",
            version="V5",
            revision=7,
            factory=f"站点{v}",
            topic="检修",
            kind="流程",
            title="检修流程",
            kb_id="ops",
        )
        for v in ("11", "12")
    }
    refs = [EvidenceRef(evidence_id=v, version_id=v, revision=7) for v in docs]
    catalog = [
        KnowledgeBaseEntry(kb_id=k, name=k, scope="业务", examples=[]) for k in ("ops", "sales")
    ]
    monkeypatch.setattr(intent, "recheck_turn", lambda ctx: None)
    kb = intent.knowledge
    monkeypatch.setattr(kb, "verify_access", lambda ctx, refs, purpose: None)
    monkeypatch.setattr(kb, "list_visible_bases", lambda ctx: catalog)
    monkeypatch.setattr(kb, "list_visible_documents", lambda ctx: list(docs.values()))
    monkeypatch.setattr(kb, "allowed_groups", lambda ctx, groups, purpose: set(groups))
    monkeypatch.setattr(kb, "read_evidence", lambda ctx, ref: (docs[ref.version_id], None))
    runtime = SimpleNamespace(context=SimpleNamespace(can_send_query_externally=True))
    question = "检修流程表3的周期"
    q = Subquery(
        text=question, intent="lookup", kb_ids=["ops"], constraints=QueryConstraints(table_no=3)
    )
    state = {
        "turn_id": "first",
        "messages": [HumanMessage(content=question)],
        "queries": [q],
        "retrievals": {1: RetrievalResult(mode="exact", refs=refs)},
        "topic_epoch": 1,
        "scoped_memory": True,
    }
    state.update(answer.evaluate_evidence(state, runtime))
    state.update(asyncio.run(answer.finish(state, runtime)))
    state.update(turn_id="next", messages=[HumanMessage(content="站点11")])
    return state, runtime, docs


@pytest.mark.parametrize("interlude", [False, True])
def test_choice_preserves_scope(scenario, monkeypatch, interlude):
    state, runtime, _ = scenario
    calls = []

    async def planner(schema, instruction, payload):
        calls.append(payload)
        return schema.model_validate(
            {
                "subqueries": [{"base_query_id": None, "intent": "chitchat", "text": "闲聊"}],
            }
        )

    monkeypatch.setattr(intent, "structured", planner)
    if interlude:
        state["messages"] = [HumanMessage(content="聊聊天")]
        state.update(asyncio.run(intent.analyze_intent(state, runtime)))
        state.update(answer.evaluate_evidence(state, runtime))
        state.update(asyncio.run(answer.finish(state, runtime)))
        state["messages"] = [HumanMessage(content="站点11")]
    result = asyncio.run(intent.analyze_intent(state, runtime))
    (q,) = result["queries"]
    assert len(calls) == int(interlude)
    assert q.kb_ids == ["ops"] and q.text == "检修流程表3的周期"
    assert q.constraints == QueryConstraints(table_no=3, factory="站点11")
    assert q.pinned_versions == {"11": 7}


@pytest.mark.parametrize("recover", [True, False])
def test_invalid_follow_up_never_fans_out(scenario, monkeypatch, recover):
    state, runtime, _ = scenario
    state["messages"] = [HumanMessage(content="站点12的第2行")]
    calls = []

    async def planner(schema, instruction, payload):
        calls.append(instruction)
        result = {
            "subqueries": [
                {
                    "intent": "lookup",
                    "text": "站点12检修流程表3第2行",
                    "base_query_id": json.loads(payload)["contexts"][0]["base_query_id"],
                    "constraints": {
                        "factory": {"op": "include", "values": ["站点12"]},
                        "row_no": {"op": "include", "values": [2]},
                    },
                }
            ]
        }
        if not recover or len(calls) == 1:
            result.update(clarify_prompt="私有内容")
        return schema.model_validate(result)

    monkeypatch.setattr(intent, "structured", planner)
    result = asyncio.run(intent.analyze_intent(state, runtime))
    (q,) = result["queries"]
    assert len(calls) == 2 and "私有内容" not in calls[-1]
    if recover:
        assert q.kb_ids == ["ops"] and q.pinned_versions == {"12": 7}
        assert q.constraints == QueryConstraints(table_no=3, factory="站点12", row_no=2)
    else:
        assert q.intent == "unclear" and q.plan_invalid
        assert result["clarification_contexts"] == state["clarification_contexts"]


def test_ambiguous_choice_and_single_consumption(scenario):
    state, runtime, _ = scenario
    first = state["clarification_contexts"][0]
    other = deepcopy(first)
    other["id"] = new_id()
    other["query"]["part_no"] = 2
    other["query"]["text"] = "另一项检修"
    state["clarification_contexts"].append(other)
    result = asyncio.run(intent.analyze_intent(state, runtime))
    assert result["queries"][0].intent == "unclear"
    state["selection"] = Selection(
        clarification_id=other["id"], option_id=other["options"][0]["id"]
    )
    result = asyncio.run(intent.analyze_intent(state, runtime))
    assert result["queries"][0].text == "另一项检修"
    state.update(result)
    assert answer.evaluate_evidence(state, runtime)["clarification_contexts"] == [first]


def test_invalid_selection_and_legacy_isolation(scenario):
    state, runtime, docs = scenario
    c = state["clarification_contexts"][0]
    selection = Selection(clarification_id=c["id"], option_id=c["options"][0]["id"])
    intent.validate_selection(state, selection, runtime.context)
    state.update(selection=selection, messages=[HumanMessage(content="站点12")])
    assert asyncio.run(intent.analyze_intent(state, runtime))["queries"][0].plan_invalid
    docs["11"].revision += 1
    with pytest.raises(ValueError):
        intent.validate_selection(state, selection, runtime.context)
    del state["clarification_contexts"]
    assert asyncio.run(intent.analyze_intent(state, runtime))["queries"][0].plan_invalid
    del state["scoped_memory"]
    assert not intent._current_contexts(state, runtime.context)


def test_restricted_candidate_is_local_even_when_permission_later_expands(scenario):
    state, runtime, _ = scenario
    c = state["clarification_contexts"][0]
    c["options"][0]["external_allowed"] = False
    (q,) = asyncio.run(intent.analyze_intent(state, runtime))["queries"]
    assert q.local_only and q.pinned_versions == {"11": 7}
    state["messages"] = [HumanMessage(content="站点11的其他要求")]
    assert asyncio.run(intent.analyze_intent(state, runtime))["queries"][0].plan_invalid


def test_unrelated_revocation_keeps_candidate_reply_offline(scenario, monkeypatch):
    state, runtime, _ = scenario
    state.update(last_visible_kb_ids=["ops", "sales", "other"], memory_summary="旧摘要")
    monkeypatch.setattr(intent, "structured", lambda *args: pytest.fail("unexpected planner"))
    result = asyncio.run(intent.analyze_intent(state, runtime))
    assert result["queries"][0].plan_invalid and result["local_only"]
    assert not result["clarification_contexts"] and not result["memory_summary"]


@pytest.mark.parametrize("legacy", [True, False])
def test_unknown_source_resets_without_blocking_next_topic(scenario, monkeypatch, legacy):
    state, runtime, _ = scenario
    if legacy:
        del state["clarification_contexts"]
    else:
        state["clarification_contexts"][0]["query"]["local_only"] = True
    state.update(memory_summary="旧摘要", messages=[HumanMessage(content="保密补充")])
    calls = []

    async def planner(schema, instruction, payload):
        calls.append(payload)
        return schema.model_validate(
            {
                "subqueries": [
                    {
                        "base_query_id": None,
                        "text": "合同报价",
                        "intent": "lookup",
                        "kb_ids": ["sales"],
                    }
                ],
            }
        )

    monkeypatch.setattr(intent, "structured", planner)
    state.update(asyncio.run(intent.analyze_intent(state, runtime)))
    assert state["queries"][0].plan_invalid and not calls
    assert not state["clarification_contexts"] and not state["memory_summary"]
    state.update(answer.evaluate_evidence(state, runtime))
    state.update(asyncio.run(answer.finish(state, runtime)))
    state["messages"].append(HumanMessage(content="合同报价"))
    result = asyncio.run(intent.analyze_intent(state, runtime))
    assert result["queries"][0].kb_ids == ["sales"] and len(calls) == 1
    assert all(term not in calls[0] for term in ("保密补充", "旧摘要", "站点11"))


def test_authorized_free_topic_shift_skips_restricted_option(scenario, monkeypatch):
    state, runtime, _ = scenario
    state["clarification_contexts"][0]["options"][0]["external_allowed"] = False
    state["messages"] = [HumanMessage(content="查询报价")]

    attempts = []

    async def planner(schema, instruction, payload):
        attempts.append(instruction)
        assert "站点11" not in payload and "站点12" in payload
        return schema.model_validate(
            {
                "subqueries": [
                    {
                        "base_query_id": None,
                        "text": "查询报价",
                        "intent": "lookup",
                        "kb_ids": ["sales"],
                        "constraints": {"table_no": {"op": "include", "values": [3]}}
                        if len(attempts) == 1
                        else {},
                    }
                ],
            }
        )

    monkeypatch.setattr(intent, "structured", planner)
    result = asyncio.run(intent.analyze_intent(state, runtime))
    assert len(attempts) == 2
    assert not result["clarification_contexts"] and not result["local_only"]
    assert result["queries"][0].constraints == QueryConstraints()


@pytest.mark.parametrize("click", [True, False])
def test_checkpoint_selection_replay_and_stale(client, click):
    def post(body, key):
        return client.post("/api/v1/turns", headers={"Idempotency-Key": key}, json=body)

    def events(response):
        assert response.status_code == 200
        return {
            f.splitlines()[0][7:]: json.loads(f.splitlines()[1][6:])
            for f in response.text.strip().split("\n\n")
        }

    initial = events(post({"question": "考勤手册表1"}, new_id()))
    clarification = initial["part"]["clarification"]
    cid = initial["start"]["conversation_id"]
    path = f"/api/v1/conversations/{cid}/turns"
    assert client.get(path).json()["active_clarification_ids"] == [clarification["id"]]
    assert initial["done"]["active_clarification_ids"] == [clarification["id"]]
    opt = clarification["options"][0]
    body = {"conversation_id": initial["start"]["conversation_id"], "question": opt["label"]}
    if click:
        body["selection"] = {"clarification_id": clarification["id"], "option_id": opt["id"]}
    key = new_id()
    first = events(post(body, key))
    assert first["part"]["status"] == "evidence_only"
    assert first["part"]["citations"]
    assert not first["done"]["active_clarification_ids"]
    assert not client.get(path).json()["active_clarification_ids"]
    assert events(post(body, key))["part"] == first["part"]
    if click:
        assert post(body, new_id()).status_code == 409
        changed = {**body, "selection": {**body["selection"], "option_id": new_id()}}
        assert post(changed, key).status_code == 409
        other = events(post({"question": "考勤手册表1"}, new_id()))
        foreign = {**body, "conversation_id": other["start"]["conversation_id"]}
        assert post(foreign, new_id()).status_code == 409
