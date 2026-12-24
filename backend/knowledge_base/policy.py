from backend.auth.schema import RequestContext

from .model import Version
from .schema import AccessPurpose

# P1 首批授权清单，由需求规格指定。
EMPLOYEE_DOCUMENTS = {"RLZY-2026-0029", "RLZY-2026-0034", "CWB-2026-0033"}
BASES = {"hr": "人力资源部", "finance": "财务部"}


def can_access(context: RequestContext, doc: Version, purpose: AccessPurpose) -> bool:
    if not doc.is_published or not set(doc.readers).intersection(context.user.group_ids):
        return False
    return (
        purpose == "read"
        or (
            purpose == "generate"
            and doc.can_generate_externally
            and context.can_send_query_externally
        )
        or (purpose == "embed" and doc.can_embed_externally)
    )
