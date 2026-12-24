from typing import Annotated
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, StringConstraints

ID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


def new_id() -> str:
    return uuid4().hex


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class ErrorResponse(Schema):
    request_id: ID
    code: str
    message: str
    is_retryable: bool
