import re
from typing import Annotated, Literal

from pydantic import Field, SecretStr, StringConstraints, model_validator

from backend.core.schema import ID, Schema

RoleName = Literal[
    "employee", "department_specialist", "knowledge_admin", "system_admin", "evaluator"
]
PermissionName = Literal["ask", "trace", "maintain", "operate", "manage_users"]
AccountStatus = Literal["active", "disabled"]
RegistrationStatus = Literal["pending", "approved", "rejected"]

UsernameStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
RegisterUsernameStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=2, max_length=64)
]
NoteStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")


class RoleAssignment(Schema):
    role: RoleName
    scope_id: ID | None = None


class LoginRequest(Schema):
    username: UsernameStr
    password: SecretStr = Field(min_length=1, max_length=256)


class AuthConfigResponse(Schema):
    sso_enabled: bool
    allow_password_login: bool


class UserResponse(Schema):
    user_id: ID
    username: UsernameStr
    display_name: ID
    department_id: ID | None = None
    department_name: ID | None = None
    group_ids: list[ID]
    permissions: list[PermissionName]
    roles: list[RoleAssignment]
    status: AccountStatus


class RequestContext(Schema):
    request_id: ID
    user: UserResponse
    can_send_query_externally: bool
    sid: SecretStr = Field(exclude=True)


class DepartmentItem(Schema):
    department_id: ID
    name: ID


class DepartmentListResponse(Schema):
    items: list[DepartmentItem]


class RegisterRequest(Schema):
    username: RegisterUsernameStr
    display_name: ID
    password: SecretStr = Field(min_length=8, max_length=256)
    invitation_code: ID | None = None
    department_id: ID | None = None

    @model_validator(mode="after")
    def validate_registration(self) -> "RegisterRequest":
        if not USERNAME_PATTERN.match(self.username):
            raise ValueError("用户名仅支持字母、数字、点、下划线和连字符")
        if bool(self.invitation_code) == bool(self.department_id):
            raise ValueError("请提供邀请码或选择申请部门（二选一）")
        return self


class RegisterResponse(Schema):
    status: Literal["active", "pending"]
    user: UserResponse | None = None
    registration_request_id: ID | None = None
    requested_department_id: ID | None = None
    message: NoteStr


class CreateInvitationRequest(Schema):
    department_id: ID
    expires_in_hours: int = Field(default=72, ge=1, le=720)


class InvitationCreatedResponse(Schema):
    invitation_id: ID
    code: ID
    department_id: ID
    department_name: ID
    expires_at: str
    created_at: str


class RegistrationRequestItem(Schema):
    request_id: ID
    username: UsernameStr
    display_name: ID
    requested_department_id: ID
    requested_department_name: ID
    approved_department_id: ID | None = None
    status: RegistrationStatus
    revision: int = Field(ge=1)
    review_note: NoteStr | None = None
    created_at: str
    reviewed_at: str | None = None


class RegistrationRequestPageResponse(Schema):
    items: list[RegistrationRequestItem]
    next_cursor: str | None = None


class ReviewRegistrationRequest(Schema):
    decision: Literal["approved", "rejected"]
    department_id: ID | None = None
    note: NoteStr | None = None


class AdminUserItem(Schema):
    user_id: ID
    username: UsernameStr
    display_name: ID
    department_id: ID | None = None
    department_name: ID | None = None
    roles: list[RoleAssignment]
    status: AccountStatus
    is_demo: bool
    revision: int = Field(ge=1)
    created_at: str
    updated_at: str


class AdminUserPageResponse(Schema):
    items: list[AdminUserItem]
    next_cursor: str | None = None


class UpdateUserRequest(Schema):
    department_id: ID | None = None
    clear_department: bool | None = None
    roles: list[RoleAssignment] | None = None
    status: AccountStatus | None = None

    @model_validator(mode="after")
    def validate_fields(self) -> "UpdateUserRequest":
        if self.department_id is not None and self.clear_department:
            raise ValueError("不能同时指定部门和清空部门")
        if (
            self.department_id is None
            and not self.clear_department
            and self.roles is None
            and self.status is None
        ):
            raise ValueError("至少提供一项修改")
        return self
