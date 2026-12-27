import json
import re
from threading import Lock

import anyio
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_deepseek import ChatDeepSeek
from pydantic import BaseModel, SecretStr
from pydantic_core import from_json

from backend.core import timing
from backend.core.config import settings

_CLIENT_LOCK = Lock()
_CLIENT_POOL: dict[tuple[str, str, str, float], ChatDeepSeek] = {}


def redact(text: str) -> str:
    return re.sub(
        r"[\w.+-]+@[\w.-]+|(?<!\d)\d{7,}[Xx]?|(?:姓名|电话|手机|身份证|工号)[:：][^\n]*",
        "[已隐去]",
        text,
    )


def _get_client(*, api_key: SecretStr, model: str, base_url: str, timeout: float) -> ChatDeepSeek:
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


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON fields")
    return result


def parse_model_json(schema: type[BaseModel], payload: str):
    """Reject duplicate keys, including nested fields, before schema validation."""
    try:
        return schema.model_validate(json.loads(payload, object_pairs_hook=_unique), strict=True)
    except RecursionError as exc:
        raise ValueError("JSON too deeply nested") from exc


async def stream_structured(schema, instruction, payload, on_text):
    """Stream only the answer field of a single, named tool call."""
    model = _get_client(
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        base_url=settings.deepseek_base_url,
        timeout=settings.deepseek_timeout,
    )
    tool = convert_to_openai_tool(schema)
    timing.mark("generate_request", model=settings.deepseek_model)
    stream = await model.async_client.create(
        model=settings.deepseek_model,
        stream=True,
        messages=[
            {"role": "system", "content": instruction},
            {"role": "user", "content": redact(payload)},
        ],
        tools=[tool],
        tool_choice={"type": "function", "function": {"name": tool["function"]["name"]}},
    )
    chunks = 0
    arguments = sent = ""
    finished = False
    name = call_id = None
    try:
        async for chunk in stream:
            chunks += 1
            if chunks == 1:
                timing.mark("first_chunk")
            for choice in chunk.choices:
                if choice.index != 0 or finished:
                    raise ValueError("Unexpected extra completion")
                calls = choice.delta.tool_calls or ()
                if len(calls) > 1:
                    raise ValueError("Multiple calls")
                for call in calls:
                    if call.index != 0 or (call_id and call.id and call_id != call.id):
                        raise ValueError("Multiple calls")
                    call_id = call.id or call_id
                    if not call.function:
                        continue
                    name = call.function.name or name
                    if name != tool["function"]["name"]:
                        raise ValueError("Unexpected tool")
                    arguments += call.function.arguments or ""
                    if len(arguments) > 32768:
                        raise ValueError("Oversized completion")
                    if not arguments.strip():
                        continue
                    partial = from_json(arguments, allow_partial="trailing-strings")
                    if not isinstance(partial, dict):
                        raise ValueError("Expected object")  # noqa: TRY004 - malformed model JSON
                    answer = partial.get("answer", "")
                    if (
                        not isinstance(answer, str)
                        or len(answer) > 4000
                        or not answer.startswith(sent)
                    ):
                        raise ValueError("Invalid answer prefix")
                    if answer != sent and partial.get("answerable") is True:
                        if not sent.strip() and answer.strip():
                            timing.mark("first_answer")
                        await on_text(answer[len(sent) :])
                        sent = answer
                if choice.finish_reason:
                    if choice.finish_reason != "tool_calls":
                        raise ValueError("Incomplete tool call")
                    finished = True
    finally:
        timing.mark("generate_end", chunks=chunks)
        with anyio.CancelScope(shield=True):
            await stream.close()
    if not finished or not name:
        raise ValueError("Missing completion")
    return parse_model_json(schema, arguments)
