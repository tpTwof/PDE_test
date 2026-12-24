import asyncio
import logging

from backend.agent import generation
from backend.agent.query import split
from backend.auth import service as auth
from backend.common.errors import AppError, error, require
from backend.common.ids import uid
from backend.conversation import crud as conversations
from backend.document.crud import revision


def begin(question, conv, sid, s):
    q = question.strip()
    require(0 < len(q) <= 2000, 422)

    conv, turn, previous = conversations.start_turn(s, conv, q)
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
            prev = previous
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
            conversations.save_turn(s, conv, turn, q, parts, traces, sources, prev)
            yield ("done", {"parts": parts})
        except AppError as e:
            yield ("error", error(e.status_code))
        except Exception:
            logging.getLogger(__name__).exception("问答失败")
            yield ("error", error(503))
        finally:
            conversations.finish_turn(s, conv, turn)

    return stream()
