from pydantic import Field

from backend.common.model import Input


class Rename(Input):
    title: str = Field(min_length=1, max_length=80)
