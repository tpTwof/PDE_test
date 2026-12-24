import re

from langchain_deepseek import ChatDeepSeek
from pydantic import BaseModel

from backend.core.config import settings


def redact(text: str) -> str:
    return re.sub(
        r"[\w.+-]+@[\w.-]+|(?<!\d)\d{7,}[Xx]?|(?:姓名|经办人|编制人|审批人|电话|身份证|工号)[:：][^\n]*",
        "[已隐去]",
        text,
    )


async def structured[T: BaseModel](schema: type[T], instruction: str, payload: str) -> T:
    model = ChatDeepSeek(
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        api_base=settings.deepseek_base_url,
        timeout=settings.deepseek_timeout,
        max_retries=0,
    )
    result = await model.with_structured_output(schema, method="function_calling").ainvoke(
        [("system", instruction), ("human", redact(payload))]
    )
    return schema.model_validate(result)
