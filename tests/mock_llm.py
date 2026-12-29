"""Test-only deterministic LLM double for offline pytest suites.

Production code contains zero hardcoded coreference or column-extraction rules;
this module exists solely so CI/local pytest can exercise the full P3.3
QueryPlanResult -> Retrieval -> RagAnswerResult -> MemorySummaryResult pipeline
without calling external APIs.
"""

from __future__ import annotations

import json
import re

from backend.chat.schema import (
    RETRIEVAL_INTENTS,
    Intent,
    MemorySummaryResult,
    PlannedSubquery,
    QueryConstraints,
    QueryPlanResult,
    RagAnswerResult,
    RouterResult,
)


def _extract_section(payload: str, label: str) -> str:
    pattern = rf"{re.escape(label)}：\n?(.*?)(?:\n\n[^\n：]+：|\Z)"
    m = re.search(pattern, payload, re.DOTALL)
    return m[1].strip() if m else ""


def _parse_constraints(text: str) -> QueryConstraints:
    upper = text.upper()

    def pick(pat: str, src: str = upper) -> str | None:
        m = re.search(pat, src, re.IGNORECASE)
        return m[1] if m else None

    chapter = pick(r"第\s*(\d+)\s*章")
    factory = pick(r"([\u4e00-\u9fff]{2,4}工厂)", text)
    if not factory and "两江" in text:
        factory = "两江工厂"
    if not factory and "璧山" in text:
        factory = "璧山工厂"
    if re.search(r"未标工厂|未标", text):
        factory = "未标工厂"
    stage = None
    for s in ("申请", "审核", "审批", "复核", "归档", "发放", "核销"):
        if s in text:
            stage = s
            break
    return QueryConstraints(
        document_no=pick(r"([A-Z]+-\d{4}-\d+)"),
        version=pick(r"(V\d+(?:\.\d+)*)"),
        factory=factory,
        chapter=f"第 {chapter} 章" if chapter else None,
        stage=stage,
        table_no=int(t) if (t := pick(r"表\s*(\d+)")) else None,
        row_no=int(r) if (r := pick(r"第\s*(\d+)\s*[行条]")) else None,
    )


def _guess_kbs(text: str, allowed_kbs: list[str]) -> list[str]:
    kbs: list[str] = []
    if "hr" in allowed_kbs and any(
        k in text
        for k in ("考勤", "人事", "人力", "绩效", "离职", "社保", "公积金", "薪酬", "招聘", "RLZY")
    ):
        kbs.append("hr")
    if "finance" in allowed_kbs and any(
        k in text
        for k in (
            "报销",
            "财务",
            "发票",
            "费用",
            "预算",
            "资金",
            "税务",
            "成本",
            "审计",
            "资产",
            "CWB",
        )
    ):
        kbs.append("finance")
    return kbs or list(allowed_kbs)


def _classify_intent(text: str) -> Intent:
    if re.search(r"(帮我|代我|替我|我要).{0,6}(提交|发起|申请|办理|审批|撤销)|^(提交|办理)", text):
        return "action_request"
    if re.search(r"(我的|本人|帮我查).*(到账|进度|状态|余额|批了|审批到哪)|到账了", text):
        return "personal_status"
    if re.search(r"你能做什么|能查哪些|有哪些知识库|你可以帮我做什么", text):
        return "capability"
    if re.search(r"陪我聊天|讲个笑话|聊聊天", text):
        return "chitchat"
    if re.search(r"对比|比较|区别|差异", text):
        return "compare"
    if re.search(r"适用|范围|为什么|如何|说明|解释|规定|要求", text):
        return "explain"
    return "lookup"


def changes(constraints: QueryConstraints) -> dict:
    return {
        k: {"op": "include", "values": [v]}
        for k, v in constraints.model_dump(exclude_none=True).items()
    }


def previous_id(payload: str) -> str | None:
    contexts = json.loads(payload)["contexts"]
    return contexts[-1]["base_query_id"] if contexts else None


