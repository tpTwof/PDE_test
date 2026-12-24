import json
from contextlib import aclosing

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from backend.agent.model import Question
from backend.agent.service import begin
from backend.auth.dependencies import Session

api = APIRouter()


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
