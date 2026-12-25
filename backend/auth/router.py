from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Header, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from backend.core.config import settings
from backend.core.exceptions import Failure

from . import service
from .mock_idp import render_mock_idp_page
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
from .sso import SsoIdentity, create_mock_code

router = APIRouter()


def current(request: Request) -> RequestContext:
    sid = request.cookies.get("sid", "")
    return RequestContext(
        request_id=request.state.request_id,
        user=service.authenticate_session(sid),
        sid=sid,
        can_send_query_externally=settings.allow_external_query,
    )


def require_ask(context: Annotated[RequestContext, Depends(current)]) -> RequestContext:
    if "ask" not in context.user.permissions:
        raise Failure(403)
    return context


def require_manage_users(context: Annotated[RequestContext, Depends(current)]) -> RequestContext:
    if "manage_users" not in context.user.permissions:
        raise Failure(403)
    return context


def require_trace(context: Annotated[RequestContext, Depends(current)]) -> RequestContext:
    if "trace" not in context.user.permissions:
        raise Failure(403)
    return context


def require_maintain(context: Annotated[RequestContext, Depends(current)]) -> RequestContext:
    if "maintain" not in context.user.permissions:
        raise Failure(403)
    return context


def _set_sid_cookie(response: Response, sid: str) -> None:
    response.set_cookie(
        "sid", sid, httponly=True, secure=settings.cookie_secure, samesite="lax", max_age=43200
    )


def _sso_error_code(exc: Failure) -> str:
    msg = exc.message or ""
    if exc.status == 403:
        if "停用" in msg:
            return "disabled"
        if "未启用" in msg:
            return "not_enabled"
    if exc.status == 401:
        if "状态" in msg:
            return "state_invalid"
        if "授权码" in msg or "PKCE" in msg:
            return "code_invalid"
    if exc.status == 503:
        return "unavailable"
    return "failed"


def _sso_error_redirect(code: str) -> RedirectResponse:
    return RedirectResponse(url=f"/?{urlencode({'sso_error': code})}", status_code=302)


@router.get(
    "/auth/config",
    operation_id="getAuthConfig",
    response_model=AuthConfigResponse,
    response_model_exclude_none=True,
)
def get_auth_config() -> AuthConfigResponse:
    return service.get_auth_config()


@router.get("/auth/sso", status_code=302, operation_id="startSso")
def start_sso() -> RedirectResponse:
    try:
        return RedirectResponse(url=service.start_sso_login(), status_code=302)
    except Failure as exc:
        return _sso_error_redirect(_sso_error_code(exc))


@router.get("/auth/sso/callback", status_code=302, operation_id="ssoCallback")
def sso_callback(
    code: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
    state: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
    error: Annotated[str | None, Query(max_length=128)] = None,
    error_description: Annotated[str | None, Query(max_length=512)] = None,
) -> RedirectResponse:
    del error_description
    if error:
        return _sso_error_redirect("cancelled" if error == "access_denied" else "failed")
    if not code or not state:
        return _sso_error_redirect("code_invalid")
    try:
        sid, _ = service.exchange_sso_code(code, state)
    except Failure as exc:
        return _sso_error_redirect(_sso_error_code(exc))
    response = RedirectResponse(url="/", status_code=302)
    _set_sid_cookie(response, sid)
    return response


@router.get("/auth/sso/mock/authorize", include_in_schema=False)
def mock_idp_authorize_page(
    state: Annotated[str, Query(min_length=1, max_length=1024)],
    response_type: Annotated[str | None, Query(max_length=64)] = None,
    client_id: Annotated[str | None, Query(max_length=128)] = None,
    redirect_uri: Annotated[str | None, Query(max_length=1024)] = None,
    code_challenge: Annotated[str | None, Query(max_length=256)] = None,
    code_challenge_method: Annotated[str | None, Query(max_length=32)] = None,
    scope: Annotated[str | None, Query(max_length=256)] = None,
) -> HTMLResponse:
    del response_type, client_id, redirect_uri, code_challenge, code_challenge_method, scope
    if not (settings.sso_enabled and settings.sso_provider == "mock"):
        raise Failure(404)
    html_body = render_mock_idp_page(
        state=state,
        departments=service.list_all_departments().items,
    )
    return HTMLResponse(content=html_body)


