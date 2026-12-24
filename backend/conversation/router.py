from fastapi import APIRouter

from backend.auth.dependencies import Session
from backend.conversation import service
from backend.conversation.model import Rename

api = APIRouter()


@api.get("/conversations")
async def history(s: Session):
    return service.history(s)


@api.get("/conversations/{cid}")
async def detail(cid: str, s: Session):
    return service.detail(cid, s)


@api.patch("/conversations/{cid}", status_code=204)
async def rename(cid: str, data: Rename, s: Session):
    service.rename(cid, data.title, s)


@api.delete("/conversations/{cid}", status_code=204)
async def delete(cid: str, s: Session):
    service.delete(cid, s)


@api.get("/sources/{source_id}")
async def preview(source_id: str, s: Session):
    return service.preview(source_id, s)


@api.get("/turns/{turn_id}/trace")
async def trace(turn_id: str, s: Session):
    return service.trace(turn_id, s)
