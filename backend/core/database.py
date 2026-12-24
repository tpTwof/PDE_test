from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session

from .config import settings


class Base(DeclarativeBase):
    pass


engine = create_engine(
    f"sqlite:///{settings.data_dir / 'business.sqlite'}", connect_args={"check_same_thread": False}
)
_current: ContextVar[Session | None] = ContextVar("transaction", default=None)


@contextmanager
def database(*, write: bool = False) -> Iterator[Session]:
    active = _current.get()
    if active is not None:
        yield active
        return
    with Session(engine, expire_on_commit=False) as session, session.begin():
        token = _current.set(session)
        try:
            session.execute(text("BEGIN IMMEDIATE" if write else "BEGIN"))
            yield session
        finally:
            _current.reset(token)
