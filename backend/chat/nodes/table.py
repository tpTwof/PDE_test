"""Resolve a column from the current row. A model never supplies the answer value."""

import json
import re

from backend.infrastructure.llm import structured

from ..prompts.templates import SELECT_COLUMN
from ..schema import ColumnResult


def explicit_column(question: str, cells: dict[str, str]) -> str | None:
    matches = [key for key in cells if key in question]
    # Prefer the full header over a shorter header nested inside it.
    longest = [
        key for key in matches if not any(key != other and key in other for other in matches)
    ]
    if len(longest) == 1:
        return longest[0]
    return None


def infer_local_column(question: str, cells: dict[str, str]) -> str | None:
    """Offline fallback: infer only an unambiguous value type or header fragment."""
    if re.search(r"多久|几天|多长时间|多少小时", question):
        candidates = [
            k
            for k, v in cells.items()
            if re.fullmatch(r"\d+(?:\.\d+)?\s*(?:个)?(?:工作日|天|日|周|月|年|小时|分钟|秒)", v)
        ]
    elif re.search("谁|何人|哪位", question):
        candidates = [
            k
            for k, v in cells.items()
            if re.fullmatch(r"[\u4e00-\u9fff]{1,12}(?:员|师|经理|主管|主任|总监|部长|组长)", v)
        ]
    else:
        candidates = [k for k in cells if any(k[i : i + 2] in question for i in range(len(k) - 1))]
    return candidates[0] if len(candidates) == 1 else None


async def select_column(question: str, cells: dict[str, str]) -> str | None:
    payload = json.dumps({"question": question, "headers": list(cells)}, ensure_ascii=False)
    result = await structured(ColumnResult, SELECT_COLUMN, payload)
    return result.column if result.column in cells else None
