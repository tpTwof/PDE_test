from pydantic import Field

from backend.common.model import Input


class Login(Input):
    username: str
    password: str


class Register(Input):
    username: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{2,31}$")
    password: str = Field(min_length=8, max_length=128)
    invite_code: str = Field(default="", max_length=256)
