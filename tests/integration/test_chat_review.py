import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from backend.chat.nodes import answer, intent, router
from backend.chat.planning import PlanningError, resolve_plan
from backend.chat.schema import (
    MemorySummaryResult,
    PlannedSubquery,
    QueryConstraints,
    QueryPlanResult,
    RouterResult,
)
from backend.conversation import repository
from backend.core.config import settings
from backend.core.exceptions import Failure
from tests.integration.test_p34_intent_isolation import ask_parts
from tests.mock_llm import changes, previous_id


def test_local_evidence_stays_out_of_all_model_inputs(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = "内部原文只可阅读"
    original = marker + "甲" * 10001
    captures: dict[type, list[str]] = {
        QueryPlanResult: [],
        RouterResult: [],
        MemorySummaryResult: [],
    }

    async def capture(schema, instruction, payload):
        captures[schema].append(payload)
        if schema is RouterResult:
            return RouterResult(intent="business", confidence=1)
        if schema is MemorySummaryResult:
            return MemorySummaryResult(summary="已归档")
        return QueryPlanResult(
            subqueries=[
                PlannedSubquery(
                    base_query_id=previous_id(payload),
                    text="考勤管理作业手册申请流程",
                    intent="lookup",
                    kb_ids=["hr"],
                )
            ]
        )

    read = answer.knowledge.read_evidence
    verify = answer.knowledge.verify_access

    def long_evidence(context, ref):
        doc, evidence = read(context, ref)
        return doc, evidence.model_copy(update={"original": original})

    def read_only(context, refs, purpose):
        if purpose == "generate":
            raise Failure(404)
        return verify(context, refs, purpose)

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(settings, "router_llm_enabled", True)
    monkeypatch.setattr(settings, "router_llm_is_external", True)
    monkeypatch.setattr(intent, "structured", capture)
    monkeypatch.setattr(answer, "structured", capture)
    monkeypatch.setattr(router, "structured_router", capture)
    monkeypatch.setattr(answer.knowledge, "read_evidence", long_evidence)
    monkeypatch.setattr(answer.knowledge, "verify_access", read_only)
    cid = None
    for i in range(8):
        start, parts, _ = ask_parts(client, f"第{i}轮询问考勤", cid)
        cid = start["conversation_id"]
        assert parts[0]["status"] == "evidence_only"
        assert parts[0]["text"] == original[: answer.MAX_CONTEXT_CHARS]
    client.portal.call(answer.drain_memory_tasks)
    assert all(captures.values())
    assert all(marker not in payload for calls in captures.values() for payload in calls)
    assert "第0轮询问考勤" in captures[QueryPlanResult][7]
    assert "第0轮询问考勤" in captures[MemorySummaryResult][0]
    assert not answer._MEMORY_TASKS and not answer._LATEST
    assert not repository.save_memory_if_idle(cid, "stale", "过时摘要", 4)
    ask_parts(client, "最新问题", cid)
    assert "已归档" in captures[QueryPlanResult][-1]
    assert not intent._format_history_lines([AIMessage(content=marker)])


def test_shift_only_preserves_matching_structural_fields():
    old = QueryConstraints(table_no=1, row_no=2)
    plan = QueryPlanResult(
        subqueries=[
            PlannedSubquery(
                base_query_id=None, text="表1第2条", intent="lookup", constraints=changes(old)
            )
        ]
    )
    with pytest.raises(PlanningError):
        resolve_plan(plan, "第10章表12第21行", [], set())
    assert resolve_plan(plan, "表1第2条", [], set())[0].constraints == old


def test_excess_subqueries_request_clarification(client, monkeypatch):
    async def planner(*args):
        return QueryPlanResult(
            subqueries=[
                PlannedSubquery(base_query_id=None, text=str(i), intent="lookup") for i in range(4)
            ]
        )

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(intent, "structured", planner)
    _, parts, _ = ask_parts(client, "请解释四项规定")
    assert len(parts) == 1 and parts[0]["status"] == "clarify"
