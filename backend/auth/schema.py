from typing import Annotated, Literal

from pydantic import Field, SecretStr, StringConstraints

from backend.core.schema import ID, Schema


class LoginRequest(Schema):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: SecretStr = Field(min_length=1, max_length=256)


class UserResponse(Schema):
    user_id: ID
    display_name: ID
    group_ids: list[ID]
    permissions: list[Literal["ask", "maintain", "trace", "operate"]]


class RequestContext(Schema):
    request_id: ID
    user: UserResponse
    can_send_query_externally: bool
    sid: SecretStr = Field(exclude=True)
