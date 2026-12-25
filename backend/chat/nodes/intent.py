import re

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import BaseMessage
from langgraph.runtime import Runtime
from openai import OpenAIError

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.core.exceptions import Failure
from backend.infrastructure.llm import structured
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import KnowledgeBaseEntry

from ..prompts.templates import INTENT
from ..schema import ConfirmedContext, Intent, IntentResult, QueryConstraints, Subquery
from ..state import ChatState

MAX_HISTORY_MESSAGES = 12
DOC_NO_PATTERN = re.compile(r"[A-Z]+-\d{4}-\d+", re.IGNORECASE)
DOC_KIND_PATTERN = re.compile(r"手册|指引|台账|实施方案|操作流程")
FIRST_ORDINAL = re.compile(r"前一个|第一个|前者|第一份|第1个|第1份")
SECOND_ORDINAL = re.compile(r"后一个|第二个|后者|第二份|第2个|第2份")
PLURAL_REF = re.compile(r"它们|两者|这两份|这两个|两个都|两份都|各是|分别")


def trim_history_messages(
    messages: list[BaseMessage], *, max_messages: int = MAX_HISTORY_MESSAGES
) -> list[BaseMessage]:
    if len(messages) <= max_messages:
        return list(messages)
    return list(messages[-max_messages:])


def extract_constraints(text: str) -> QueryConstraints:
    def extract(pattern: str) -> str | None:
        match = re.search(pattern, text, re.IGNORECASE)
        return match[1] if match else None

    chapter = extract(r"第\s*(\d+)\s*章")
    factory = extract(r"(?:^|换成|改为|按|查|在|是|[，、\s])([\u4e00-\u9fff]{2,6}工厂)")
    if re.search("未标|不标|未注明|无工厂|没标", text):
        factory = "未标工厂"
    return QueryConstraints(
        document_no=extract(r"([A-Z]+-\d{4}-\d+)"),
        version=extract(r"(V\d+(?:\.\d+)*)"),
        table_no=extract(r"表\s*(\d+)"),
        row_no=extract(r"第\s*(\d+)\s*[行条]"),
        chapter=f"第 {chapter} 章" if chapter else None,
        factory=factory,
    )


def classify(text: str, *, is_compare: bool = False) -> Intent:
    if re.search(
        r"(代我|帮我|替我|请你|我要|给我).{0,6}(提交|发起|申请|办理|审批|撤销|报销|修改)|^(提交|办理|撤销).*(单|申请)$",
        text,
    ):
        return "action_request"
    if re.search(
        r"(我的|本人|我这|我上|帮我查).*(到账|进度|状态|通过|批了|余额|结果|记录|到哪)|到账了|批下来|审核过了",
        text,
    ):
        return "personal_status"
    if is_compare or re.search(r"对比|比较|区别|差异", text):
        return "compare"
    if re.search("为什么|说明|解释|如何|适用|规定|要求|范围", text):
        return "explain"
    return "lookup"


def _has_topic_signal(text: str, catalog: list[KnowledgeBaseEntry]) -> bool:
    if DOC_NO_PATTERN.search(text) or DOC_KIND_PATTERN.search(text):
        return True
    for b in catalog:
        if b.name[:2] in text:
            return True
        for term in b.scope.split("、"):
            for token in (term[:2], term.removesuffix("管理")[-2:]):
                if token and token != "管理" and token in text:
                    return True
    return False


def _split_shared_predicate(text: str, catalog: list[KnowledgeBaseEntry]) -> list[str] | None:
    """Expand '<SubjA> 和/与/及 <SubjB> 的 <SharedSuffix>' when both sides are distinct targets."""
    cleaned = re.sub(r"^(?:请|请问|帮我)?(?:比较一下|对比一下|比较|对比)\s*", "", text).strip()
    match = re.match(
        r"^(.{2,30}?)\s*(?:和|与|及)\s*(.{2,30}?)\s*(?:的)?\s*((?:第\s*\d+\s*章\s*)?表\s*\d+.*|[，,].*)$",
        cleaned,
    )
    if not match:
        return None
    left, right, suffix = match[1].strip(), match[2].strip(), match[3].strip()
    if not (_has_topic_signal(left, catalog) and _has_topic_signal(right, catalog)):
        return None
    norm_suffix = re.sub(r"各(?:要|需|是|为)?", lambda m: m[0][1:] if len(m[0]) > 1 else "", suffix)
    norm_suffix = re.sub(r"分别", "", norm_suffix).strip()
    sep = "" if norm_suffix.startswith(("，", ",", "的")) else "的"
    return [f"{left}{sep}{norm_suffix}", f"{right}{sep}{norm_suffix}"]


