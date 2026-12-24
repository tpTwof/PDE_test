import asyncio
import logging

from backend.domain.documents import uid
from backend.domain.errors import AppError, error, require
from backend.domain.query import split
from backend.infra.repository import can_read_chunk, revision
from backend.services import answers, auth


def authorized(key, s):
    return can_read_chunk(key, s["user"]["role"])


def preview(source_id, s):
    item = s["sources"].get(source_id)
    require(item and authorized(item["source"]["chunk_id"], s))
    return item


def trace(turn_id, s):
    require("trace" in s["user"]["permissions"], 403)
    require(turn_id in s["turns"])
    parts = s["turns"][turn_id]
    require(parts is not None, 409)
    require(all(authorized(h["chunk_id"], s) for p in parts for h in p["hits"]))
    return {"turn_id": turn_id, "parts": parts}


def history(s):
    return [
        {"id": cid, "title": c["title"], "count": len(c["messages"])}
        for cid, c in reversed(s["convs"].items())
        if c["messages"]
    ]


def existing(cid, s):
    c = s["convs"].get(cid)
    require(c and c["messages"])
    return c


def sources(c):
    for msg in c["messages"]:
        for part in msg["parts"]:
            yield from part["sources"]


def detail(cid, s):
    c = existing(cid, s)
    require(all(authorized(src["chunk_id"], s) for src in sources(c)))
    return c["messages"]


def rename(cid, title, s):
    require(0 < len(title.strip()) <= 80, 422)
    existing(cid, s)["title"] = title.strip()


def delete(cid, s):
    c = existing(cid, s)
    require(not c["busy"], 409)
    for msg in c["messages"]:
        s["turns"].pop(msg["id"], None)
    for src in sources(c):
        s["sources"].pop(src["source_id"], None)
    del s["convs"][cid]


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
                    answers.answer, query, topic, s["user"]["role"], n, check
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
