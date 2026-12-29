import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from backend.chat.nodes import intent
from backend.chat.prompts.templates import QUERY_PLAN, QUERY_PLAN_CONTRACT
from backend.chat.schema import QueryPlanResult
from backend.core.config import settings
from backend.knowledge_base.schema import KnowledgeBaseEntry


def plan(monkeypatch, response, mode="compact", *, attempts=1):
    seen = []

    async def structured(schema, instruction, payload):
        assert schema is QueryPlanResult
        seen.append((instruction, payload))
        return schema.model_validate(response)

    monkeypatch.setattr(settings, "query_plan_mode", mode)
    monkeypatch.setattr(intent, "structured", structured)
    queries, relation = asyncio.run(
        intent._plan_queries_with_llm(
            "表2审核要求是什么？",
            None,
            [KnowledgeBaseEntry(kb_id="a", name="甲", scope="操作流程", examples=[])],
            "已确认主题",
            [HumanMessage(content="甲工厂执行V10"), AIMessage(content="私密原文")],
            [],
        )
    )
    call = seen[0]
    assert len(seen) == attempts
    return queries, relation, call


def test_prompt_only_experiment_preserves_context(monkeypatch):
    data = {
        "subqueries": [
            {
                "base_query_id": None,
                "text": "表2操作流程",
                "constraints": {"table_no": {"op": "include", "values": [2]}},
                "intent": "lookup",
                "kb_ids": ["a"],
            }
        ]
    }
    runs = [plan(monkeypatch, data, m) for m in ("baseline", "contract", "compact")]
    assert runs[0][:2] == runs[1][:2] == runs[2][:2]
    assert len({r[2][1] for r in runs}) == 1
    text, payload = runs[2][2]
    assert QUERY_PLAN_CONTRACT in text and len(text) < len(QUERY_PLAN)
    assert "私密原文" not in payload and "甲工厂" in payload and "已确认主题" in payload


@pytest.mark.parametrize(
    "bad",
    [
        {"version": {"op": "include", "values": ["V1"]}},
        {"factory": {"op": "include", "values": ["甲工厂"]}},
        {"row_no": {"op": "include", "values": [3]}},
    ],
)
def test_only_explicit_constraints_from_current_scope(monkeypatch, bad):
    item = {
        "base_query_id": None,
        "text": "表2审核",
        "intent": "lookup",
        "constraints": {
            "stage": {"op": "include", "values": ["审核"]},
            "table_no": {"op": "include", "values": [2]},
        },
    }
    queries, relation, _ = plan(monkeypatch, {"subqueries": [item]})
    assert relation == "topic_shift"
    assert queries[0].constraints.model_dump(exclude_none=True) == {"stage": "审核", "table_no": 2}
    item["constraints"].update(bad)
    queries, _, _ = plan(monkeypatch, {"subqueries": [item]}, attempts=2)
    assert queries[0].plan_invalid and not queries[0].kb_ids
    item.update(constraints={}, kb_ids=["private"])
    queries, _, _ = plan(monkeypatch, {"subqueries": [item]}, attempts=2)
    assert queries[0].intent == "unclear" and not queries[0].kb_ids


@pytest.mark.parametrize("mode", ["baseline", "contract", "compact"])
def test_invalid_nesting_not_tolerated(monkeypatch, mode, caplog):
    item = {"base_query_id": None, "text": "untrusted", "intent": "unsupported"}
    queries, _, _ = plan(
        monkeypatch, {"clarify_prompt": None, "私密字段": 1, "subqueries": [item]}, mode, attempts=2
    )
    assert queries[0].intent == "lookup" and queries[0].constraints.table_no == 2
    assert "私密字段" not in caplog.text and "extra_forbidden" in caplog.text
    queries, _, _ = plan(monkeypatch, {"subqueries": [item] * 4}, mode)
    assert len(queries) == 1 and queries[0].intent == "unclear"
