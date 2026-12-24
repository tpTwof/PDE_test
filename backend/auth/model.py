from sqlalchemy import JSON
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base


class Account(Base):
    __tablename__ = "accounts"
    user_id: Mapped[str] = mapped_column(primary_key=True)
    display_name: Mapped[str]
    group_ids: Mapped[list[str]] = mapped_column(JSON)
    password_hash: Mapped[str]


class Login(Base):
    __tablename__ = "logins"
    digest: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str]
    expires: Mapped[float]