def split_questions(text: str, catalog: list[KnowledgeBaseEntry]) -> tuple[list[str], bool]:
    """Split a compound single-turn question into ordered sub-questions."""
    is_compare = bool(re.search(r"对比|比较|区别|差异", text))

    # 1. Explicit multi-sentence / semicolon / newline / numbered splits
    raw_chunks = [
        chunk.strip()
        for chunk in re.split(r"[；;\n]+|(?<=[？?])\s*(?:另外|同时|还有|以及|并且)?\s*", text)
        if chunk.strip()
    ]
    if len(raw_chunks) > 1:
        cleaned = [
            re.sub(r"^(?:\d+[.、)）]|（\d+）|另外[，,]?|同时[，,]?|还有[，,]?)\s*", "", c).strip()
            for c in raw_chunks
        ]
        cleaned = [c for c in cleaned if c]
        if len(cleaned) > 1:
            return cleaned, is_compare

    # 2. Explicit connector "另外/同时/顺便" inside one sentence
    conn_chunks = [
        c.strip(" ，,。")
        for c in re.split(r"[，,]?\s*(?:另外|同时|顺便问一下|顺便)\s*[，,]?", text)
        if c.strip(" ，,。")
    ]
    if len(conn_chunks) > 1 and all(len(c) >= 4 for c in conn_chunks):
        return conn_chunks, is_compare

    # 3. Shared-predicate dual-target compound query
    expanded = _split_shared_predicate(text, catalog)
    if expanded:
        return expanded, is_compare

    return [text], is_compare


def _valid_prior_contexts(state: ChatState, ctx: RequestContext) -> list[ConfirmedContext]:
    valid: list[ConfirmedContext] = []
    for item in state.get("confirmed_contexts", []):
        if not item.refs:
            continue
        try:
            knowledge.verify_access(ctx, item.refs, "read")
        except Failure as exc:
            if exc.status == 404:
                continue
            raise
        valid.append(item)
    return valid


def _match_context_by_cue(
    text: str, contexts: list[ConfirmedContext], ctx: RequestContext
) -> tuple[ConfirmedContext | None, bool]:
    """Select a prior context using ordinal, KB, topic, or factory cues.

    Returns (matched_context, is_ambiguous).
    """
    if not contexts:
        return None, False
    if len(contexts) == 1:
        return contexts[0], False

    if FIRST_ORDINAL.search(text):
        return contexts[0], False
    if SECOND_ORDINAL.search(text) and len(contexts) >= 2:
        return contexts[1], False

    matched: list[ConfirmedContext] = []
    for item in contexts:
        doc = knowledge.read_evidence(ctx, item.refs[0])[0]
        cues = [doc.document_no, doc.topic, doc.kind, doc.title]
        if doc.factory != "未标工厂":
            cues.append(doc.factory.removesuffix("工厂"))
        if doc.kb_id == "hr":
            cues.extend(["人事", "人力", "考勤"])
        elif doc.kb_id == "finance":
            cues.extend(["财务", "报销", "费用"])
        if any(cue and cue in text for cue in cues):
            matched.append(item)

    if len(matched) == 1:
        return matched[0], False
    if len(matched) > 1:
        return None, True
    # Only flag ambiguity when the latest two contexts span different KBs and no override cue is given.
    if not re.search(r"换成|改为", text):
        doc0 = knowledge.read_evidence(ctx, contexts[0].refs[0])[0]
        doc1 = knowledge.read_evidence(ctx, contexts[1].refs[0])[0]
        if doc0.kb_id != doc1.kb_id and re.search(r"^(?:那|这|它|其|上面|刚才)|呢[？?]?$", text):
            return None, True
    return contexts[0], False


def resolve_single_query(
    text: str,
    part_no: int,
    prior_contexts: list[ConfirmedContext],
    has_pending_clarification: bool,
    ctx: RequestContext,
    catalog: list[KnowledgeBaseEntry],
    *,
    is_compare: bool = False,
    forced_prior: ConfirmedContext | None = None,
) -> Subquery:
    current = extract_constraints(text.upper())
    current.stage = knowledge.match_row_label(ctx, text, current.table_no, current.document_no)
    for base in catalog:
        for title in base.examples:
            if (
                (m := re.search("（(.+?)工厂）", title))
                and m[1] in text
                and current.factory != "未标工厂"
            ):
                current.factory = m[1] + "工厂"
    intent = classify(text, is_compare=is_compare)
    topic = text
    explicit_topic = any(
        token in text
        for b in catalog
        for term in b.scope.split("、")
        for token in [term[:2], term.removesuffix("管理")[-2:]]
        if token != "管理"
    )

    if forced_prior is not None:
        prior, ambiguous = forced_prior, False
    else:
        prior, ambiguous = _match_context_by_cue(text, prior_contexts, ctx)

    if ambiguous and not current.document_no:
        return Subquery(
            part_no=part_no,
            text=text,
            intent="unclear",
            kb_ids=[],
            constraints=QueryConstraints(),
        )

    is_selection = bool(
        current.document_no
        and prior
        and has_pending_clarification
        and any(
            knowledge.read_evidence(ctx, ref)[0].document_no == current.document_no
            for ref in prior.refs
        )
    )
    has_coref_cue = bool(
        FIRST_ORDINAL.search(text)
        or SECOND_ORDINAL.search(text)
        or re.search(r"(?:财务|人事|人力|考勤|报销).{0,4}(?:那份|那个|这份|这个)", text)
    )
    is_follow_up = (
        bool(current.model_dump(exclude_none=True))
        or has_coref_cue
        or forced_prior is not None
        or (
            prior
            and len(text) <= 20
            and any(
                header in text for header in knowledge.read_evidence(ctx, prior.refs[0])[1].cells
            )
        )
        or re.search(r"谁|多久|几天|多少|呢[？?]?$", text)
        or re.match(r"^(那|这|它|其|上面|刚才|换成|改为|还有)", text)
    )
    if (
        prior
        and (not explicit_topic or has_coref_cue or forced_prior is not None)
        and (is_selection or (not current.document_no and is_follow_up))
    ):
        knowledge.verify_access(ctx, prior.refs, "read")
        inherited = prior.constraints.model_dump(exclude_none=True)
        if current.factory and "document_no" in inherited:
            original_doc = knowledge.read_evidence(ctx, prior.refs[0])[0]
            text = original_doc.topic + original_doc.kind + " " + text
            inherited.pop("document_no", None)
        if current.document_no:
            inherited.pop("factory", None)
        if current.stage:
            inherited.pop("row_no", None)
        if current.row_no:
            inherited.pop("stage", None)
        current = QueryConstraints(**(inherited | current.model_dump(exclude_none=True)))
        topic = prior.topic + " " + text
    elif (
        not current.document_no
        and not explicit_topic
        and re.fullmatch(
            r"(那|这|它|其|上面|刚才|换成|改为).{0,10}[呢吗？?。]?|.{0,6}工厂|.{1,6}呢[？?]?", text
        )
    ):
        intent = "unclear"
    kb_ids = knowledge.select_bases(catalog, topic)
    if current.document_no:
        kb_ids = knowledge.bases_for_document(ctx, current.document_no)
    return Subquery(part_no=part_no, text=topic, intent=intent, kb_ids=kb_ids, constraints=current)


