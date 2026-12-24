import asyncio
import logging

from backend.common.errors import error, require
from backend.common.ids import uid
from backend.document.crud import docs, save
from backend.document.permissions import restrict_policy
from backend.rag.offline import indexing, parser

jobs = {}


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
    d, rows = await asyncio.to_thread(parser.parse, raw, dep, no, ver, factory)
    require(not duplicate(dep, no, ver), 409)
    save(dep, [d], [(d, raw, rows)])
    return {"document_id": d["document_id"]}


def upload(tasks, raw, department, document_no, version, filename):
    require(not duplicate(department, document_no, version), 409)
    return job(tasks, ingest, raw, department, document_no, version, "两江" in filename)


def progress(job_id):
    require(job_id in jobs)
    return jobs[job_id]


def rebuild(dep, tasks):
    changes, revision = indexing.prepare_rebuild(dep)
    return job(tasks, indexing.publish, dep, changes, revision)
