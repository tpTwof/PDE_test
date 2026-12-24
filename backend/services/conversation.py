from backend.domain.errors import require
from backend.infra.database.documents import can_read_chunk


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
