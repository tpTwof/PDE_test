"""Exercise model projections, checkpoint reuse, retrieval and final citations together."""

import json

import pytest

from backend.chat.nodes import answer, intent
from backend.chat.schema import QueryPlanResult
from backend.core.config import settings
from tests.integration.test_p34_intent_isolation import ask_parts
from tests.mock_llm import mock_structured


@pytest.mark.parametrize("switch_after_selection", [False, True])
@pytest.mark.parametrize("omit_stage", [False, True])
def test_resolve_candidate_set_across_checkpoints(
    client, enable_mock_llm, monkeypatch, switch_after_selection, omit_stage
):
    monkeypatch.setattr(settings, "query_plan_mode", "contract")
    seen = []

    async def planner(schema, instruction, payload):
        assert schema is QueryPlanResult
        data = json.loads(payload)
        seen.append(data)
        if not data["contexts"]:
            plan = await mock_structured(schema, instruction, payload)
            if omit_stage:
                plan.subqueries[0].constraints.stage = None
            return plan
        (base,) = data["contexts"]
        change = {"op": "all"}
        if switch_after_selection:
            other = next(o for o in base["candidates"] if not o["selected"])
            change = {"op": "include", "candidate_ids": [other["candidate_id"]]}
        return schema.model_validate(
            {
                "subqueries": [
                    {
                        "base_query_id": base["base_query_id"],
                        "text": "考勤手册表1的申请时限是多久？",
                        "intent": "lookup",
                        "kb_ids": ["hr"],
                        "constraints": {"factory": change},
                    }
                ]
            }
        )

    async def stream(schema, instruction, payload, send):
        reply = await mock_structured(schema, instruction, payload)
        await send(reply.answer)
        return reply

    monkeypatch.setattr(intent, "structured", planner)
    monkeypatch.setattr(answer, "stream_structured", stream)
    start, parts, _ = ask_parts(client, "考勤手册表1的申请时限是多久？")
    cid = start["conversation_id"]
    original = parts[0]["clarification"]
    assert len(original["options"]) == 2
    if switch_after_selection:
        _, first, done = ask_parts(client, "两江工厂", cid)
        assert not done["active_clarification_ids"] and "3工作日" in first[0]["text"]
    _, result, done = ask_parts(
        client, "那未标注工厂的呢？" if switch_after_selection else "全部", cid
    )
    assert len(seen) == 2
    assert (
        set(seen[0])
        == set(seen[1])
        == {"question", "summary", "messages", "kb_catalog", "contexts"}
    )
    (context,) = seen[-1]["contexts"]
    assert context["constraints"]["table_no"] == 1 and context["constraints"]["stage"] == "申请"
    assert len(context["candidates"]) == 2 and context["complete"]
    assert not done["active_clarification_ids"]
    assert all(p["status"] == "answered" for p in result)
    if switch_after_selection:
        assert context["status"] == "answered" and context["base_query_id"] != original["id"]
        assert len(result) == 1 and "2工作日" in result[0]["text"]
        assert result[0]["citations"][0]["version_id"] != first[0]["citations"][0]["version_id"]
    else:
        assert len(result) == 2 and len({p["citations"][0]["version_id"] for p in result}) == 2
        by_factory = {
            opt["label"]: next(p["text"] for p in result if opt["label"] in p["text"])
            for opt in original["options"]
        }
        assert "2工作日" in by_factory["未标工厂"] and "3工作日" in by_factory["两江工厂"]
