from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Input):
    username: str
    password: str


class Register(Input):
    username: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{2,31}$")
    password: str = Field(min_length=8, max_length=128)
    invite_code: str = Field(default="", max_length=256)


class Question(Input):
    question: str = Field(max_length=2000, min_length=1)
    conversation_id: str | None = None


class Rename(Input):
    title: str = Field(min_length=1, max_length=80)


class Policy(Input):
    roles: list[Literal["employee", "finance", "hr"]]
    allow_embedding: StrictBool
    allow_generation: StrictBool


class Rebuild(Input):
    department: Literal["hr", "finance"]
