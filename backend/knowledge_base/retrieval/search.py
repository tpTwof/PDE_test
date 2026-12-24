import re

from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from rank_bm25 import BM25Plus

from ..schema import DocumentVersion, Evidence


def tokens(text: str) -> list[str]:
    text = re.sub(r"[的了呢吗是与及和]", " ", text)
    return re.findall(r"(?=([\u4e00-\u9fff]{2}|[a-zA-Z0-9]+))", text.lower())


def matches_title(text: str, field: str) -> bool:
    return any(
        t in text for t in tokens(field) if t not in ("管理", "工作", "记录", "作业", "操作")
    )


def narrow_documents(docs: list[DocumentVersion], text: str) -> list[DocumentVersion]:
    kind = re.search("手册|指引|台账|实施方案|操作流程", text)
    if kind:
        docs = [doc for doc in docs if kind[0] in doc.kind]
    for field in ("topic", "kind"):
        matches = [d for d in docs if matches_title(text, getattr(d, field))]
        if matches:
            docs = matches
    return docs


class KeywordRetriever(BaseRetriever):
    rows: list[Evidence]
    titles: dict[str, str]

    def _get_relevant_documents(self, query: str) -> list[Document]:
        corpus = [tokens(r.original) for r in self.rows]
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
        ][:10]
