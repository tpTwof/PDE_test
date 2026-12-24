from backend.config.business import EVIDENCE_LIMIT
from backend.domain.documents import uid


def select(entries, hits, chapter, stage, table, words):
    best = []
    for h in hits[:EVIDENCE_LIMIT]:
        d, r = entries[h["chunk_id"]]
        if not r["chapter"].startswith(chapter + " "):
            continue
        if stage:
            if (
                not r["location"].startswith(table + "第")
                or not r["original"].startswith("节点 | 环节")
                or f" | {stage} | " not in r["original"]
            ):
                continue
        else:
            relevant = [
                w
                for w in words
                if len(w) > 1
                and w not in d["title"] + d["document_no"] + "什么如何多少请问规定"
            ]
            if not any(w in r["original"] for w in relevant):
                continue
        best.append((d, r, h))
    return best


def cite(d, r, h, refs, part):
    h["cited"] = True
    src = {k: d[k] for k in ("title", "department", "document_no", "version")}
    src.update(
        source_id=uid(),
        chunk_id=h["chunk_id"],
        chapter=r["chapter"],
        location=r["location"],
    )
    refs[src["source_id"]] = {"source": src, "original": r["original"]}
    part["sources"].append(src)