def _plan_query(payload: str) -> QueryPlanResult:
    data = json.loads(payload)
    question = data["question"]
    history = "\n".join(data["messages"])
    allowed_kbs = [k["kb_id"] for k in data["kb_catalog"]]

    # Extract prior user turns from history for multi-turn coreference resolution
    prior_users = [
        line.removeprefix("用户：").strip()
        for line in history.splitlines()
        if line.startswith("用户：")
    ]
    prior_all = "\n".join(prior_users)

    # 1. Compound split on explicit delimiters, including adjacent questions
    raw_parts = [
        p.strip()
        for p in re.split(r"[；;]+|(?<=[？?])\s*(?:另外\s*)?|[，,]?\s*另外\s*", question)
        if p.strip()
    ]
    if len(raw_parts) > 1:
        subs = []
        for part in raw_parts[:3]:
            c = _parse_constraints(part)
            intent = _classify_intent(part)
            subs.append(
                PlannedSubquery(
                    base_query_id=None,
                    text=part,
                    intent=intent,
                    kb_ids=_guess_kbs(part, allowed_kbs) if intent in RETRIEVAL_INTENTS else [],
                    constraints=changes(c) if intent in RETRIEVAL_INTENTS else {},
                )
            )
        return QueryPlanResult(subqueries=subs)

    # 2. Dual-target shared predicate (e.g. "两江考勤手册和报销指引的表 1，申请各要多久？")
    m_dual = re.match(
        r"^(?:请|对比一下|比较一下|对比|比较)?(.*?考勤.*?)\s*(?:和|与|及)\s*(.*?报销.*?)\s*(?:的)?\s*(表\s*\d+.*)$",
        question,
    )
    if m_dual:
        left, right, suffix = m_dual[1].strip(), m_dual[2].strip(), m_dual[3].strip()
        clean_suffix = suffix.replace("各", "").replace("分别", "").strip(" ，,")
        subs = []
        for side in (left, right):
            full = f"{side} {clean_suffix}"
            subs.append(
                PlannedSubquery(
                    base_query_id=None,
                    text=full,
                    intent="compare" if re.search(r"对比|比较|区别", question) else "lookup",
                    kb_ids=_guess_kbs(full, allowed_kbs),
                    constraints=changes(_parse_constraints(full)),
                )
            )
        return QueryPlanResult(subqueries=subs)

    # 3. Single turn / multi-turn follow-up resolution
    intent_val = _classify_intent(question)
    if intent_val in ("action_request", "personal_status", "capability", "chitchat", "greeting"):
        return QueryPlanResult(
            subqueries=[
                PlannedSubquery(base_query_id=None, text=question, intent=intent_val, kb_ids=[])
            ],
        )

    # Ambiguous bare coreference without history or across two active KBs without cue
    has_prior_hr = any(k in prior_all for k in ("考勤", "RLZY"))
    has_prior_fin = any(k in prior_all for k in ("报销", "CWB"))
    is_bare_ref = bool(
        re.match(
            r"^(那|这|它|其|上面|刚才|换成|改为|时限|责任岗位|审批|两江工厂|未标工厂)", question
        )
        or question.endswith(("呢？", "呢?", "呢"))
        or len(question) <= 6
    )

    if not prior_users and re.fullmatch(r"(那份|这份|这个|那个|它).{0,6}[呢吗？?。]?", question):
        return QueryPlanResult(
            subqueries=[
                PlannedSubquery(
                    base_query_id=None,
                    text=question,
                    intent="unclear",
                    kb_ids=[],
                    clarify_prompt="请说明您想查询哪份制度或文件编号。",
                )
            ]
        )

    if not prior_users and question in ("报销申请时限",):
        return QueryPlanResult(
            subqueries=[
                PlannedSubquery(
                    base_query_id=None,
                    text=question,
                    intent="unclear",
                    kb_ids=[],
                    clarify_prompt="请问您想查询费用报销工作指引的哪张表或具体环节？",
                )
            ]
        )

    if prior_users and is_bare_ref:
        # Check if prior had both HR and Finance and current gives no disambiguating cue
        cues_hr = any(k in question for k in ("人事", "人力", "考勤", "第一", "前者", "前一个"))
        cues_fin = any(k in question for k in ("财务", "报销", "第二", "后者", "后一个"))
        if has_prior_hr and has_prior_fin and not (cues_hr or cues_fin):
            return QueryPlanResult(
                subqueries=[
                    PlannedSubquery(
                        base_query_id=None,
                        text=question,
                        intent="unclear",
                        kb_ids=[],
                        clarify_prompt="刚才提到了考勤手册和报销指引两份文档，请问您指的是哪一份？",
                    )
                ]
            )
        # Resolve target from prior
        base_q = prior_users[-1]
        if cues_hr and "和" in base_q:
            base_q = "两江工厂 考勤管理作业手册 表 1 申请"
        elif cues_fin and "和" in base_q:
            base_q = "费用报销工作指引 表 1 申请"
        else:
            # Find latest substantive user question in history
            for prev in reversed(prior_users):
                if any(k in prev for k in ("考勤", "报销", "RLZY", "CWB", "表")):
                    base_q = prev
                    break
        cur_c = _parse_constraints(question)
        base_kbs = _guess_kbs(base_q, allowed_kbs)
        match = next((c for c in reversed(data["contexts"]) if c["kb_ids"] == base_kbs), None)
        rewritten = f"{base_q} {question}"
        return QueryPlanResult(
            subqueries=[
                PlannedSubquery(
                    base_query_id=match["base_query_id"] if match else None,
                    text=rewritten,
                    intent=intent_val,
                    kb_ids=_guess_kbs(rewritten, allowed_kbs),
                    constraints=changes(cur_c if match else _parse_constraints(rewritten)),
                )
            ]
        )

    c = _parse_constraints(question)
    return QueryPlanResult(
        subqueries=[
            PlannedSubquery(
                base_query_id=None,
                text=question,
                intent=intent_val,
                kb_ids=_guess_kbs(question, allowed_kbs),
                constraints=changes(c),
            )
        ]
    )


