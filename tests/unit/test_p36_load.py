from types import SimpleNamespace
from weakref import WeakKeyDictionary

import pytest

from backend.chat import ratelimit
from backend.core.config import settings
from backend.core.database import database
from backend.core.exceptions import Failure
from tests.evaluation import load


def test_load_quota_stays_exhausted_after_one_minute(monkeypatch):
    monkeypatch.setattr(settings, "chat_rate_limit_qpm", 0)
    monkeypatch.setattr(settings, "chat_daily_quota", 0)
    monkeypatch.setattr(ratelimit, "_memory", WeakKeyDictionary())
    clock = SimpleNamespace(time=lambda: 0)
    monkeypatch.setattr(ratelimit, "time", clock)
    monkeypatch.setattr(load, "time", clock.time)
    assert load.prime_quota(2) == 0
    clock.time = lambda: 61
    with pytest.raises(Failure) as blocked, database(write=True) as db:
        ratelimit.admit(db, "hr")
    assert blocked.value.status == 429
    assert blocked.value.retry_after == 86400 - 61
    with database(write=True) as db:
        for _ in range(8):
            ratelimit.admit(db, "employee")
