"""Determine the evidence scope before constructing any model input."""

import re
from dataclasses import dataclass

from backend.auth.schema import RequestContext
from backend.conversation.schema import DraftAnswerPart
from backend.core.config import model_role
from backend.core.exceptions import Failure
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.retrieval.search import QUESTION_PARTICLES, tokens
from backend.knowledge_base.schema import (
    DocumentVersion,
    Evidence,
    EvidenceRef,
    Mode,
    RetrievalResult,
)

from .access import recheck_turn
from .schema import EvidenceDecision, Subquery

type EvidenceItem = tuple[EvidenceRef, DocumentVersion, Evidence]


def may_export(ctx: RequestContext, refs: list[EvidenceRef]) -> bool:
    if not ctx.can_send_query_externally:
        return False
    if not refs:
        return True
    try:
        knowledge.verify_access(ctx, refs, "generate")
    except Failure as exc:
        if exc.status != 404:
            raise
        knowledge.verify_access(ctx, refs, "read")
        return False
    return True


def terms(text: str) -> set[str]:
    return set(tokens(text)).difference(QUESTION_PARTICLES)


def independent_lookup(
    q: Subquery, eligible: list[EvidenceItem], denied: list[EvidenceItem], mode: Mode
) -> bool:
    # A comparison, semantically matched passage, or possible exception cannot
    # safely be separated by lexical overlap. Require positive coverage too.
    if q.intent != "lookup" or mode != "keyword" or not eligible:
        return False
    required = terms(q.text)
    if not required:
        return False
    supported = [doc for _, doc, ev in eligible if required <= terms(ev.original)]
    if not supported:
        return False
    # Distinguish an explicit document subject from shared attributes. A
    # passage about a different subject may mention the same measure.
    subjects = required.intersection(*(terms(f"{doc.title} {doc.topic}") for doc in supported))
    topics = {doc.topic for _, doc, _ in eligible}
    for ref, doc, ev in denied:
        if not doc.topic or doc.topic in topics or ref.version_id in q.pinned_versions:
            return False
        title = terms(f"{doc.title} {doc.topic}")
        body = terms(ev.original)
        if required.intersection(title | body) and (
            not subjects
            or subjects.intersection(title | body)
            or not (title - required).intersection(body)
        ):
            return False
    return True


@dataclass
class Scope:
    readable: list[EvidenceItem]
    candidates: list[EvidenceItem]
    external: bool
    blocked: str | None = None
    sources: tuple[EvidenceRef, ...] = ()

    @property
    def refs(self) -> list[EvidenceRef]:
        return [r for r, _, _ in self.candidates]


def authorize_scope(
    ctx: RequestContext, q: Subquery, refs: list[EvidenceRef], result: RetrievalResult
) -> Scope:
    recheck_turn(ctx)
    items = [(ref, *knowledge.read_evidence(ctx, ref)) for ref in refs]
    external = model_role("generation").is_external or model_role("verifier").is_external
    if not external:
        return Scope(items, items, False, sources=tuple(q.source_refs))
    if not ctx.can_send_query_externally:
        return Scope(items, [], True, "external_query_disabled")
    restricted = Scope(items, [], True, "document_external_restricted")
    if q.local_only or not may_export(ctx, q.source_refs):
        return restricted
    eligible, denied = [], []
    for item in items:
        (eligible if may_export(ctx, [item[0]]) else denied).append(item)
    # A context budget may have excluded a relevant restricted passage.
    for ref in result.refs:
        if ref not in refs and not may_export(ctx, [ref]):
            denied.append((ref, *knowledge.read_evidence(ctx, ref)))
    if denied and not independent_lookup(q, eligible, denied, result.mode):
        return restricted
    return Scope(items, eligible, True, sources=tuple(q.source_refs))


def recheck_scope(ctx: RequestContext, scope: Scope) -> None:
    recheck_turn(ctx)
    knowledge.verify_access(ctx, [*scope.sources, *(ref for ref, _, _ in scope.readable)], "read")
    if scope.external:
        knowledge.verify_access(ctx, [*scope.sources, *scope.refs], "generate")


def reliable_excerpts(
    ctx: RequestContext,
    q: Subquery,
    scope: Scope,
    result: RetrievalResult,
    cited: list[EvidenceItem],
    *,
    require_row: bool = False,
) -> list[tuple[EvidenceRef, Evidence]]:
    recheck_turn(ctx)
    c = q.constraints
    keywords = terms(q.text)
    hits = {hit.evidence_id: hit for hit in result.hits}
    # A valid citation can prioritize a passage, never establish relevance by itself.
    chosen = {}
    for ref, doc, ev in [*cited, *scope.readable]:
        hit = hits.get(ref.evidence_id)
        if not ev.original.strip() or not ev.location.label.strip():
            continue
        if q.pinned_versions and q.pinned_versions.get(ref.version_id) != ref.revision:
            continue
        if any(
            value
            != getattr(
                doc if field in {"factory", "version", "document_no"} else ev.location, field
            )
            for field, value in c.model_dump(exclude_none=True, exclude={"stage"}).items()
        ):
            continue
        if c.stage and c.stage not in ev.cells.values():
            continue
        # A negative answer needs an independently addressable row. A table
        # number alone, a citation index or a keyword hit cannot identify it.
        located = c.table_no is not None and bool(c.stage or c.row_no)
        if require_row and not located:
            continue
        body = terms(ev.original)
        if (c.table_no or c.row_no) and not located:
            # Exact retrieval assigns ranks to every row when BM25 has no
            # matches. Neither that rank nor a shared table or row number is evidence.
            content = keywords.intersection(body) - terms(f"{doc.title} {doc.topic}")
            # A confirmed version plus a bare table reference requests the
            # table itself. An abbreviated title may omit words in the middle.
            title = iter(doc.title)
            subject = re.sub(r"\s+|表\s*\d+", "", q.text)
            table_only = c.table_no and q.pinned_versions and all(char in title for char in subject)
            if not table_only and not any(not word.isdecimal() for word in content):
                continue
        ranked = hit and hit.keyword_rank and hit.selected_rank
        if (
            located
            or (keywords and keywords <= body)
            or (
                ranked
                and (
                    c.table_no
                    or c.stage
                    or c.row_no
                    or keywords.intersection(terms(f"{doc.title} {doc.topic}"))
                    or len(keywords.intersection(body)) >= 2
                )
            )
        ):
            chosen.setdefault(ref.version_id, (ref, ev))
            if not scope.blocked and q.intent != "compare":
                break
    if chosen:
        knowledge.verify_access(ctx, [ref for ref, _ in chosen.values()], "read")
    return list(chosen.values())


def message_sources(
    ctx: RequestContext,
    queries: list[Subquery],
    decisions: list[EvidenceDecision],
    parts: list[DraftAnswerPart],
) -> list[dict[str, object]]:
    refs_by_number = {d.part_no: d.refs for d in decisions}
    sources = []
    for query, part in zip(queries, parts, strict=True):
        refs = [*query.source_refs, *refs_by_number.get(query.part_no, [])]
        allowed = not query.local_only and bool(refs) and may_export(ctx, refs)
        sources.append(
            {
                "text": part.text,
                "refs": [ref.model_dump() for ref in refs],
                "external_allowed": allowed,
            }
        )
    return sources


def recheck_summary(ctx: RequestContext, refs: list[dict]) -> None:
    if refs:
        knowledge.verify_access(
            ctx,
            [EvidenceRef.model_validate(ref) for ref in refs],
            "generate" if model_role("summary").is_external else "read",
        )