def resolve_queries(
    state: ChatState, ctx: RequestContext, catalog: list[KnowledgeBaseEntry]
) -> list[Subquery]:
    raw_text = state["messages"][-1].text.strip()
    prior_contexts = _valid_prior_contexts(state, ctx)
    has_pending = bool(state.get("pending_clarifications"))

    # Plural reference to multiple active prior contexts (e.g. "它们的责任岗位分别是谁？")
    if (
        len(prior_contexts) >= 2
        and PLURAL_REF.search(raw_text)
        and not _has_topic_signal(raw_text, catalog)
    ):
        subqueries: list[Subquery] = []
        for idx, prior in enumerate(prior_contexts[:2], 1):
            subqueries.append(
                resolve_single_query(
                    raw_text,
                    idx,
                    prior_contexts,
                    has_pending,
                    ctx,
                    catalog,
                    forced_prior=prior,
                )
            )
        return subqueries

    parts, is_compare = split_questions(raw_text, catalog)
    queries: list[Subquery] = []
    for idx, part_text in enumerate(parts, 1):
        try:
            q = resolve_single_query(
                part_text,
                idx,
                prior_contexts,
                has_pending,
                ctx,
                catalog,
                is_compare=is_compare,
            )
        except ValueError:
            q = Subquery(
                part_no=idx,
                text=part_text,
                intent="unclear",
                kb_ids=[],
                constraints=QueryConstraints(),
            )
        queries.append(q)
    return queries


async def refine_intent(
    query: Subquery,
    catalog: list[KnowledgeBaseEntry],
    recent_history: list[str] | None = None,
) -> Subquery:
    directory = [(base.kb_id, base.name, base.scope) for base in catalog]
    payload_parts = [f"授权知识库：{directory}"]
    if recent_history:
        payload_parts.append(f"近期提问：{' | '.join(recent_history[-4:])}")
    payload_parts.append(f"当前子问：{query.text}")
    try:
        result = await structured(IntentResult, INTENT, "\n".join(payload_parts))
    except (ValueError, OutputParserException, OpenAIError, TimeoutError):
        return query.model_copy(update={"intent": "unclear"})
    if not set(result.kb_ids) <= {base.kb_id for base in catalog}:
        return query.model_copy(update={"intent": "unclear"})
    selected = query.kb_ids if query.constraints.document_no else result.kb_ids or query.kb_ids
    return query.model_copy(update={"intent": result.intent, "kb_ids": selected})


async def analyze_intent(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    ctx = runtime.context
    recheck(ctx)
    catalog = knowledge.list_visible_bases(ctx)
    queries = resolve_queries(state, ctx, catalog)
    if ctx.can_send_query_externally and catalog:
        trimmed = trim_history_messages(list(state.get("messages", [])))
        recent_questions = [m.text.strip() for m in trimmed[:-1] if m.type == "human" and m.text]
        refined: list[Subquery] = []
        for q in queries:
            if q.intent in ("lookup", "explain", "compare", "unclear") and (
                q.kb_ids or q.intent == "unclear"
            ):
                q = await refine_intent(q, catalog, recent_questions)
            refined.append(q)
        queries = refined
    return {
        "queries": queries,
        "retrievals": {},
        "decisions": [],
        "parts": [],
        "traces": [],
        "pending_clarifications": [],
    }
