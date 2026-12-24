from pydantic import Field

from backend.common.model import Input


class Question(Input):
    question: str = Field(max_length=2000, min_length=1)
    conversation_id: str | None = None
