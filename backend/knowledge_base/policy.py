from backend.auth.schema import RequestContext

from .model import KnowledgeBaseRow, Version
from .schema import AccessPurpose, DocumentPolicy

# 首批授权清单，由需求规格指定。
EMPLOYEE_DOCUMENTS = {"RLZY-2026-0029", "RLZY-2026-0034", "CWB-2026-0033"}
BASES = {"hr": "人力资源部", "finance": "财务部"}

DEFAULT_KNOWLEDGE_BASES: list[dict] = [
    {
        "kb_id": "hr",
        "name": "人力资源部",
        "scope": "考勤、薪酬、绩效、招聘与员工关系制度",
        "owner_group_id": "hr-admin",
        "reviewer_group_ids": ["hr-review"],
    },
    {
        "kb_id": "finance",
        "name": "财务部",
        "scope": "费用报销、预算、资金、税务与会计核算制度",
        "owner_group_id": "finance-admin",
        "reviewer_group_ids": ["finance-review"],
    },
]


def resolve_effective_policy(doc: Version) -> DocumentPolicy:
    return DocumentPolicy(
        reader_group_ids=list(doc.readers or []),
        can_embed_externally=bool(doc.can_embed_externally),
        can_generate_externally=bool(doc.can_generate_externally),
    )


def resolve_draft_policy(doc: Version) -> DocumentPolicy:
    if isinstance(doc.policy, dict):
        return DocumentPolicy.model_validate(doc.policy)
    return resolve_effective_policy(doc)


def can_access(context: RequestContext, doc: Version, purpose: AccessPurpose) -> bool:
    if not doc.is_published or doc.state != "published":
        return False
    eff = resolve_effective_policy(doc)
    if not set(eff.reader_group_ids).intersection(context.user.group_ids):
        return False
    return (
        purpose == "read"
        or (
            purpose == "generate"
            and eff.can_generate_externally
            and context.can_send_query_externally
        )
        or (purpose == "embed" and eff.can_embed_externally)
    )


def managed_kb_ids(context: RequestContext) -> set[str]:
    if "maintain" not in context.user.permissions:
        return set()
    return {
        role.scope_id
        for role in context.user.roles
        if role.role == "knowledge_admin" and role.scope_id
    }


def can_manage_kb(context: RequestContext, kb: KnowledgeBaseRow) -> bool:
    if "maintain" not in context.user.permissions:
        return False
    if kb.kb_id in managed_kb_ids(context):
        return True
    return kb.owner_group_id in context.user.group_ids


def can_review_kb(context: RequestContext, kb: KnowledgeBaseRow) -> bool:
    if not can_manage_kb(context, kb):
        return False
    if set(kb.reviewer_group_ids or []).intersection(context.user.group_ids):
        return True
    # Default mapping: knowledge_admin scoped to kb_id maps to the kb's default review group
    # unless an administrator explicitly removes that group from reviewer_group_ids.
    return f"{kb.kb_id}-review" in (kb.reviewer_group_ids or []) and kb.kb_id in managed_kb_ids(
        context
    )
