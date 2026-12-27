import re

from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from pydantic import Field
from rank_bm25 import BM25Plus

from backend.core import timing

from ..schema import DocumentVersion, Evidence, RetrievalHit, RetrievalMetrics
from .cache import token_cache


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


QUESTION_PARTICLES = {
    "请问",
    "如何",
    "什么",
    "多少",
    "哪些",
    "可以",
    "需要",
    "怎么",
    "是否",
    "相关",
    "一下",
}
TITLE_WEIGHT = 0.25
PARTICLE_WEIGHT = 0.05
CORE_WEIGHT = 1.0
MIN_WEIGHT_RATIO = 0.30


class KeywordRetriever(BaseRetriever):
    rows: list[Evidence]
    titles: dict[str, str]
    sections: dict[str, str] = Field(default_factory=dict)
    top_k: int = 20
    revisions: dict[str, int] = Field(default_factory=dict)
    epoch: int = -1
    metrics: RetrievalMetrics = Field(default_factory=RetrievalMetrics)

    def _get_relevant_documents(self, query: str) -> list[Document]:
        corpus = []
        with timing.span("tokenize"):
            for row in self.rows:
                section = self.sections.get(row.evidence_id)
                text = (
                    f"{section} {row.original}"
                    if row.location.table_no is None and section
                    else row.original
                )
                if row.version_id in self.revisions:
                    words, hit = token_cache.get(
                        row, self.revisions[row.version_id], text, self.epoch, tokens
                    )
                    self.metrics.bm25_cache_hits += int(hit)
                    self.metrics.bm25_cache_misses += int(not hit)
                else:
                    words = tokens(text)
                corpus.append(words)
        terms = tokens(re.sub(r"[A-Za-z]+-\d{4}-\d+|第\s*\d+\s*章|[Vv]\d+(?:\.\d+)?", "", query))
        if not terms:
            return []

        title_tokens = {token for title in self.titles.values() for token in tokens(title)}
        unique_terms = list(dict.fromkeys(terms))
        weights: dict[str, float] = {}
        for t in unique_terms:
            if t in QUESTION_PARTICLES:
                weights[t] = PARTICLE_WEIGHT
            elif t in title_tokens:
                weights[t] = TITLE_WEIGHT
            else:
                weights[t] = CORE_WEIGHT
        if "范围" in query and "适用" not in weights:
            weights["适用"] = CORE_WEIGHT
            unique_terms.append("适用")

        total_weight = sum(weights.values())
        if total_weight <= 0:
            return []

        with timing.span("bm25_build"):
            bm25 = BM25Plus(corpus)
        with timing.span("bm25_score"):
            doc_term_sets = bm25.doc_freqs
            term_scores = {t: bm25.get_scores([t]) for t in unique_terms}
            combined = [
                sum(
                    weights[t] * float(term_scores[t][i])
                    for t in unique_terms
                    if t in doc_term_sets[i]
                )
                for i in range(len(self.rows))
            ]
            ranked = sorted(
                range(len(combined)), key=lambda i: (-combined[i], self.rows[i].evidence_id)
            )
        results: list[Document] = []
        for i in ranked:
            if re.match(r"^第\d+章\s", self.rows[i].original) or self.rows[i].original.startswith(
                ("图 ", "表 ")
            ):
                continue
            doc_terms = doc_term_sets[i]
            core_hit = any(weights[t] >= CORE_WEIGHT and t in doc_terms for t in unique_terms)
            hit_weight = sum(weights[t] for t in unique_terms if t in doc_terms)
            if not (core_hit or hit_weight / total_weight >= MIN_WEIGHT_RATIO):
                continue
            results.append(Document(page_content=self.rows[i].original, metadata={"index": i}))
            if len(results) >= self.top_k:
                break
        return results
