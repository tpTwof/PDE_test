from secrets import token_urlsafe

from backend.core.exceptions import Failure

from . import repository
from .schema import LoginRequest, RequestContext, UserResponse


def initialize_accounts() -> None:
    repository.seed_accounts()


def authenticate_session(sid: str) -> UserResponse:
    if user := repository.find_user(sid):
        return user
    raise Failure(401)


def login(body: LoginRequest) -> tuple[str, UserResponse]:
    password_hash = repository.find_hash(body.username)
    if not password_hash or not repository.passwords.verify(
        body.password.get_secret_value(), password_hash
    ):
        raise Failure(401)
    sid = token_urlsafe(32)
    repository.store_login(body.username, sid)
    return sid, authenticate_session(sid)


def recheck(context: RequestContext) -> None:
    if authenticate_session(context.sid.get_secret_value()) != context.user:
        raise Failure(403)


def logout(context: RequestContext) -> None:
    repository.remove_login(context.sid.get_secret_value())
