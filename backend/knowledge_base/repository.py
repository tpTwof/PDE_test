from collections.abc import Iterable

from sqlalchemy import select

from backend.auth.schema import RequestContext
from backend.core.database import database
from backend.core.exceptions import Failure

from .model import Fragment, Version
from .policy import can_access
from .schema import AccessPurpose, DocumentFragment, DocumentVersion, Evidence, EvidenceRef


def import_version(
    doc: DocumentVersion, checksum: str, readers: list[str], fragments: Iterable[DocumentFragment]
) -> int:
    with database(write=True) as db:
        existing = db.get(Version, doc.version_id)
        if existing:
            if existing.checksum != checksum:
                raise ValueError(f"{doc.document_no} 同版本内容发生变化")
            return 0
        db.add(Version(**doc.model_dump(), readers=readers, checksum=checksum))
        count = 0
        for count, fragment in enumerate(fragments, 1):
            loc = fragment.location
            db.add(
                Fragment(
                    **fragment.model_dump(),
                    evidence_id=f"{doc.version_id}-{count}",
                    version_id=doc.version_id,
                    chapter=loc.chapter,
                    table_no=loc.table_no,
                    row_no=loc.row_no,
                )
            )
        if not count:
            raise ValueError(doc.document_no)
        return count


def visible_documents(context: RequestContext) -> list[DocumentVersion]:
    with database() as db:
        versions = list(db.scalars(select(Version)))
        if not versions:
            raise Failure(503)
        return [
            DocumentVersion.model_validate(doc)
            for doc in versions
            if can_access(context, doc, "read")
        ]


def all_embeddable(context: RequestContext, version_ids: list[str]) -> bool:
    if not version_ids:
        return False
    with database() as db:
        docs = list(db.scalars(select(Version).where(Version.version_id.in_(version_ids))))
        if len(docs) != len(set(version_ids)):
            return False
        return all(can_access(context, doc, "embed") for doc in docs)


def verify_refs(context: RequestContext, refs: list[EvidenceRef], purpose: AccessPurpose) -> None:
    """Recheck a whole historical turn without reading or serializing its text."""
    if not refs:
        return
    with database() as db:
        ids = {ref.evidence_id for ref in refs}
        query = (
            select(Fragment.evidence_id, Version)
            .join(Version, Fragment.version_id == Version.version_id)
            .where(Fragment.evidence_id.in_(ids))
        )
        allowed = {
            eid: (doc.version_id, doc.revision)
            for eid, doc in db.execute(query)
            if can_access(context, doc, purpose)
        }
        if any(allowed.get(ref.evidence_id) != (ref.version_id, ref.revision) for ref in refs):
            raise Failure(404)


def load_evidence(
    context: RequestContext, ref: EvidenceRef, purpose: AccessPurpose = "read"
) -> tuple[DocumentVersion, Evidence]:
    with database() as db:
        doc = db.get(Version, ref.version_id)
        if not doc or doc.revision != ref.revision or not can_access(context, doc, purpose):
            raise Failure(404)
        row = db.get(Fragment, ref.evidence_id)
        if not row or row.version_id != doc.version_id:
            raise Failure(404)
        return DocumentVersion.model_validate(doc), Evidence.model_validate(row)


def find_fragments(
    ids: list[str], chapter: str | None, table_no: int | None, row_no: int | None, stage: str | None
) -> list[Evidence]:
    query = select(Fragment).where(Fragment.version_id.in_(ids))
    for col, value in [
        (Fragment.chapter, chapter),
        (Fragment.table_no, table_no),
        (Fragment.row_no, row_no),
    ]:
        if value is not None:
            query = query.where(col == value)
    with database() as db:
        if stage:
            query = query.where(
                Fragment.table_no.is_not(None), Fragment.original.contains(stage, autoescape=True)
            )
        rows = [Evidence.model_validate(x) for x in db.scalars(query)]
        return [r for r in rows if stage is None or stage in r.cells.values()]


def matching_labels(ids: list[str], table_no: int | None, question: str) -> set[str]:
    """Discover row selectors from authorized cells, before applying a row number."""
    query = select(Fragment.original).where(
        Fragment.version_id.in_(ids), Fragment.table_no.is_not(None)
    )
    if table_no:
        query = query.where(Fragment.table_no == table_no)
    with database() as db:
        return {
            value
            for row in db.scalars(query)
            for line in row.splitlines()
            if len(value := line.partition("：")[2]) >= 2 and value.isalpha() and value in question
        }
