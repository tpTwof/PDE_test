from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request, UploadFile

from backend.api.dependencies import admin
from backend.api.schemas import Policy, Rebuild
from backend.domain.documents import DEPTS
from backend.domain.errors import require
from backend.services import documents as service
from backend.services import indexing

api = APIRouter(dependencies=[Depends(admin)])


@api.get("/admin/documents")
async def documents():
    return service.list_documents()


@api.put("/admin/documents/{document_id}/policy")
async def policy(document_id: str, data: Policy):
    return service.change_policy(document_id, data.model_dump())


@api.delete("/admin/documents/{document_id}", status_code=204)
async def withdraw(document_id: str):
    service.withdraw(document_id)


@api.post("/admin/documents", status_code=202)
async def upload(
    req: Request,
    tasks: BackgroundTasks,
    file: UploadFile,
    department: str = Form(),
    document_no: str = Form(),
    version: str = Form(),
):
    fields = await req.form()
    require(len(fields.multi_items()) == 4 and department in DEPTS, 422)
    require(file.filename.lower().endswith(".docx"), 415)
    raw = await file.read(10000001)
    require(len(raw) <= 10000000, 413)
    return service.upload(
        tasks.add_task, raw, department, document_no, version, file.filename
    )


@api.post("/admin/rebuild", status_code=202)
async def rebuild(data: Rebuild, tasks: BackgroundTasks):
    return indexing.rebuild(data.department, tasks.add_task)


@api.get("/admin/jobs/{job_id}")
async def progress(job_id: str):
    return service.progress(job_id)
