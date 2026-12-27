"""Account quotas. Called inside the serialized, non-replay reservation transaction."""

import json
import logging
import math
import time
from collections import deque
from dataclasses import dataclass, field
from threading import Lock
from typing import Literal
from weakref import WeakKeyDictionary

from sqlalchemy import JSON, event, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.core.config import settings
from backend.core.database import Base
from backend.core.exceptions import Failure

logger = logging.getLogger(__name__)


class ChatQuota(Base):
    __tablename__ = "chat_quotas"

    user_id: Mapped[str] = mapped_column(primary_key=True)
    day: Mapped[int]
    used: Mapped[int]
    recent: Mapped[list[float]] = mapped_column(JSON)


@dataclass
class Window:
    day: int
    used: int
    recent: list[float]

    def charge(self, now: float) -> None:
        day = int(now // 86400)
        if self.day != day:
            self.day, self.used = day, 0
        qpm = settings.chat_rate_limit_qpm
        daily = settings.chat_daily_quota
        self.recent = [stamp for stamp in self.recent if stamp > now - 60] if qpm else []
        wait = 0.0
        if qpm and len(self.recent) >= qpm:
            wait = self.recent[-qpm] + 60 - now
        if daily and self.used >= daily:
            wait = max(wait, (day + 1) * 86400 - now)
        if wait > 0:
            raise Failure(429, retry_after=math.ceil(wait))
        self.used += 1
        if qpm:
            self.recent.append(now)


_memory = WeakKeyDictionary()
_lock = Lock()


def admit(db: Session, user_id: str) -> None:
    if not (settings.chat_rate_limit_qpm or settings.chat_daily_quota):
        return
    bind = db.get_bind()
    if bind.dialect.name == "postgresql":
        # lock_user_writes is held through commit. Read the DB clock *after* waiting.
        now = float(db.scalar(select(func.extract("epoch", func.clock_timestamp()))))
        quota = db.get(ChatQuota, user_id)
        if quota is None:
            quota = ChatQuota(user_id=user_id, day=-1, used=0, recent=[])
            db.add(quota)
        window = Window(quota.day, quota.used, quota.recent)
        window.charge(now)
        quota.day, quota.used, quota.recent = window.day, window.used, window.recent
        return

    # SQLite uses BEGIN IMMEDIATE. Publish the replacement before releasing that
    # transaction, restoring the old bucket on rollback. One bucket per account.
    with _lock:
        buckets = _memory.setdefault(bind, {})
        previous = buckets.get(user_id)
        window = (
            Window(previous.day, previous.used, previous.recent) if previous else Window(-1, 0, [])
        )
        window.charge(time.time())
        buckets[user_id] = window

    @event.listens_for(db, "after_rollback", once=True)
    def restore(_session):
        with _lock:
            if buckets.get(user_id) is window:
                if previous is None:
                    buckets.pop(user_id, None)
                else:
                    buckets[user_id] = previous


@dataclass
class AuditWindow:
    # Three timestamps suffice to detect the threshold, including suppressed events.
    recent: deque[float] = field(default_factory=lambda: deque(maxlen=3))
    next_frequent: float = 0.0

    def record(self, now: float) -> int:
        while self.recent and self.recent[0] + 60 <= now:
            self.recent.popleft()
        self.recent.append(now)
        if len(self.recent) == 1:
            return 1
        if len(self.recent) == 3 and now >= self.next_frequent:
            self.next_frequent = now + 60
            return 3
        return 0


_audit: dict[tuple[str, str], AuditWindow] = {}


def audit(user_id: str, request_id: str, kind: Literal["rate_limited", "unsupported"]) -> None:
    # Emit the first event after a quiet minute and at most one threshold alert per minute.
    key = (user_id, kind)
    with _lock:
        if key not in _audit:
            _audit[key] = AuditWindow()
        count = _audit[key].record(time.monotonic())
    if count:
        logger.warning(
            "chat_audit %s",
            json.dumps(
                {
                    "event": kind,
                    "user_id": user_id,
                    "request_id": request_id,
                    "count": count,
                    "window_seconds": 60,
                    "frequent": count == 3,
                },
                separators=(",", ":"),
            ),
        )