@router.post("/auth/sso/mock/authorize", include_in_schema=False)
def mock_idp_authorize_submit(
    state: Annotated[str, Form(min_length=1, max_length=1024)],
    subject: Annotated[str, Form(min_length=1, max_length=128)] = "",
    username: Annotated[str, Form(min_length=1, max_length=64)] = "",
    display_name: Annotated[str, Form(min_length=1, max_length=128)] = "",
    department_id: Annotated[str, Form(max_length=64)] = "",
    is_active: Annotated[str, Form(max_length=16)] = "true",
    role: Annotated[str, Form(max_length=32)] = "",
    action: Annotated[str, Form(max_length=32)] = "approve",
) -> Response:
    if not (settings.sso_enabled and settings.sso_provider == "mock"):
        raise Failure(404)
    if action == "cancel":
        return RedirectResponse(
            url=f"/api/v1/auth/sso/callback?{urlencode({'error': 'access_denied', 'state': state})}",
            status_code=302,
        )
    sub = subject.strip()
    uname = username.strip()
    dname = display_name.strip()
    if not sub or not uname or not dname:
        html_body = render_mock_idp_page(
            state=state,
            departments=service.list_all_departments().items,
            error_message="请完整填写外部身份标识、企业账号与员工姓名",
        )
        return HTMLResponse(content=html_body, status_code=400)
    cleaned_role = role.strip()
    identity = SsoIdentity(
        issuer=settings.sso_issuer or "mock://local-idp",
        subject=sub,
        username=uname,
        display_name=dname,
        department_id=department_id.strip() or None,
        is_active=is_active.strip().lower() != "false",
        roles=[cleaned_role] if cleaned_role in {"system_admin", "evaluator"} else [],
    )
    code = create_mock_code(identity, state)
    callback_url = f"/api/v1/auth/sso/callback?{urlencode({'code': code, 'state': state})}"
    return RedirectResponse(url=callback_url, status_code=302)


@router.post(
    "/auth/login",
    operation_id="login",
    response_model=UserResponse,
    response_model_exclude_none=True,
)
def login(body: LoginRequest, response: Response) -> UserResponse:
    sid, user = service.login(body)
    _set_sid_cookie(response, sid)
    return user


@router.post(
    "/auth/register",
    status_code=201,
    operation_id="register",
    response_model=RegisterResponse,
    response_model_exclude_none=True,
)
def register(body: RegisterRequest, response: Response) -> RegisterResponse:
    sid, result = service.register(body)
    if sid:
        _set_sid_cookie(response, sid)
    return result


@router.get(
    "/auth/me",
    operation_id="getMe",
    response_model=UserResponse,
    response_model_exclude_none=True,
)
def get_me(context: Annotated[RequestContext, Depends(current)]) -> UserResponse:
    return context.user


@router.post("/auth/logout", status_code=204, operation_id="logout")
def logout(response: Response, context: Annotated[RequestContext, Depends(current)]) -> None:
    service.logout(context)
    response.delete_cookie("sid")


@router.get(
    "/departments",
    operation_id="listDepartments",
    response_model=DepartmentListResponse,
    response_model_exclude_none=True,
)
def list_departments() -> DepartmentListResponse:
    return service.list_open_departments()


@router.post(
    "/admin/invitations",
    status_code=201,
    operation_id="createInvitation",
    response_model=InvitationCreatedResponse,
    response_model_exclude_none=True,
)
def create_invitation(
    body: CreateInvitationRequest,
    context: Annotated[RequestContext, Depends(require_manage_users)],
) -> InvitationCreatedResponse:
    return service.create_invitation(context, body)


@router.get(
    "/admin/registration-requests",
    operation_id="listRegistrationRequests",
    response_model=RegistrationRequestPageResponse,
    response_model_exclude_none=True,
)
def list_registration_requests(
    context: Annotated[RequestContext, Depends(require_manage_users)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
    status: RegistrationStatus | None = None,
) -> RegistrationRequestPageResponse:
    return service.list_registration_requests(context, limit, cursor, status)


@router.patch(
    "/admin/registration-requests/{request_id}",
    operation_id="reviewRegistrationRequest",
    response_model=RegistrationRequestItem,
    response_model_exclude_none=True,
)
def review_registration_request(
    request_id: str,
    body: ReviewRegistrationRequest,
    context: Annotated[RequestContext, Depends(require_manage_users)],
    revision: Annotated[int, Header(alias="X-Revision", ge=1)],
) -> RegistrationRequestItem:
    return service.review_registration_request(context, request_id, revision, body)


@router.get(
    "/admin/users",
    operation_id="listUsers",
    response_model=AdminUserPageResponse,
    response_model_exclude_none=True,
)
def list_users(
    context: Annotated[RequestContext, Depends(require_manage_users)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
) -> AdminUserPageResponse:
    return service.list_users(context, limit, cursor)


@router.patch(
    "/admin/users/{user_id}",
    operation_id="updateUser",
    response_model=AdminUserItem,
    response_model_exclude_none=True,
)
def update_user(
    user_id: str,
    body: UpdateUserRequest,
    context: Annotated[RequestContext, Depends(require_manage_users)],
    revision: Annotated[int, Header(alias="X-Revision", ge=1)],
) -> AdminUserItem:
    return service.update_user(context, user_id, revision, body)
