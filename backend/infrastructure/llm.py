import re
from threading import Lock

from langchain_deepseek import ChatDeepSeek
from pydantic import BaseModel, SecretStr

from backend.core.config import settings

_CLIENT_LOCK = Lock()
_CLIENT_POOL: dict[tuple[str, str, str, float], ChatDeepSeek] = {}


def redact(text: str) -> str:
    return re.sub(
        r"[\w.+-]+@[\w.-]+|(?<!\d)\d{7,}[Xx]?|(?:姓名|电话|手机|身份证|工号)[:：][^\n]*",
        "[已隐去]",
        text,
    )


def _get_client(
    *, api_key: SecretStr, model: str, base_url: str, timeout: float
) -> ChatDeepSeek:
    key_str = api_key.get_secret_value()
    cache_key = (key_str, model, base_url, float(timeout))
    with _CLIENT_LOCK:
        client = _CLIENT_POOL.get(cache_key)
        if client is None:
            client = ChatDeepSeek(
                api_key=api_key,
                model=model,
                api_base=base_url,
                timeout=timeout,
                max_retries=0,
            )
            _CLIENT_POOL[cache_key] = client
        return client


def reset_client_pool() -> None:
    with _CLIENT_LOCK:
        _CLIENT_POOL.clear()


async def structured[T: BaseModel](schema: type[T], instruction: str, payload: str) -> T:
    model = _get_client(
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        base_url=settings.deepseek_base_url,
        timeout=settings.deepseek_timeout,
    )
    result = await model.with_structured_output(schema, method="function_calling").ainvoke(
        [("system", instruction), ("human", redact(payload))]
    )
    return schema.model_validate(result)


async def structured_router[T: BaseModel](schema: type[T], instruction: str, payload: str) -> T:
    api_key = settings.router_llm_api_key
    if not api_key.get_secret_value():
        api_key = (
            settings.deepseek_api_key
            if settings.router_llm_is_external
            else SecretStr("local-router")
        )
    model = _get_client(
        api_key=api_key,
        model=settings.router_llm_model,
        base_url=settings.router_llm_base_url,
        timeout=settings.router_llm_timeout,
    )
    body = redact(payload) if settings.router_llm_is_external else payload
    result = await model.with_structured_output(schema, method="function_calling").ainvoke(
        [("system", instruction), ("human", body)]
    )
    return schema.model_validate(result)
