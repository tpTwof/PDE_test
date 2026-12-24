import asyncio
import logging
from copy import deepcopy

from backend.domain.documents import restrict_policy, uid
from backend.domain.errors import error, require
from backend.infra import cloud, word
from backend.infra.repository import docs, revision, save
from backend.services import retrieval

jobs = {}
building = set()


def public(d):
    return {k: v for k, v in d.items() if k not in ("published", "vector", "batch")}


def list_documents():
    return [public(d) for d in docs.values()]


def change_policy(document_id, policy):
    require(document_id in docs)
    d = docs[document_id]
    roles = policy["roles"]
    require(d["state"] != "withdrawn" and len(set(roles)) == len(roles), 409)
    d = restrict_policy(d, policy)
    save(d["department"], [d])
    return public(d)


def withdraw(document_id):
    require(document_id in docs)
    d = dict(docs[document_id], state="withdrawn")
    save(d["department"], [d])


def job(tasks, fn, *args):
    j = {"job_id": uid(), "state": "queued"}
    jobs[j["job_id"]] = j

    async def run():
        j.update(state="running")
        try:
            result = await fn(*args)
            j.update(state="succeeded", **result)
        except Exception as e:  # noqa: BLE001 - isolate provider/job failures without logging sensitive payloads
            logging.getLogger(__name__).warning("job failed (%s)", type(e).__name__)
            j.update(state="failed", error=error(422 if fn == ingest else 503))

    tasks(run)
    return j.copy()


def duplicate(dep, no, ver):
    return any(
        (d["department"], d["document_no"], d["version"]) == (dep, no, ver)
        for d in docs.values()
    )


async def ingest(raw, dep, no, ver, factory):
    d, rows = await asyncio.to_thread(word.parse, raw, dep, no, ver, factory)
    require(not duplicate(dep, no, ver), 409)
    save(dep, [d], [(d, raw, rows)])
    return {"document_id": d["document_id"]}


def upload(tasks, raw, department, document_no, version, filename):
    require(not duplicate(department, document_no, version), 409)
    return job(tasks, ingest, raw, department, document_no, version, "两江" in filename)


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
                await asyncio.to_thread(retrieval.terms, d["document_id"])
                d["vector"] = await asyncio.to_thread(
                    cloud.build, d, lambda: revision[dep] == rev, docs[d["document_id"]]
                )
            else:
                d["state"] = "pending"
        require(revision[dep] == rev, 409)
        save(dep, changes)
        return {"batch_id": batch}
    finally:
        building.discard(dep)


def rebuild(dep, tasks):
    changes = [
        deepcopy(d)
        for d in docs.values()
        if d["department"] == dep and d["state"] != "withdrawn"
    ]
    pending = [d["document_no"] for d in changes if d["state"] == "pending"]
    require(dep not in building and len(pending) == len(set(pending)), 409)
    building.add(dep)
    return job(tasks, publish, dep, changes, revision[dep])


def progress(job_id):
    require(job_id in jobs)
    return jobs[job_id]
