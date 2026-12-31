"""Opt-in synthetic L2 probe. Evaluate raw schema and constraints before fallback."""

import argparse
import asyncio
import json
from time import perf_counter

from langchain_core.exceptions import OutputParserException
from openai import OpenAIError

from backend.chat.nodes.intent import _build_plan_payload, plan_relation
from backend.chat.planning import resolve_plan
from backend.chat.prompts.templates import plan_instruction
from backend.chat.schema import QueryConstraints, QueryPlanResult, Subquery
from backend.infrastructure.llm import structured
from backend.knowledge_base.schema import KnowledgeBaseEntry

CATALOG = [
    KnowledgeBaseEntry(kb_id="finance", name="财务", scope="费用报销", examples=[]),
    KnowledgeBaseEntry(kb_id="hr", name="人事", scope="考勤休假", examples=[]),
]

CASES = [
    (
        "你好，请查 CWB-2026-0999 表 3 报销时限",
        "",
        "topic_shift",
        [("finance", "CWB-2026-0999", 3)],
    ),
    (
        "其中审核环节呢？",
        "CWB-2026-0999 表 3 的费用报销流程？",
        "follow_up",
        [("finance", "CWB-2026-0999", 3)],
    ),
    (
        "考勤手册的休假规定是什么？",
        "CWB-2026-0999 表 3 的费用报销流程？",
        "topic_shift",
        [("hr", None, None)],
    ),
    (
        "报销办理时限和请假申请条件分别是什么？",
        "",
        "topic_shift",
        [("finance", None, None), ("hr", None, None)],
    ),
]


async def probe():
    modes = ["baseline", "contract", "compact"]
    for i, (query, history, relation, expected) in enumerate(CASES):
        contexts = []
        if history:
            previous = Subquery(
                text=history,
                intent="lookup",
                kb_ids=["finance"],
                constraints=QueryConstraints(document_no="CWB-2026-0999", table_no=3),
            )
            contexts.append(
                {
                    "id": "Q1",
                    "status": "answered",
                    "query": previous.model_dump(),
                    "field": None,
                    "options": [],
                    "complete": True,
                    "prompt": "",
                }
            )
        payload = _build_plan_payload(
            query, CATALOG, "", [f"用户：{history}"] if history else [], contexts
        )
        for mode in modes[i % 3 :] + modes[: i % 3]:
            instruction = plan_instruction(mode, has_context=bool(contexts))
            start = perf_counter()
            result = {
                "case": i + 1,
                "mode": mode,
                "chars": len(instruction) + len(payload),
                "valid": False,
                "match": False,
            }
            try:
                reply = await structured(QueryPlanResult, instruction, payload)
                result["valid"] = True
                queries = resolve_plan(reply, query, contexts, {b.kb_id for b in CATALOG})
                result["strict"] = len(queries) == len(expected) and all(
                    q.intent == "lookup"
                    and q.constraints
                    == QueryConstraints(
                        document_no=doc, table_no=table, stage="审核" if i == 1 else None
                    )
                    for q, (_, doc, table) in zip(queries, expected, strict=True)
                )
                result["match"] = (
                    plan_relation(queries) == relation
                    and len(queries) == len(expected)
                    and all(
                        q.kb_ids == [kb]
                        and q.constraints.document_no == doc
                        and q.constraints.table_no == table
                        for q, (kb, doc, table) in zip(queries, expected, strict=True)
                    )
                )
                result["strict"] = result["match"] and result["strict"]
            except (ValueError, OutputParserException, OpenAIError, TimeoutError) as exc:
                result["error"] = type(exc).__name__
            result["ms"] = round((perf_counter() - start) * 1000)
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-external", action="store_true", required=True)
    parser.parse_args()
    asyncio.run(probe())
