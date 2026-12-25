from secrets import token_urlsafe

from backend.core.config import settings
from backend.core.exceptions import Failure

from . import repository
from .schema import (
    AdminUserItem,
    AdminUserPageResponse,
    AuthConfigResponse,
    CreateInvitationRequest,
    DepartmentListResponse,
    InvitationCreatedResponse,
    LoginRequest,
    RegisterRequest,
    RegisterResponse,
    RegistrationRequestItem,
    RegistrationRequestPageResponse,
    RegistrationStatus,
    RequestContext,
    ReviewRegistrationRequest,
    UpdateUserRequest,
    UserResponse,
)
from .sso import get_sso_provider, pkce_challenge


def initialize_accounts() -> None:
    repository.seed_accounts()


def authenticate_session(sid: str) -> UserResponse:
    if user := repository.find_user(sid):
        return user
    raise Failure(401)


def login(body: LoginRequest) -> tuple[str, UserResponse]:
    if not settings.allow_password_login:
        raise Failure(403, "当前环境已关闭密码登录，请使用企业单点登录")
    user_id = repository.authenticate_credentials(body.username, body.password.get_secret_value())
    sid = token_urlsafe(32)
    repository.store_login(user_id, sid)
    return sid, authenticate_session(sid)


def start_sso_login() -> str:
    if not settings.sso_enabled:
        raise Failure(403, "当前环境未启用企业单点登录")
    state = token_urlsafe(32)
    verifier = token_urlsafe(48)
    repository.create_sso_state(state, verifier)
    return get_sso_provider().build_authorize_url(state, pkce_challenge(verifier))


def exchange_sso_code(code: str, state: str) -> tuple[str, UserResponse]:
    if not settings.sso_enabled:
        raise Failure(403, "当前环境未启用企业单点登录")
    verifier = repository.consume_sso_state(state)
    identity = get_sso_provider().exchange_code(code, verifier)
    user_id = repository.sync_sso_identity(identity)
    sid = token_urlsafe(32)
    repository.store_login(user_id, sid)
    return sid, authenticate_session(sid)


def load_user(user_id: str) -> UserResponse | None:
    return repository.get_user_by_id(user_id)


def recheck(context: RequestContext) -> None:
    if authenticate_session(context.sid.get_secret_value()) != context.user:
        raise Failure(403)


def logout(context: RequestContext) -> None:
    repository.remove_login(context.sid.get_secret_value())


def get_auth_config() -> AuthConfigResponse:
    return AuthConfigResponse(
        sso_enabled=settings.sso_enabled,
        allow_password_login=settings.allow_password_login,
    )


def list_open_departments() -> DepartmentListResponse:
    return repository.list_open_departments()


def list_all_departments() -> DepartmentListResponse:
    return repository.list_all_departments()


def register(body: RegisterRequest) -> tuple[str | None, RegisterResponse]:
    if not settings.allow_password_login:
        raise Failure(403, "当前环境已关闭独立注册，请使用企业单点登录")
    if body.invitation_code:
        sid, user = repository.register_with_invitation(
            username=body.username,
            display_name=body.display_name,
            password=body.password.get_secret_value(),
            invitation_code=body.invitation_code,
        )
        return sid, RegisterResponse(
            status="active",
            user=user,
            message="注册成功，已自动登录",
        )
    assert body.department_id is not None
    req = repository.create_registration_request(
        username=body.username,
        display_name=body.display_name,
        password=body.password.get_secret_value(),
        department_id=body.department_id,
    )
    return None, RegisterResponse(
        status="pending",
        registration_request_id=req.request_id,
        requested_department_id=req.requested_department_id,
        message="注册申请已提交，请等待系统管理员审核",
    )


def create_invitation(
    context: RequestContext, body: CreateInvitationRequest
) -> InvitationCreatedResponse:
    return repository.create_invitation(context.user.user_id, body)


def list_registration_requests(
    context: RequestContext, limit: int, cursor: str | None, status: RegistrationStatus | None
) -> RegistrationRequestPageResponse:
    return repository.list_registration_requests(limit, cursor, status)


def review_registration_request(
    context: RequestContext, request_id: str, revision: int, body: ReviewRegistrationRequest
) -> RegistrationRequestItem:
    return repository.review_registration_request(context.user.user_id, request_id, revision, body)


def list_users(context: RequestContext, limit: int, cursor: str | None) -> AdminUserPageResponse:
    return repository.list_users(limit, cursor)


def update_user(
    context: RequestContext, user_id: str, revision: int, body: UpdateUserRequest
) -> AdminUserItem:
    return repository.update_user(user_id, revision, body)
