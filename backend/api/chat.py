import json
from contextlib import aclosing

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from backend.api.dependencies import Session
from backend.api.schemas import Question, Rename
from backend.services import conversation as conversations
from backend.services.chat import begin

api = APIRouter()


@api.get("/conversations")
async def history(s: Session):
    return conversations.history(s)


@api.get("/conversations/{cid}")
async def detail(cid: str, s: Session):
    return conversations.detail(cid, s)


@api.patch("/conversations/{cid}", status_code=204)
async def rename(cid: str, data: Rename, s: Session):
    conversations.rename(cid, data.title, s)


@api.delete("/conversations/{cid}", status_code=204)
async def delete(cid: str, s: Session):
    conversations.delete(cid, s)


@api.get("/sources/{source_id}")
async def preview(source_id: str, s: Session):
    return conversations.preview(source_id, s)


@api.get("/turns/{turn_id}/trace")
async def trace(turn_id: str, s: Session):
    return conversations.trace(turn_id, s)


def event(key, data):
    return "event: " + key + "\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"


@api.post("/chat/stream")
async def chat(data: Question, req: Request, s: Session):
    events = begin(data.question, data.conversation_id, req.cookies["sid"], s)

    async def stream():
        async with aclosing(events):
            async for key, payload in events:
                yield event(key, payload)

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )
