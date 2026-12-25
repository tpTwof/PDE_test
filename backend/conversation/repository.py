from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import delete, select, text

from backend.chat.schema import ChatRequest
from backend.core.database import database, lock_for_update
from backend.core.exceptions import Failure
from backend.core.schema import new_id
from backend.knowledge_base.schema import EvidenceRef

from .model import DeletedKey, FeedbackItem, Link, MemorySummary, Record, Thread, TurnFeedback
from .schema import ChatGraphResult, Conversation, TurnReservation


def now() -> str:
    return datetime.now(UTC).isoformat()


def owned(user_id: str, cid: str, *, pending: bool = False, lock: bool = False) -> Thread:
    with database() as db:
        item = (
            db.get(Thread, cid, with_for_update=True, populate_existing=True)
            if lock
            else db.get(Thread, cid)
        )
        if (
            not item
            or item.user_id != user_id
            or item.is_deleted
            or (not pending and not item.checkpoint_id)
        ):
            raise Failure(404)
        return item


def records(cid: str) -> list[Record]:
    with database() as db:
        return list(
            db.scalars(
                select(Record)
                .where(Record.conversation_id == cid)
                .order_by(Record.created_at, Record.turn_id)
            )
        )


def record(user_id: str, turn_id: str) -> Record:
    with database() as db:
        row = db.get(Record, turn_id)
        if not row or row.user_id != user_id:
            raise Failure(404)
        if not row.checkpoint_id:
            raise Failure(409)
        return row


def links(turn_ids: list[str]) -> list[Link]:
    with database() as db:
        return list(db.scalars(select(Link).where(Link.turn_id.in_(turn_ids))))


def link(citation_id: str) -> Link:
    with database() as db:
        item = db.get(Link, citation_id)
        if not item:
            raise Failure(404)
        return item


def lock_user_writes(user_id: str) -> None:
    # First reservation has no key row to lock yet.
    with database(write=True) as db:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(
                text("SELECT pg_advisory_xact_lock(73542, hashtext(:uid))"), {"uid": user_id}
            )


def reserve_turn(
    user_id: str, request: ChatRequest, idempotency_key: str
) -> TurnReservation | Record:
    fingerprint = sha256(request.model_dump_json().encode()).hexdigest()
    with database(write=True) as db:
        lock_user_writes(user_id)
        db.execute(
            delete(DeletedKey).where(DeletedKey.user_id == user_id, DeletedKey.expires <= now())
        )
        if db.get(DeletedKey, (user_id, idempotency_key)):
            raise Failure(404)
        previous = db.scalar(
            select(Record).where(
                Record.user_id == user_id,
                Record.idempotency_key == idempotency_key,
                Record.created_at >= (datetime.now(UTC) - timedelta(days=1)).isoformat(),
            )
        )
        if previous:
            if previous.request_hash != fingerprint or not previous.checkpoint_id:
                raise Failure(409)
            return previous
        if request.conversation_id:
            thread = owned(user_id, request.conversation_id, pending=True, lock=True)
            if any(not r.checkpoint_id for r in records(thread.conversation_id)):
                raise Failure(409)
            if not thread.checkpoint_id:
                raise Failure(404)
        else:
            thread = Thread(
                conversation_id=new_id(),
                thread_id=new_id(),
                title=request.question[:80],
                user_id=user_id,
                updated_at=now(),
            )
            db.add(thread)
        row = Record(
            turn_id=new_id(),
            conversation_id=thread.conversation_id,
            user_id=user_id,
            question=request.question,
            request_hash=fingerprint,
            idempotency_key=idempotency_key,
            created_at=now(),
        )
        db.add(row)
        return TurnReservation(
            user_id=user_id,
            conversation_id=thread.conversation_id,
            thread_id=thread.thread_id,
            turn_id=row.turn_id,
            question=request.question,
            idempotency_key=idempotency_key,
            checkpoint_id=thread.checkpoint_id,
        )


def save_turn(
    reservation: TurnReservation,
    result: ChatGraphResult,
    checkpoint_id: str,
    refs: list[EvidenceRef],
) -> Record:
    with database(write=True) as db:
        thread = owned(reservation.user_id, reservation.conversation_id, pending=True, lock=True)
        row = db.get(Record, reservation.turn_id)
        if (
            not row
            or row.checkpoint_id
            or row.conversation_id != thread.conversation_id
            or thread.checkpoint_id != reservation.checkpoint_id
            or result.turn_id != row.turn_id
        ):
            raise Failure(409)
        for part in result.parts:
            for ref in part.refs:
                db.add(
                    Link(
                        citation_id=new_id(),
                        turn_id=row.turn_id,
                        part_no=part.part_no,
                        ref=ref.model_dump(),
                    )
                )
        row.refs = [r.model_dump() for r in refs]
        thread.checkpoint_id = row.checkpoint_id = checkpoint_id
        thread.updated_at = now()
        return row


def save_memory_if_idle(
    cid: str, expected_checkpoint_id: str, summary: str, summarized_count: int
) -> bool:
    with database(write=True) as db:
        thread = db.scalar(lock_for_update(select(Thread).where(Thread.conversation_id == cid)))
        if not thread or thread.is_deleted or thread.checkpoint_id != expected_checkpoint_id:
            return False
        if db.scalar(
            select(Record.turn_id).where(
                Record.conversation_id == cid, Record.checkpoint_id.is_(None)
            )
        ):
            return False
        db.merge(
            MemorySummary(
                conversation_id=cid,
                checkpoint_id=expected_checkpoint_id,
                summary=summary,
                summarized_count=summarized_count,
            )
        )
        return True


def load_memory(cid: str, checkpoint_id: str | None) -> tuple[str, int] | None:
    with database() as db:
        row = db.get(MemorySummary, cid)
        return (
            (row.summary, row.summarized_count)
            if row and row.checkpoint_id == checkpoint_id
            else None
        )


def cancel_turn(reservation: TurnReservation) -> bool:
    with database(write=True) as db:
        lock_user_writes(reservation.user_id)
        thread = db.scalar(
            lock_for_update(
                select(Thread).where(Thread.conversation_id == reservation.conversation_id)
            )
        )
        if not thread or thread.user_id != reservation.user_id:
            return False
        row = db.get(Record, reservation.turn_id)
        if row and row.conversation_id == thread.conversation_id and not row.checkpoint_id:
            db.delete(row)
            if not thread.checkpoint_id:
                db.delete(thread)
                return True
        return False


def recover() -> list[Thread]:
    with database(write=True) as db:
        db.execute(delete(Record).where(Record.checkpoint_id.is_(None)))
        items = list(
            db.scalars(select(Thread).where((Thread.checkpoint_id.is_(None)) | Thread.is_deleted))
        )
        for item in items:
            item.is_deleted = True
        return items


def threads(user_id: str, offset: int, limit: int) -> list[Thread]:
    with database() as db:
        return list(
            db.scalars(
                select(Thread)
                .where(
                    Thread.user_id == user_id, Thread.checkpoint_id.is_not(None), ~Thread.is_deleted
                )
                .order_by(Thread.updated_at.desc(), Thread.conversation_id.desc())
                .offset(offset)
                .limit(limit)
            )
        )


def history_refs(cids: list[str]) -> dict[str, list[EvidenceRef]]:
    refs: dict[str, list[EvidenceRef]] = {cid: [] for cid in cids}
    with database() as db:
        for cid, values in db.execute(
            select(Record.conversation_id, Record.refs).where(Record.conversation_id.in_(cids))
        ):
            refs[cid].extend(EvidenceRef(**ref) for ref in values)
    return refs


def rename(user_id: str, cid: str, title: str) -> Conversation:
    with database(write=True):
        thread = owned(user_id, cid)
        thread.title = title
        thread.updated_at = now()
        return Conversation.model_validate(thread)


def mark_deleted(user_id: str, cid: str) -> Thread:
    with database(write=True) as db:
        lock_user_writes(user_id)
        thread = owned(user_id, cid, pending=True, lock=True)
        history = records(cid)
        if any(not r.checkpoint_id for r in history):
            raise Failure(409)
        for row in history:
            expires = (datetime.fromisoformat(row.created_at) + timedelta(days=1)).isoformat()
            if expires > now():
                db.add(DeletedKey(user_id=user_id, key=row.idempotency_key, expires=expires))
        thread.is_deleted = True
        return thread


def purge(cid: str) -> None:
    with database(write=True) as db:
        db.execute(
            delete(Link).where(
                Link.turn_id.in_(select(Record.turn_id).where(Record.conversation_id == cid))
            )
        )
        db.execute(delete(MemorySummary).where(MemorySummary.conversation_id == cid))
        db.execute(delete(Record).where(Record.conversation_id == cid))
        db.execute(delete(Thread).where(Thread.conversation_id == cid, Thread.is_deleted))


def upsert_turn_feedback(
    user_id: str,
    turn_id: str,
    rating: str,
    comment: str | None,
    dispatches: list[tuple[str, int, list[str], str | None, str | None]],
) -> None:
    """Persist user rating and upsert per-KB triage items (reopening if previously closed)."""
    ts = now()
    with database(write=True) as db:
        tf = db.get(TurnFeedback, turn_id)
        if tf:
            tf.rating = rating
            tf.comment = comment
            tf.updated_at = ts
        else:
            db.add(
                TurnFeedback(
                    turn_id=turn_id,
                    user_id=user_id,
                    rating=rating,
                    comment=comment,
                    updated_at=ts,
                )
            )
        for kb_id, part_no, version_ids, summary, item_comment in dispatches:
            existing = db.scalar(
                lock_for_update(
                    select(FeedbackItem).where(
                        FeedbackItem.turn_id == turn_id,
                        FeedbackItem.kb_id == kb_id,
                        FeedbackItem.part_no == part_no,
                    )
                )
            )
            if existing:
                existing.version_ids = version_ids
                existing.summary = summary
                existing.rating = rating
                existing.comment = item_comment
                existing.state = "open"
                existing.revision += 1
                existing.updated_at = ts
            else:
                db.add(
                    FeedbackItem(
                        feedback_id=new_id(),
                        turn_id=turn_id,
                        kb_id=kb_id,
                        part_no=part_no,
                        version_ids=version_ids,
                        summary=summary,
                        state="open",
                        note=None,
                        rating=rating,
                        comment=item_comment,
                        revision=1,
                        updated_at=ts,
                    )
                )
        db.flush()


def list_feedback_items(kb_id: str) -> list[FeedbackItem]:
    with database() as db:
        return list(
            db.scalars(
                select(FeedbackItem)
                .where(FeedbackItem.kb_id == kb_id)
                .order_by(FeedbackItem.updated_at.desc(), FeedbackItem.feedback_id.desc())
            )
        )


def get_feedback_item(feedback_id: str) -> FeedbackItem | None:
    with database() as db:
        return db.get(FeedbackItem, feedback_id)


def resolve_feedback_item(feedback_id: str, revision: int, state: str, note: str) -> FeedbackItem:
    ts = now()
    with database(write=True) as db:
        item = db.scalar(
            lock_for_update(select(FeedbackItem).where(FeedbackItem.feedback_id == feedback_id))
        )
        if not item:
            raise Failure(404)
        if item.revision != revision:
            raise Failure(409, "反馈状态已变更，请刷新修订号后重试")
        item.state = state
        item.note = note
        item.revision += 1
        item.updated_at = ts
        db.flush()
        return item
