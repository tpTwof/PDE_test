from collections.abc import Callable, Iterable
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Event
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import delete, event, or_, select, text

from backend.auth.schema import RequestContext
from backend.core.database import database, is_sqlite, lock_for_update
from backend.core.exceptions import Failure
from backend.core.leases import OWNER_ID, lease_deadline, now_seconds
from backend.core.schema import ErrorResponse, new_id

from .ingestion.uploads import cleanup_upload
from .model import AdminIdempotency, Fragment, IndexJobRow, KnowledgeBaseRow, Version
from .policy import (
    DEFAULT_KNOWLEDGE_BASES,
    can_access,
    can_manage_kb,
    can_review_kb,
    resolve_draft_policy,
    resolve_effective_policy,
)
from .schema import (
    AccessPurpose,
    DocumentFragment,
    DocumentPolicy,
    DocumentVersion,
    DocumentVersionPageResponse,
    DocumentVersionResponse,
    Evidence,
    EvidenceLocation,
    EvidencePageResponse,
    EvidenceRef,
    IndexJob,
    KnowledgeBase,
    KnowledgeBasePageResponse,
    VersionState,
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _paginate[T](
    items: list[T], ids: list[str], limit: int, cursor: str | None
) -> tuple[list[T], str | None]:
    start = 0
    if cursor is not None:
        if cursor not in ids:
            raise Failure(422, "无效的分页游标")
        start = ids.index(cursor) + 1
    page = items[start : start + limit]
    next_cursor = ids[start + limit - 1] if start + limit < len(items) else None
    return page, next_cursor


def _to_kb(row: KnowledgeBaseRow) -> KnowledgeBase:
    return KnowledgeBase(
        kb_id=row.kb_id,
        name=row.name,
        scope=row.scope,
        owner_group_id=row.owner_group_id,
        reviewer_group_ids=list(row.reviewer_group_ids or []),
    )


def _to_version_response(doc: Version) -> DocumentVersionResponse:
    return DocumentVersionResponse(
        kb_id=doc.kb_id,
        document_id=doc.document_id,
        version_id=doc.version_id,
        document_no=doc.document_no,
        version=doc.version,
        title=doc.title,
        applicability=doc.applicability or "",
        state=doc.state,
        revision=doc.revision,
        policy=resolve_draft_policy(doc),
        effective_policy=resolve_effective_policy(doc),
    )


def _to_job(row: IndexJobRow) -> IndexJob:
    return IndexJob(
        job_id=row.job_id,
        request_id=row.request_id,
        version_id=row.version_id,
        kind=row.kind,
        state=row.state,
        error=ErrorResponse.model_validate(row.error) if row.error else None,
    )


def seed_knowledge_bases() -> None:
    ts = _now_iso()
    with database(write=True) as db:
        for item in DEFAULT_KNOWLEDGE_BASES:
            if not db.get(KnowledgeBaseRow, item["kb_id"]):
                db.add(KnowledgeBaseRow(**item, updated_at=ts))


def import_version(
    doc: DocumentVersion, checksum: str, readers: list[str], fragments: Iterable[DocumentFragment]
) -> int:
    with database(write=True) as db:
        existing = db.get(Version, doc.version_id)
        if existing:
            if existing.checksum != checksum:
                raise ValueError(f"{doc.document_no} 同版本内容发生变化")
            return 0
        pol = DocumentPolicy(
            reader_group_ids=list(readers),
            can_embed_externally=False,
            can_generate_externally=False,
        ).model_dump()
        db.add(
            Version(
                **doc.model_dump(),
                readers=readers,
                checksum=checksum,
                state="published",
                policy=pol,
                effective_policy=pol,
                updated_at=_now_iso(),
            )
        )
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


def allowed_groups(
    context: RequestContext, groups: dict[str, list[EvidenceRef]], purpose: AccessPurpose
) -> set[str]:
    """Return only groups whose complete evidence set is still authorized."""
    from itertools import batched

    ids = {ref.evidence_id for refs in groups.values() for ref in refs}
    allowed = {}
    with database() as db:
        for batch in batched(ids, 500):
            query = (
                select(Fragment.evidence_id, Version)
                .join(Version, Fragment.version_id == Version.version_id)
                .where(Fragment.evidence_id.in_(batch))
            )
            allowed.update(
                {
                    eid: (doc.version_id, doc.revision)
                    for eid, doc in db.execute(query)
                    if can_access(context, doc, purpose)
                }
            )
    return {
        key
        for key, refs in groups.items()
        if all(allowed.get(ref.evidence_id) == (ref.version_id, ref.revision) for ref in refs)
    }


def verify_refs(context: RequestContext, refs: list[EvidenceRef], purpose: AccessPurpose) -> None:
    if refs and not allowed_groups(context, {"turn": refs}, purpose):
        raise Failure(404)


def citation_metadata(
    context: RequestContext, refs: list[EvidenceRef]
) -> dict[str, tuple[DocumentVersion, EvidenceLocation]]:
    if not refs:
        return {}
    with database() as db:
        rows = db.execute(
            select(Fragment.evidence_id, Fragment.location, Version)
            .join(Version, Fragment.version_id == Version.version_id)
            .where(Fragment.evidence_id.in_({r.evidence_id for r in refs}))
        )
        metadata = {
            eid: (DocumentVersion.model_validate(doc), EvidenceLocation.model_validate(loc))
            for eid, loc, doc in rows
            if can_access(context, doc, "read")
        }
        for ref in refs:
            if ref.evidence_id not in metadata:
                raise Failure(404)
            doc, _ = metadata[ref.evidence_id]
            if doc.version_id != ref.version_id or doc.revision != ref.revision:
                raise Failure(404)
        return metadata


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


def table_stages(version_ids: set[str], table_no: int) -> dict[str, set[str]]:
    """Map process labels to their column headers in the authorized version snapshot."""
    if not version_ids:
        return {}
    query = select(Fragment.original, Fragment.location).where(
        Fragment.version_id.in_(version_ids), Fragment.table_no == table_no
    )
    with database() as db:
        columns: dict[str, set[str]] = {}
        for original, location in db.execute(query.execution_options(yield_per=100)):
            cells = DocumentFragment(original=original, location=location).cells
            if stage := cells.get("环节"):
                columns.setdefault(stage, set()).update(cells)
        return columns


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


def list_managed_kbs(
    context: RequestContext, limit: int, cursor: str | None
) -> KnowledgeBasePageResponse:
    with database() as db:
        rows = list(
            db.scalars(
                select(KnowledgeBaseRow).order_by(
                    KnowledgeBaseRow.updated_at.desc(), KnowledgeBaseRow.kb_id.desc()
                )
            )
        )
        allowed = [_to_kb(r) for r in rows if can_manage_kb(context, r)]
        page, next_cursor = _paginate(allowed, [k.kb_id for k in allowed], limit, cursor)
        return KnowledgeBasePageResponse(items=page, next_cursor=next_cursor)


def _require_managed_kb(db, context: RequestContext, kb_id: str) -> KnowledgeBaseRow:
    kb = db.get(KnowledgeBaseRow, kb_id)
    if not kb:
        raise Failure(404)
    if not can_manage_kb(context, kb):
        raise Failure(403, "无权管理该知识库")
    return kb


def list_kb_versions(
    context: RequestContext,
    kb_id: str,
    limit: int,
    cursor: str | None,
    document_no: str | None,
    state: VersionState | None,
) -> DocumentVersionPageResponse:
    with database() as db:
        _require_managed_kb(db, context, kb_id)
        stmt = (
            select(Version)
            .where(Version.kb_id == kb_id)
            .order_by(Version.updated_at.desc(), Version.version_id.desc())
        )
        if document_no:
            stmt = stmt.where(Version.document_no == document_no)
        if state:
            stmt = stmt.where(Version.state == state)
        rows = [_to_version_response(v) for v in db.scalars(stmt)]
        page, next_cursor = _paginate(rows, [v.version_id for v in rows], limit, cursor)
        return DocumentVersionPageResponse(items=page, next_cursor=next_cursor)


def get_version_for_admin(context: RequestContext, version_id: str) -> DocumentVersionResponse:
    with database() as db:
        doc = db.get(Version, version_id)
        if not doc:
            raise Failure(404)
        _require_managed_kb(db, context, doc.kb_id)
        return _to_version_response(doc)


def list_version_evidence(
    context: RequestContext, version_id: str, limit: int, cursor: str | None
) -> EvidencePageResponse:
    with database() as db:
        doc = db.get(Version, version_id)
        if not doc:
            raise Failure(404)
        kb = _require_managed_kb(db, context, doc.kb_id)
        if doc.state == "draft":
            if not can_review_kb(context, kb):
                raise Failure(403, "缺少该知识库的草稿审核权限")
        elif doc.state == "published":
            if not can_access(context, doc, "read"):
                raise Failure(403, "无权读取该已发布版本原文")
        else:
            raise Failure(404)
        rows = [
            Evidence.model_validate(f)
            for f in db.scalars(select(Fragment).where(Fragment.version_id == version_id))
        ]
        rows.sort(
            key=lambda r: (
                int(r.evidence_id.rsplit("-", 1)[1])
                if "-" in r.evidence_id and r.evidence_id.rsplit("-", 1)[1].isdigit()
                else 0
            )
        )
        page, next_cursor = _paginate(rows, [r.evidence_id for r in rows], limit, cursor)
        return EvidencePageResponse(items=page, next_cursor=next_cursor)


# Workers retain their own stop event across lifespan restarts.
abandoned_jobs: ContextVar[Event | None] = ContextVar("abandoned_jobs", default=None)


def _require_job_owner(db, job: IndexJobRow) -> None:
    abandoned = abandoned_jobs.get()
    if abandoned and abandoned.is_set():
        raise Failure(503)
    if not is_sqlite and (
        job.owner_instance_id != OWNER_ID
        or not job.lease_expires_at
        or job.lease_expires_at <= now_seconds(db)
    ):
        raise Failure(409, "索引任务租约已失效")


def create_ingest_version_and_job(
    context: RequestContext,
    kb_id: str,
    *,
    document_no: str,
    version: str,
    title: str,
    applicability: str,
    checksum: str,
    file_path: str,
    idempotency_key: str,
    job_id: str | None = None,
) -> tuple[IndexJob, bool]:
    """Create a processing version + queued ingest job, respecting 24h idempotency.

    Returns (job, is_new_job).
    """
    ts = _now_iso()
    expires = (datetime.now(UTC) + timedelta(hours=24)).isoformat().replace("+00:00", "Z")
    req_hash = sha256(
        f"{kb_id}|{document_no}|{version}|{title}|{applicability}|{checksum}".encode()
    ).hexdigest()
    with database(write=True) as db:
        # Serialize first inserts even when neither the version nor the key exists.
        db.scalar(lock_for_update(select(KnowledgeBaseRow).where(KnowledgeBaseRow.kb_id == kb_id)))
        _require_managed_kb(db, context, kb_id)
        idem = db.scalar(
            lock_for_update(
                select(AdminIdempotency).where(
                    AdminIdempotency.user_id == context.user.user_id,
                    AdminIdempotency.operation == "ingest",
                    AdminIdempotency.target_id == kb_id,
                    AdminIdempotency.idempotency_key == idempotency_key,
                )
            )
        )
        if idem and idem.expires_at > ts:
            if idem.request_hash != req_hash:
                raise Failure(409, "幂等键已用于不同的请求内容")
            existing_job = db.get(IndexJobRow, idem.job_id)
            if existing_job:
                return _to_job(existing_job), False
        elif idem:
            db.delete(idem)

        document_id = uuid5(NAMESPACE_URL, kb_id + document_no).hex
        dup = db.scalar(
            lock_for_update(
                select(Version).where(
                    Version.document_id == document_id, Version.version == version
                )
            )
        )
        if dup and (
            dup.state != "failed"
            or dup.checksum != checksum
            or dup.title != title
            or dup.applicability != applicability
        ):
            raise Failure(409, f"文档 {document_no} 的版本 {version} 已存在")

        version_id = uuid5(NAMESPACE_URL, document_id + version).hex
        empty_policy = DocumentPolicy().model_dump()
        if dup:
            db.execute(delete(Fragment).where(Fragment.version_id == dup.version_id))
            dup.state = "processing"
            dup.revision += 1
            dup.updated_at = ts
        else:
            db.add(
                Version(
                    version_id=version_id,
                    document_id=document_id,
                    kb_id=kb_id,
                    document_no=document_no,
                    title=title,
                    topic=title[:64],
                    kind="制度",
                    factory="未标工厂",
                    version=version,
                    revision=1,
                    checksum=checksum,
                    is_published=False,
                    readers=[],
                    can_generate_externally=False,
                    can_embed_externally=False,
                    applicability=applicability,
                    state="processing",
                    policy=empty_policy,
                    effective_policy=empty_policy,
                    updated_at=ts,
                )
            )
        job_id = job_id or new_id()
        job = IndexJobRow(
            job_id=job_id,
            request_id=context.request_id,
            kb_id=kb_id,
            version_id=version_id,
            kind="ingest",
            state="queued",
            owner_instance_id=None if is_sqlite else OWNER_ID,
            lease_expires_at=None if is_sqlite else lease_deadline(db),
            actor_user_id=context.user.user_id,
            expected_revision=dup.revision if dup else 1,
            file_path=file_path,
            created_at=ts,
            updated_at=ts,
        )
        db.add(job)
        db.add(
            AdminIdempotency(
                user_id=context.user.user_id,
                operation="ingest",
                target_id=kb_id,
                idempotency_key=idempotency_key,
                request_hash=req_hash,
                job_id=job_id,
                expires_at=expires,
            )
        )
        db.flush()
        return _to_job(job), True


def get_job_for_admin(context: RequestContext, job_id: str) -> IndexJob:
    with database() as db:
        job = db.get(IndexJobRow, job_id)
        if not job:
            raise Failure(404)
        _require_managed_kb(db, context, job.kb_id)
        return _to_job(job)


def load_job_raw(job_id: str) -> IndexJobRow | None:
    with database() as db:
        return db.get(IndexJobRow, job_id)


def mark_job_running(job_id: str) -> IndexJobRow | None:
    ts = _now_iso()
    with database(write=True) as db:
        job = db.scalar(lock_for_update(select(IndexJobRow).where(IndexJobRow.job_id == job_id)))
        if not job or job.state != "queued":
            return None
        _require_job_owner(db, job)
        job.state = "running"
        job.updated_at = ts
        db.flush()
        return job


def complete_ingest_job(job_id: str, fragments: list[DocumentFragment]) -> IndexJob:
    ts = _now_iso()
    with database(write=True) as db:
        job = db.scalar(lock_for_update(select(IndexJobRow).where(IndexJobRow.job_id == job_id)))
        if not job:
            raise Failure(404)
        if job.state != "running":
            return _to_job(job)
        _require_job_owner(db, job)
        doc = db.scalar(
            lock_for_update(select(Version).where(Version.version_id == job.version_id))
        )
        if not doc:
            raise Failure(404)
        if doc.state != "processing" or doc.revision != job.expected_revision:
            raise Failure(409)
        db.execute(delete(Fragment).where(Fragment.version_id == doc.version_id))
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
        doc.state = "draft"
        doc.revision += 1
        doc.updated_at = ts
        job.state = "succeeded"
        job.updated_at = ts
        db.flush()
        # A large bulk insert can run past the lease while blocking renewal.
        _require_job_owner(db, job)
        return _to_job(job)


def fail_job(
    job_id: str,
    code: str,
    message: str,
    *,
    is_retryable: bool = False,
    mark_version_failed: bool = False,
) -> IndexJob | None:
    ts = _now_iso()
    with database(write=True) as db:
        job = db.scalar(lock_for_update(select(IndexJobRow).where(IndexJobRow.job_id == job_id)))
        if not job:
            return None
        if job.state not in ("queued", "running"):
            return _to_job(job)
        _require_job_owner(db, job)
        err = ErrorResponse(
            request_id=job.request_id,
            code=code,
            message=message[:500],
            is_retryable=is_retryable,
        )
        job.state = "failed"
        job.error = err.model_dump()
        job.updated_at = ts
        if mark_version_failed:
            doc = db.scalar(
                lock_for_update(select(Version).where(Version.version_id == job.version_id))
            )
            if doc and doc.state == "processing" and job.expected_revision in (None, doc.revision):
                doc.state = "failed"
                doc.revision += 1
                doc.updated_at = ts
        db.flush()
        _require_job_owner(db, job)
        return _to_job(job)


def recover_interrupted_jobs() -> int:
    ts = _now_iso()
    recovered = 0
    uploads = []

    def cleanup_after_commit(_session):
        for job_id, file_path in uploads:
            cleanup_upload(job_id, file_path)

    with database(write=True) as db:
        stmt = select(IndexJobRow).where(IndexJobRow.state.in_(["queued", "running"]))
        if not is_sqlite:
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SET LOCAL lock_timeout='2s'"))
                db.execute(text("SET LOCAL statement_timeout='5s'"))
            stmt = stmt.where(
                or_(
                    IndexJobRow.owner_instance_id.is_(None),
                    IndexJobRow.lease_expires_at.is_(None),
                    IndexJobRow.lease_expires_at <= now_seconds(db),
                )
            ).with_for_update(skip_locked=True)
        rows = list(db.scalars(stmt))
        for job in rows:
            job.state = "failed"
            job.error = ErrorResponse(
                request_id=job.request_id,
                code="unavailable",
                message="服务重启导致后台任务中断，请重新发起",
                is_retryable=True,
            ).model_dump()
            job.updated_at = ts
            if job.kind == "ingest":
                if job.file_path:
                    uploads.append((job.job_id, job.file_path))
                doc = db.get(Version, job.version_id)
                if (
                    doc
                    and doc.state == "processing"
                    and job.expected_revision in (None, doc.revision)
                ):
                    doc.state = "failed"
                    doc.revision += 1
                    doc.updated_at = ts
            recovered += 1
        db.flush()
        if uploads:
            event.listen(db, "after_commit", cleanup_after_commit, once=True)
    return recovered


def _sync_effective_columns(doc: Version, eff: DocumentPolicy) -> None:
    doc.effective_policy = eff.model_dump()
    doc.readers = list(eff.reader_group_ids)
    doc.can_embed_externally = eff.can_embed_externally
    doc.can_generate_externally = eff.can_generate_externally


def replace_policy(
    context: RequestContext, version_id: str, revision: int, policy: DocumentPolicy
) -> DocumentVersionResponse:
    ts = _now_iso()
    dedup_readers = list(dict.fromkeys(policy.reader_group_ids))
    normalized = DocumentPolicy(
        reader_group_ids=dedup_readers,
        can_embed_externally=policy.can_embed_externally,
        can_generate_externally=policy.can_generate_externally,
    )
    with database(write=True) as db:
        doc = db.scalar(lock_for_update(select(Version).where(Version.version_id == version_id)))
        if not doc:
            raise Failure(404)
        _require_managed_kb(db, context, doc.kb_id)
        if doc.state not in ("draft", "published"):
            raise Failure(409, "当前版本状态不允许修改策略")
        if doc.revision != revision:
            raise Failure(409, "版本已变更，请刷新修订号后重试")
        doc.policy = normalized.model_dump()
        if doc.state == "published":
            cur_eff = resolve_effective_policy(doc)
            allowed_set = set(normalized.reader_group_ids)
            tightened = DocumentPolicy(
                reader_group_ids=[g for g in cur_eff.reader_group_ids if g in allowed_set],
                can_embed_externally=cur_eff.can_embed_externally
                and normalized.can_embed_externally,
                can_generate_externally=cur_eff.can_generate_externally
                and normalized.can_generate_externally,
            )
            _sync_effective_columns(doc, tightened)
        else:
            _sync_effective_columns(doc, DocumentPolicy())
        doc.revision += 1
        doc.updated_at = ts
        db.flush()
        return _to_version_response(doc)


def create_publish_job(
    context: RequestContext, version_id: str, revision: int, idempotency_key: str
) -> tuple[IndexJob, bool]:
    ts = _now_iso()
    expires = (datetime.now(UTC) + timedelta(hours=24)).isoformat().replace("+00:00", "Z")
    req_hash = sha256(f"{version_id}|{revision}".encode()).hexdigest()
    with database(write=True) as db:
        doc = db.scalar(lock_for_update(select(Version).where(Version.version_id == version_id)))
        if not doc:
            raise Failure(404)
        _require_managed_kb(db, context, doc.kb_id)
        idem = db.scalar(
            lock_for_update(
                select(AdminIdempotency).where(
                    AdminIdempotency.user_id == context.user.user_id,
                    AdminIdempotency.operation == "publish",
                    AdminIdempotency.target_id == version_id,
                    AdminIdempotency.idempotency_key == idempotency_key,
                )
            )
        )
        if idem and idem.expires_at > ts:
            if idem.request_hash != req_hash:
                raise Failure(409, "幂等键已用于不同的发布请求")
            existing_job = db.get(IndexJobRow, idem.job_id)
            if existing_job:
                return _to_job(existing_job), False
        elif idem:
            db.delete(idem)

        if doc.state not in ("draft", "published"):
            raise Failure(409, "当前版本状态不允许发布")
        if doc.revision != revision:
            raise Failure(409, "版本已变更，请刷新修订号后重试")

        prev_pub = db.scalar(
            select(Version).where(
                Version.document_id == doc.document_id,
                Version.state == "published",
            )
        )
        job_id = new_id()
        job = IndexJobRow(
            job_id=job_id,
            request_id=context.request_id,
            kb_id=doc.kb_id,
            version_id=doc.version_id,
            kind="publish",
            state="queued",
            owner_instance_id=None if is_sqlite else OWNER_ID,
            lease_expires_at=None if is_sqlite else lease_deadline(db),
            actor_user_id=context.user.user_id,
            expected_revision=revision,
            previous_version_id=prev_pub.version_id if prev_pub else None,
            previous_revision=prev_pub.revision if prev_pub else None,
            created_at=ts,
            updated_at=ts,
        )
        db.add(job)
        db.add(
            AdminIdempotency(
                user_id=context.user.user_id,
                operation="publish",
                target_id=version_id,
                idempotency_key=idempotency_key,
                request_hash=req_hash,
                job_id=job_id,
                expires_at=expires,
            )
        )
        db.flush()
        return _to_job(job), True


def load_version_for_embedding(
    version_id: str,
) -> tuple[DocumentVersion, DocumentPolicy, list[Evidence]] | None:
    with database() as db:
        doc = db.get(Version, version_id)
        if not doc:
            return None
        rows = [
            Evidence.model_validate(f)
            for f in db.scalars(select(Fragment).where(Fragment.version_id == version_id))
        ]
        return DocumentVersion.model_validate(doc), resolve_draft_policy(doc), rows


def can_build_vectors(job_id: str, version_id: str, revision: int) -> bool:
    """Recheck the policy snapshot and lease immediately before sending texts."""
    with database() as db:
        job = db.get(IndexJobRow, job_id)
        if not job or job.state != "running" or job.version_id != version_id:
            return False
        doc = db.get(Version, version_id)
        _require_job_owner(db, job)
        return (
            doc is not None
            and doc.state in ("draft", "published")
            and doc.revision == revision == job.expected_revision
        )


def activate_version(
    job_id: str, install_vectors: Callable[[], None] | None = None
) -> tuple[IndexJob, str | None]:
    """Atomically switch published version while verifying both candidate and previous revisions."""
    ts = _now_iso()
    conflict_msg: str | None = None
    retired_id: str | None = None
    with database(write=True) as db:
        job = db.scalar(lock_for_update(select(IndexJobRow).where(IndexJobRow.job_id == job_id)))
        if not job:
            raise Failure(404)
        if job.state != "running":
            return _to_job(job), None
        _require_job_owner(db, job)
        # Serialize first publications even when no published Version exists yet.
        db.scalar(
            lock_for_update(select(KnowledgeBaseRow).where(KnowledgeBaseRow.kb_id == job.kb_id))
        )
        doc = db.scalar(
            lock_for_update(select(Version).where(Version.version_id == job.version_id))
        )
        if (
            not doc
            or doc.state not in ("draft", "published")
            or doc.revision != job.expected_revision
        ):
            conflict_msg = "候选版本在发布期间已发生变更，发布已中止"
        else:
            current_pubs = list(
                db.scalars(
                    lock_for_update(
                        select(Version).where(
                            Version.document_id == doc.document_id,
                            Version.state == "published",
                        )
                    )
                )
            )
            if job.previous_version_id is None:
                if current_pubs:
                    conflict_msg = "逻辑文档已存在新发布的生效版本，发布已中止"
            else:
                if (
                    len(current_pubs) != 1
                    or current_pubs[0].version_id != job.previous_version_id
                    or current_pubs[0].revision != job.previous_revision
                ):
                    conflict_msg = "原生效版本已发生变更，发布已中止"
                elif current_pubs[0].version_id != doc.version_id:
                    old_doc = current_pubs[0]
                    old_doc.state = "retired"
                    old_doc.is_published = False
                    _sync_effective_columns(old_doc, DocumentPolicy())
                    old_doc.revision += 1
                    old_doc.updated_at = ts
                    retired_id = old_doc.version_id
                    db.flush()

        if conflict_msg is not None:
            job.state = "failed"
            job.error = ErrorResponse(
                request_id=job.request_id,
                code="conflict",
                message=conflict_msg,
                is_retryable=False,
            ).model_dump()
            job.updated_at = ts
            db.flush()
            _require_job_owner(db, job)
            return _to_job(job), None

        assert doc is not None
        # Fencing the side effect prevents stale workers writing the same vector IDs.
        _require_job_owner(db, job)
        if install_vectors is not None:
            install_vectors()
        draft_pol = resolve_draft_policy(doc)
        doc.state = "published"
        doc.is_published = True
        _sync_effective_columns(doc, draft_pol)
        doc.revision += 1
        doc.updated_at = ts
        job.state = "succeeded"
        job.updated_at = ts
        db.flush()
        _require_job_owner(db, job)
        return _to_job(job), retired_id


def retire_version(context: RequestContext, version_id: str, revision: int) -> None:
    ts = _now_iso()
    with database(write=True) as db:
        doc = db.scalar(lock_for_update(select(Version).where(Version.version_id == version_id)))
        if not doc:
            raise Failure(404)
        _require_managed_kb(db, context, doc.kb_id)
        if doc.state == "retired":
            raise Failure(409, "版本已撤回")
        if doc.revision != revision:
            raise Failure(409, "版本已变更，请刷新修订号后重试")
        doc.state = "retired"
        doc.is_published = False
        _sync_effective_columns(doc, DocumentPolicy())
        doc.revision += 1
        doc.updated_at = ts
        db.flush()


def require_manage_kb(context: RequestContext, kb_id: str) -> None:
    with database() as db:
        _require_managed_kb(db, context, kb_id)


def filter_readable_version_ids(
    context: RequestContext, kb_id: str, version_ids: list[str]
) -> list[str]:
    if not version_ids:
        return []
    with database() as db:
        docs = list(
            db.scalars(
                select(Version).where(Version.kb_id == kb_id, Version.version_id.in_(version_ids))
            )
        )
        allowed = {doc.version_id for doc in docs if can_access(context, doc, "read")}
        return [vid for vid in version_ids if vid in allowed]
