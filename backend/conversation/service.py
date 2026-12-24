from backend.common.errors import require
from backend.conversation import crud
from backend.document.crud import can_read_chunk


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


def detail(cid, s):
    c = crud.existing(cid, s)
    require(all(authorized(src["chunk_id"], s) for src in crud.sources(c)))
    return c["messages"]


def rename(cid, title, s):
    require(0 < len(title.strip()) <= 80, 422)
    crud.rename(cid, title.strip(), s)


def history(s):
    return [
        {"id": cid, "title": c["title"], "count": len(c["messages"])}
        for cid, c in crud.recent(s)
        if c["messages"]
    ]


def delete(cid, s):
    c = crud.existing(cid, s)
    require(not c["busy"], 409)
    crud.delete(cid, s)
