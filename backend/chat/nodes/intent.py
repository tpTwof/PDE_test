import re

from langchain_core.exceptions import OutputParserException
from langgraph.runtime import Runtime
from openai import OpenAIError

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.infrastructure.llm import structured
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import KnowledgeBaseEntry

from ..prompts.templates import INTENT
from ..schema import Intent, IntentResult, QueryConstraints, Subquery
from ..state import ChatState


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
        stage=extract(r"(申请|受理|审核|执行|验证|归档)")
        if ("表" in text or field_name(text) or "环节" in text or len(text) <= 6)
        else None,
    )


def classify(text: str) -> Intent:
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
    if re.search("为什么|说明|解释|如何|适用|规定|要求|范围", text):
        return "explain"
    return "lookup"


def field_name(text: str) -> str | None:
    fields = []
    for pattern, name in [
        ("时限|多久|几天|多长|时间|期限", "时限"),
        ("岗位|谁|负责人|何人", "责任岗位"),
        ("输入|资料|材料", "输入"),
        ("输出|产出", "输出"),
    ]:
        fields.extend((match.start(), name) for match in re.finditer(pattern, text))
    return max(fields)[1] if fields else None


def resolve_query(
    state: ChatState, ctx: RequestContext, catalog: list[KnowledgeBaseEntry]
) -> Subquery:
    text = state["messages"][-1].text.strip()
    prior = next(iter(state.get("confirmed_contexts", [])), None)
    current = extract_constraints(text.upper())
    for base in catalog:
        for title in base.examples:
            if (
                (m := re.search("（(.+?)工厂）", title))
                and m[1] in text
                and current.factory != "未标工厂"
            ):
                current.factory = m[1] + "工厂"
    intent = classify(text)
    topic = text
    explicit_topic = any(
        token in text
        for b in catalog
        for term in b.scope.split("、")
        for token in [term[:2], term.removesuffix("管理")[-2:]]
        if token != "管理"
    )
    is_selection = bool(
        current.document_no
        and prior
        and state.get("pending_clarifications")
        and any(
            knowledge.read_evidence(ctx, ref)[0].document_no == current.document_no
            for ref in prior.refs
        )
    )
    is_follow_up = (
        bool(current.model_dump(exclude_none=True))
        or field_name(text)
        or re.match(r"^(那|这|它|其|上面|刚才|换成|改为|还有)", text)
    )
    if (
        prior
        and not explicit_topic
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
            r"(那|这|它|其|上面|刚才|换成|改为).{0,10}[呢吗？?。]?|.{0,6}工厂|时限呢[？?]?", text
        )
    ):
        intent = "unclear"
    kb_ids = knowledge.select_bases(catalog, topic)
    if current.document_no:
        kb_ids = knowledge.bases_for_document(ctx, current.document_no)
    return Subquery(text=topic, intent=intent, kb_ids=kb_ids, constraints=current)


async def refine_intent(query: Subquery, catalog: list[KnowledgeBaseEntry]) -> Subquery:
    directory = [(base.kb_id, base.scope) for base in catalog]
    try:
        result = await structured(IntentResult, INTENT, f"{directory} 问题：{query.text}")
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
    try:
        query = resolve_query(state, ctx, catalog)
    except ValueError:
        query = Subquery(
            text=state["messages"][-1].text,
            intent="unclear",
            kb_ids=[],
            constraints=QueryConstraints(),
        )
    if ctx.can_send_query_externally and query.kb_ids and query.intent in ("lookup", "explain"):
        query = await refine_intent(query, catalog)
    return {
        "queries": [query],
        "retrievals": {},
        "decisions": [],
        "parts": [],
        "traces": [],
        "pending_clarifications": [],
    }
