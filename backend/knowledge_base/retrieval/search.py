import re

from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from pydantic import Field
from rank_bm25 import BM25Plus

from ..schema import DocumentVersion, Evidence, RetrievalHit


def fuse_rankings(
    keyword: list[RetrievalHit], vector: list[RetrievalHit], *, k: int = 60, top_k: int = 20
) -> list[RetrievalHit]:
    """Reciprocal Rank Fusion over keyword and vector top-K lists.

    Score = sum(1 / (k + rank)) with 0 when absent. Ties break by evidence_id ascending.
    """
    merged: dict[str, dict] = {}
    for hit in keyword[:top_k]:
        if hit.keyword_rank is None:
            continue
        entry = merged.setdefault(
            hit.evidence_id,
            {
                "evidence_id": hit.evidence_id,
                "version_id": hit.version_id,
                "keyword_rank": None,
                "vector_rank": None,
                "score": 0.0,
            },
        )
        if entry["keyword_rank"] is None or hit.keyword_rank < entry["keyword_rank"]:
            entry["keyword_rank"] = hit.keyword_rank
    for hit in vector[:top_k]:
        if hit.vector_rank is None:
            continue
        entry = merged.setdefault(
            hit.evidence_id,
            {
                "evidence_id": hit.evidence_id,
                "version_id": hit.version_id,
                "keyword_rank": None,
                "vector_rank": None,
                "score": 0.0,
            },
        )
        if entry["vector_rank"] is None or hit.vector_rank < entry["vector_rank"]:
            entry["vector_rank"] = hit.vector_rank

    for entry in merged.values():
        score = 0.0
        if entry["keyword_rank"] is not None:
            score += 1.0 / (k + entry["keyword_rank"])
        if entry["vector_rank"] is not None:
            score += 1.0 / (k + entry["vector_rank"])
        entry["score"] = score

    ordered = sorted(merged.values(), key=lambda x: (-x["score"], x["evidence_id"]))
    return [
        RetrievalHit(
            evidence_id=item["evidence_id"],
            version_id=item["version_id"],
            keyword_rank=item["keyword_rank"],
            vector_rank=item["vector_rank"],
            fused_rank=rank,
        )
        for rank, item in enumerate(ordered, 1)
    ]


def tokens(text: str) -> list[str]:
    text = re.sub(r"[的了呢吗是与及和]", " ", text)
    return re.findall(r"(?=([\u4e00-\u9fff]{2}|[a-zA-Z0-9]+))", text.lower())


def matches_title(text: str, field: str) -> bool:
    return any(
        t in text for t in tokens(field) if t not in ("管理", "工作", "记录", "作业", "操作")
    )


def narrow_documents(docs: list[DocumentVersion], text: str) -> list[DocumentVersion]:
    kind = re.search(
        r"作业手册|工作指引|台账记录|实施方案|操作流程|手册|指引|台账(?!维护|登记|更新|建立)",
        text,
    )
    if kind:
        docs = [doc for doc in docs if kind[0] in doc.kind]
    matches = [d for d in docs if matches_title(text, d.topic)]
    if matches:
        docs = matches
    return docs


class KeywordRetriever(BaseRetriever):
    rows: list[Evidence]
    titles: dict[str, str]
    sections: dict[str, str] = Field(default_factory=dict)
    top_k: int = 20

    def _get_relevant_documents(self, query: str) -> list[Document]:
        corpus = [
            tokens(f"{self.sections[r.evidence_id]} {r.original}")
            if self.sections.get(r.evidence_id)
            else tokens(r.original)
            for r in self.rows
        ]
        terms = tokens(re.sub(r"[A-Za-z]+-\d{4}-\d+|第\s*\d+\s*章|[Vv]\d+(?:\.\d+)?", "", query))
        if not terms:
            return []
        scores = BM25Plus(corpus).get_scores(terms)
        # A document title alone cannot substantiate a claim.
        term_set = set(terms) - {
            "管理",
            "工作",
            "手册",
            "指引",
            "规定",
            "请问",
            "制度",
            "如何",
            "什么",
            "多少",
            "哪些",
            "要求",
            "可以",
            "需要",
            "怎么",
            "是否",
            "相关",
            "流程",
            "作业",
        }
        names = {token for title in self.titles.values() for token in tokens(title)}
        term_set -= names
        if "范围" in query:
            term_set.add("适用")
        ranked = sorted(range(len(scores)), key=lambda i: (-scores[i], self.rows[i].evidence_id))
        return [
            Document(page_content=self.rows[i].original, metadata={"index": i})
            for i in ranked
            if term_set.intersection(corpus[i])
            and not re.match(r"^第\d+章\s", self.rows[i].original)
            and not self.rows[i].original.startswith(("图 ", "表 "))
        ][: self.top_k]
