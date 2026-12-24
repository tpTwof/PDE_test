"""Store conversations in the current login session."""

from backend.common.errors import require
from backend.common.ids import uid


def start_turn(s, conv, question):
    if conv is None:
        conv = uid()
        s["convs"][conv] = {
            "busy": False,
            "prev": None,
            "title": question[:48],
            "messages": [],
        }
    require(conv in s["convs"])
    c = s["convs"][conv]
    require(not c["busy"], 409)
    c["busy"] = True
    turn = uid()
    s["turns"][turn] = None
    return conv, turn, c["prev"]


def save_turn(s, conv, turn, question, parts, traces, sources, prev):
    c = s["convs"][conv]
    s["sources"].update(sources)
    s["turns"][turn] = traces
    c["prev"] = prev
    c["messages"].append({"id": turn, "question": question, "parts": parts})
    # Keep completed conversations in order of last activity.
    s["convs"][conv] = s["convs"].pop(conv)


def finish_turn(s, conv, turn):
    c = s["convs"][conv]
    c["busy"] = False
    if not c["messages"]:
        s["convs"].pop(conv)
    if s["turns"][turn] is None:
        del s["turns"][turn]


def recent(s):
    return reversed(s["convs"].items())


def existing(cid, s):
    c = s["convs"].get(cid)
    require(c and c["messages"])
    return c


def sources(c):
    for msg in c["messages"]:
        for part in msg["parts"]:
            yield from part["sources"]


def rename(cid, title, s):
    existing(cid, s)["title"] = title


def delete(cid, s):
    c = s["convs"][cid]
    for msg in c["messages"]:
        s["turns"].pop(msg["id"], None)
    for src in sources(c):
        s["sources"].pop(src["source_id"], None)
    del s["convs"][cid]
