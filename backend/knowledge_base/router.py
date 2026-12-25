from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Header, Query, UploadFile

from backend.auth.router import require_maintain
from backend.auth.schema import RequestContext
from backend.core.exceptions import Failure

from . import service
from .schema import (
    DocumentPolicy,
    DocumentVersionPageResponse,
    DocumentVersionResponse,
    EvidencePageResponse,
    IndexJob,
    KnowledgeBasePageResponse,
    VersionState,
)

router = APIRouter()


@router.get(
    "/admin/knowledge-bases",
    operation_id="listKnowledgeBases",
    response_model=KnowledgeBasePageResponse,
    response_model_exclude_none=True,
)
def list_knowledge_bases(
    context: Annotated[RequestContext, Depends(require_maintain)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
) -> KnowledgeBasePageResponse:
    return service.list_knowledge_bases(context, limit, cursor)


@router.get(
    "/admin/knowledge-bases/{kb_id}/versions",
    operation_id="listDocumentVersions",
    response_model=DocumentVersionPageResponse,
    response_model_exclude_none=True,
)
def list_document_versions(
    kb_id: str,
    context: Annotated[RequestContext, Depends(require_maintain)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
    document_no: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    state: VersionState | None = None,
) -> DocumentVersionPageResponse:
    return service.list_kb_versions(context, kb_id, limit, cursor, document_no, state)


@router.post(
    "/admin/knowledge-bases/{kb_id}/versions",
    status_code=202,
    operation_id="uploadDocumentVersion",
    response_model=IndexJob,
    response_model_exclude_none=True,
)
async def upload_document_version(
    kb_id: str,
    context: Annotated[RequestContext, Depends(require_maintain)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
    file: Annotated[UploadFile, File()],
    document_no: Annotated[str, Form()],
    version: Annotated[str, Form()],
    title: Annotated[str, Form()],
    applicability: Annotated[str, Form()],
) -> IndexJob:
    data = await file.read(service.MAX_UPLOAD_BYTES + 1)
    if len(data) > service.MAX_UPLOAD_BYTES:
        raise Failure(413, "上传文件超过 10 MiB 限制")
    return service.ingest_document(
        context,
        kb_id,
        filename=file.filename or "",
        content_type=file.content_type or "",
        content=data,
        document_no=document_no,
        version=version,
        title=title,
        applicability=applicability,
        idempotency_key=idempotency_key,
    )


@router.get(
    "/admin/versions/{version_id}",
    operation_id="getDocumentVersion",
    response_model=DocumentVersionResponse,
    response_model_exclude_none=True,
)
def get_document_version(
    version_id: str,
    context: Annotated[RequestContext, Depends(require_maintain)],
) -> DocumentVersionResponse:
    return service.get_version(context, version_id)


@router.get(
    "/admin/versions/{version_id}/evidence",
    operation_id="listVersionEvidence",
    response_model=EvidencePageResponse,
    response_model_exclude_none=True,
)
def list_version_evidence(
    version_id: str,
    context: Annotated[RequestContext, Depends(require_maintain)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
) -> EvidencePageResponse:
    return service.list_version_evidence(context, version_id, limit, cursor)


@router.get(
    "/admin/jobs/{job_id}",
    operation_id="getIndexJob",
    response_model=IndexJob,
    response_model_exclude_none=True,
)
def get_index_job(
    job_id: str,
    context: Annotated[RequestContext, Depends(require_maintain)],
) -> IndexJob:
    return service.get_job(context, job_id)


@router.put(
    "/admin/versions/{version_id}/policy",
    operation_id="replaceDocumentPolicy",
    response_model=DocumentVersionResponse,
    response_model_exclude_none=True,
)
def replace_document_policy(
    version_id: str,
    body: DocumentPolicy,
    context: Annotated[RequestContext, Depends(require_maintain)],
    revision: Annotated[int, Header(alias="X-Revision", ge=1)],
) -> DocumentVersionResponse:
    return service.replace_policy(context, version_id, revision, body)


@router.post(
    "/admin/versions/{version_id}/publications",
    status_code=202,
    operation_id="publishDocumentVersion",
    response_model=IndexJob,
    response_model_exclude_none=True,
)
def publish_document_version(
    version_id: str,
    context: Annotated[RequestContext, Depends(require_maintain)],
    revision: Annotated[int, Header(alias="X-Revision", ge=1)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> IndexJob:
    return service.publish_version(context, version_id, revision, idempotency_key)


@router.delete(
    "/admin/versions/{version_id}",
    status_code=204,
    operation_id="retireDocumentVersion",
)
def retire_document_version(
    version_id: str,
    context: Annotated[RequestContext, Depends(require_maintain)],
    revision: Annotated[int, Header(alias="X-Revision", ge=1)],
) -> None:
    service.retire_version(context, version_id, revision)
