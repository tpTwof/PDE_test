from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base


class Department(Base):
    __tablename__ = "departments"
    department_id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    is_open_for_registration: Mapped[bool] = mapped_column(default=False)
    display_order: Mapped[int] = mapped_column(default=0)


class Account(Base):
    __tablename__ = "accounts"
    user_id: Mapped[str] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(unique=True, index=True)
    display_name: Mapped[str]
    password_hash: Mapped[str]
    department_id: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="active")
    is_demo: Mapped[bool] = mapped_column(default=False)
    revision: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[str]
    updated_at: Mapped[str]


class UserRole(Base):
    __tablename__ = "user_roles"
    role_id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(index=True)
    role: Mapped[str]
    scope_id: Mapped[str | None] = mapped_column(default=None)


class Invitation(Base):
    __tablename__ = "invitations"
    invitation_id: Mapped[str] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(unique=True, index=True)
    department_id: Mapped[str]
    created_by: Mapped[str]
    expires_at: Mapped[str]
    used_at: Mapped[str | None] = mapped_column(default=None)
    used_by_user_id: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[str]


class RegistrationRequest(Base):
    __tablename__ = "registration_requests"
    request_id: Mapped[str] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(index=True)
    display_name: Mapped[str]
    password_hash: Mapped[str]
    requested_department_id: Mapped[str]
    approved_department_id: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="pending")
    revision: Mapped[int] = mapped_column(default=1)
    reviewed_by: Mapped[str | None] = mapped_column(default=None)
    reviewed_at: Mapped[str | None] = mapped_column(default=None)
    review_note: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[str]


class Login(Base):
    __tablename__ = "logins"
    digest: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(index=True)
    expires: Mapped[float]


class ExternalIdentity(Base):
    __tablename__ = "external_identities"
    issuer: Mapped[str] = mapped_column(primary_key=True)
    subject: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(index=True)
    created_at: Mapped[str]
    updated_at: Mapped[str]


class SsoState(Base):
    __tablename__ = "sso_states"
    state_hash: Mapped[str] = mapped_column(primary_key=True)
    code_verifier: Mapped[str]
    expires_at: Mapped[float]
    used_at: Mapped[str | None] = mapped_column(default=None)
