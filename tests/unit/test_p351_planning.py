import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from backend.chat.nodes import intent
from backend.chat.prompts.templates import QUERY_PLAN, QUERY_PLAN_CONTRACT
from backend.chat.schema import QueryPlanResult
from backend.core.config import settings
from backend.knowledge_base.schema import KnowledgeBaseEntry


def plan(monkeypatch, response, mode="compact", *, shift=False):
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
            [],
            force_topic_shift=shift,
        )
    )
    (call,) = seen
    return queries, relation, call


def test_prompt_only_experiment_preserves_context(monkeypatch):
    data = {"subqueries": [{"text": "操作流程", "intent": "lookup", "kb_ids": ["a"]}]}
    runs = [plan(monkeypatch, data, m) for m in ("baseline", "contract", "compact")]
    assert runs[0][:2] == runs[1][:2] == runs[2][:2]
    assert len({r[2][1] for r in runs}) == 1
    text, payload = runs[2][2]
    assert QUERY_PLAN_CONTRACT in text and len(text) < len(QUERY_PLAN)
    assert "私密原文" not in payload and "甲工厂" in payload and "已确认主题" in payload


@pytest.mark.parametrize("shift", [True, False])
def test_only_explicit_constraints_from_current_scope(monkeypatch, shift):
    data = {
        "context_relation": "follow_up",
        "subqueries": [
            {
                "text": "甲工厂审核",
                "intent": "lookup",
                "constraints": {
                    "factory": "甲工厂",
                    "version": "V1",
                    "stage": "审核",
                    "table_no": 2,
                    "row_no": 3,
                },
            },
            {"text": "乙", "intent": "lookup", "kb_ids": ["private"]},
        ],
    }
    queries, relation, _ = plan(monkeypatch, data, shift=shift)
    assert relation == ("topic_shift" if shift else "follow_up")
    expected = {"stage": "审核", "table_no": 2}
    if not shift:
        expected["factory"] = "甲工厂"
    assert queries[0].constraints.model_dump(exclude_none=True) == expected
    assert queries[1].intent == "unclear" and not queries[1].kb_ids


@pytest.mark.parametrize("mode", ["baseline", "contract", "compact"])
def test_invalid_nesting_not_tolerated(monkeypatch, mode, caplog):
    item = {"text": "untrusted", "intent": "unsupported"}
    queries, _, _ = plan(
        monkeypatch, {"clarify_prompt": None, "私密字段": 1, "subqueries": [item]}, mode
    )
    assert queries[0].intent == "lookup" and queries[0].constraints.table_no == 2
    assert "私密字段" not in caplog.text and "extra_forbidden" in caplog.text
    queries, _, _ = plan(monkeypatch, {"subqueries": [item] * 4}, mode)
    assert len(queries) == 1 and queries[0].intent == "unclear"