def _answer_rag(payload: str) -> RagAnswerResult:
    orig_q = _extract_section(payload, "用户原问题")
    sub_q = _extract_section(payload, "检索子问")
    ev_block = _extract_section(payload, "候选证据")
    entries = re.split(r"\n\n(?=\[\d+\]\s)", ev_block) if ev_block else []
    if not entries:
        return RagAnswerResult(
            answerable=False,
            answer="在当前可查阅的资料中未找到相关依据，因此无法回答。",
            cited_indices=[],
        )

    # Check obvious out-of-scope mismatch
    if any(word in (orig_q + sub_q) for word in ("游泳池", "天气", "股票", "三甲医院")):
        return RagAnswerResult(
            answerable=False,
            answer="当前检索到的制度资料中未涉及该问题，因此无法回答。",
            cited_indices=[],
        )

    # Pick the best matching evidence snippet (prefer one matching stage/question keywords)
    chosen_idx = 1
    chosen_body = entries[0]
    for idx, entry in enumerate(entries, 1):
        if "申请" in (orig_q + sub_q) and "环节：申请" in entry:
            chosen_idx = idx
            chosen_body = entry
            break

    lines = chosen_body.splitlines()
    body_text = "\n".join(lines[1:]) if len(lines) > 1 else chosen_body
    # Synthesize a natural summary preserving all key facts from the evidence
    summary = "；".join(line.strip() for line in body_text.splitlines() if line.strip())
    return RagAnswerResult(
        answerable=True,
        answer=f"根据制度资料：{summary}。",
        cited_indices=[chosen_idx],
    )


async def mock_structured[T](schema: type[T], instruction: str, payload: str) -> T:
    if schema is RouterResult:
        query = _extract_section(payload, "current_query") or payload
        intent_val = _classify_intent(query)
        if intent_val in ("capability", "chitchat", "personal_status", "action_request"):
            return RouterResult(intent=intent_val, confidence=0.95)  # type: ignore[return-value]
        return RouterResult(intent="business", confidence=0.95)  # type: ignore[return-value]
    if schema is QueryPlanResult:
        return _plan_query(payload)  # type: ignore[return-value]
    if schema is RagAnswerResult:
        return _answer_rag(payload)  # type: ignore[return-value]
    if schema is MemorySummaryResult:
        return MemorySummaryResult(summary="用户与助手围绕企业制度与表格流程进行了多轮问答。")  # type: ignore[return-value]
    raise ValueError(f"Unsupported schema in mock_structured: {schema}")
