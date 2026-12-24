import asyncio
from copy import deepcopy

from backend.common.errors import require
from backend.common.ids import uid
from backend.document.crud import docs, revision, save
from backend.rag import vectorstore
from backend.rag.keywords import terms

building = set()


async def publish(dep, changes, rev):
    batch = uid()
    try:
        pending = {
            d["document_no"]
            for d in changes
            if d["state"] == "pending" and d["policy"]["roles"]
        }
        for d in changes:
            if d["state"] == "active" and d["document_no"] in pending:
                d["state"] = "withdrawn"
            elif d["policy"]["roles"]:
                d.update(batch=batch, state="active", published=deepcopy(d["policy"]))
                await asyncio.to_thread(terms, d["document_id"])
                d["vector"] = await asyncio.to_thread(
                    vectorstore.build,
                    d,
                    lambda: revision[dep] == rev,
                    docs[d["document_id"]],
                )
            else:
                d["state"] = "pending"
        require(revision[dep] == rev, 409)
        save(dep, changes)
        return {"batch_id": batch}
    finally:
        building.discard(dep)


def prepare_rebuild(dep):
    changes = [
        deepcopy(d)
        for d in docs.values()
        if d["department"] == dep and d["state"] != "withdrawn"
    ]
    pending = [d["document_no"] for d in changes if d["state"] == "pending"]
    require(dep not in building and len(pending) == len(set(pending)), 409)
    building.add(dep)
    return changes, revision[dep]
