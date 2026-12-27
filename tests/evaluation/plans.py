"""Opt-in synthetic L2 probe. Evaluate raw schema and constraints before fallback."""

import argparse
import asyncio
import json
from time import perf_counter

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage
from openai import OpenAIError

from backend.chat.nodes.intent import _build_plan_payload
from backend.chat.prompts.templates import plan_instruction
from backend.chat.schema import QueryConstraints, QueryPlanResult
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
        payload = _build_plan_payload(
            query, CATALOG, "", [HumanMessage(content=history)] if history else [], []
        )
        for mode in modes[i % 3 :] + modes[: i % 3]:
            instruction = plan_instruction(mode)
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
                result["strict"] = len(reply.subqueries) == len(expected) and all(
                    q.intent == "lookup"
                    and q.constraints
                    == QueryConstraints(
                        document_no=doc, table_no=table, stage="审核" if i == 1 else None
                    )
                    for q, (_, doc, table) in zip(reply.subqueries, expected, strict=True)
                )
                result["match"] = (
                    reply.context_relation == relation
                    and len(reply.subqueries) == len(expected)
                    and all(
                        q.kb_ids == [kb]
                        and q.constraints.document_no == doc
                        and q.constraints.table_no == table
                        for q, (kb, doc, table) in zip(reply.subqueries, expected, strict=True)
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
