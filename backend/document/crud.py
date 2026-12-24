import json
import sqlite3
from contextlib import closing
from threading import RLock

from backend.common.ids import uid
from backend.config import DATA
from backend.config.paths import database_dir, knowledge_dir
from backend.document.model import DEPTS
from backend.document.permissions import readable
from backend.rag.offline.parser import parse

LOCK = RLock()
docs = {}
chunks = {}
revision = dict.fromkeys(DEPTS, 0)


def db(dep):
    return closing(sqlite3.connect(database_dir(DATA) / (dep + ".sqlite")))


def save(dep, changes, additions=()):
    with LOCK, db(dep) as conn:
        for d, raw, rows in additions:
            conn.execute(
                "insert into files values(?,?,?)",
                (d["document_id"], raw, json.dumps(rows, ensure_ascii=False)),
            )
        for d in changes:
            conn.execute(
                "insert or replace into meta values(?,?)",
                (d["document_id"], json.dumps(d, ensure_ascii=False)),
            )
        conn.commit()
        docs.update({d["document_id"]: d for d in changes})
        chunks.update({d["document_id"]: r for d, _, r in additions})
        revision[dep] += 1


def init():
    database_dir(DATA).mkdir(parents=True, exist_ok=True)
    for dep, label in DEPTS.items():
        with db(dep) as conn:
            conn.executescript(
                "create table if not exists files(id text primary key, raw blob, rows text);"
                "create table if not exists meta(id text primary key, info text);"
            )
            for k, info, rows in conn.execute(
                "select id,info,rows from meta join files using(id)"
            ):
                docs[k], chunks[k] = json.loads(info), json.loads(rows)
        if not any(d["department"] == dep for d in docs.values()):
            batch = uid()
            added = []
            for p in sorted(knowledge_dir(dep, label).glob("*.docx")):
                if p.name.startswith("~"):
                    continue
                raw = p.read_bytes()
                d, rows = parse(raw, dep, factory="两江" in p.name)
                d["batch"] = batch
                added.append((d, raw, rows))
            if len(added) != (22 if dep == "hr" else 23):
                raise ValueError("初始知识库文件数量不符")
            save(dep, [x[0] for x in added], added)
    print(len(docs), sum(map(len, chunks.values())), flush=True)


def visible(role):
    with LOCK:
        return [d for d in docs.values() if readable(d, role)]


def can_read_chunk(key, role):
    doc, batch, _ = key.split("_")
    with LOCK:
        d = docs.get(doc)
        return bool(d and d["batch"] == batch and readable(d, role))
