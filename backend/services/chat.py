import asyncio
import logging

from backend.domain.documents import uid
from backend.domain.errors import AppError, error, require
from backend.domain.query import split
from backend.infra.database.documents import revision
from backend.services import auth
from backend.services.rag import generation


def begin(question, conv, sid, s):
    q = question.strip()
    require(0 < len(q) <= 2000, 422)

    if conv is None:
        conv = uid()
        s["convs"][conv] = {
            "busy": False,
            "prev": None,
            "title": q[:48],
            "messages": [],
        }
    require(conv in s["convs"])
    c = s["convs"][conv]
    require(not c["busy"], 409)
    c["busy"] = True
    turn = uid()
    s["turns"][turn] = None
    snapshot = revision.copy()

    def check():
        require(auth.current(sid) is s, 401)
        require(revision == snapshot, 409)

    async def stream():
        try:
            yield (
                "start",
                {"request_id": uid(), "conversation_id": conv, "turn_id": turn},
            )
            parts, traces, sources = [], [], {}
            prev = c["prev"]
            for n, (query, topic) in enumerate(split(q, prev), 1):
                check()
                p, t, refs = await asyncio.to_thread(
                    generation.answer, query, topic, s["user"]["role"], n, check
                )
                check()
                parts.append(p)
                traces.append(t)
                sources.update(refs)
                if p["status"] in ("answered", "clarify", "evidence_only"):
                    prev = (query[:2000], topic)
                for i in range(0, len(p["text"]), 3):
                    check()
                    yield ("delta", {"part": n, "text": p["text"][i : i + 3]})
                    await asyncio.sleep(0.012)
            check()
            s["sources"].update(sources)
            s["turns"][turn] = traces
            c["prev"] = prev
            c["messages"].append({"id": turn, "question": q, "parts": parts})
            # Keep completed conversations in order of last activity.
            s["convs"][conv] = s["convs"].pop(conv)
            yield ("done", {"parts": parts})
        except AppError as e:
            yield ("error", error(e.status_code))
        except Exception:
            logging.getLogger(__name__).exception("问答失败")
            yield ("error", error(503))
        finally:
            c["busy"] = False
            if not c["messages"]:
                s["convs"].pop(conv, None)
            if s["turns"][turn] is None:
                del s["turns"][turn]

    return stream()
