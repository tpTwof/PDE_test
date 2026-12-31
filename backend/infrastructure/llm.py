import asyncio
import json
import os
import re
import ssl
from dataclasses import dataclass
from threading import Lock

import anyio
import httpx
from langchain_core.utils.function_calling import convert_to_openai_tool
from openai import AsyncOpenAI
from pydantic import BaseModel, SecretStr
from pydantic_core import from_json

from backend.core import timing
from backend.core.config import ModelRole, model_role, settings, valid_destination


@dataclass(frozen=True)
class ModelClient:
    async_client: object


_CLIENT_LOCK = Lock()
_CLIENT_POOL: dict[tuple[str, str, str, float], ModelClient] = {}


def redact(text: str) -> str:
    return re.sub(
        r"[\w.+-]+@[\w.-]+|(?<!\d)\d{7,}[Xx]?|(?:姓名|电话|手机|身份证|工号)[:：][^\n]*",
        "[已隐去]",
        text,
    )


def model_ssl_context(*, external: bool) -> ssl.SSLContext:
    ctx = httpx.create_ssl_context(trust_env=external)
    # An explicit CA bundle or directory defines the operator's entire trust policy.
    if external and not (os.getenv("SSL_CERT_FILE") or os.getenv("SSL_CERT_DIR")):
        ctx.load_default_certs()
    return ctx


def _get_client(*, api_key: SecretStr, model: str, base_url: str, timeout: float) -> ModelClient:
    key_str = api_key.get_secret_value()
    cache_key = (key_str, model, base_url, float(timeout))
    with _CLIENT_LOCK:
        client = _CLIENT_POOL.get(cache_key)
        if client is None:
            external = valid_destination(base_url, True)
            api = AsyncOpenAI(
                api_key=key_str,
                base_url=base_url,
                timeout=timeout,
                max_retries=0,
                http_client=httpx.AsyncClient(
                    # External providers may require the deployment's HTTPS proxy.
                    # Never route private model traffic through that proxy.
                    trust_env=external,
                    verify=model_ssl_context(external=external),
                    follow_redirects=False,
                    timeout=timeout,
                ),
            )
            client = ModelClient(api.chat.completions)
            _CLIENT_POOL[cache_key] = client
        return client


def reset_client_pool() -> None:
    with _CLIENT_LOCK:
        _CLIENT_POOL.clear()


def _redact_plan_data(value):
    # Redact each string independently. A phone field must not swallow later JSON keys.
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: _redact_plan_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_plan_data(item) for item in value]
    return value


def _request(role: ModelRole, schema, instruction, payload):
    if not role.enabled or (
        role.is_external
        and (not settings.allow_external_query or not role.api_key.get_secret_value())
    ):
        raise RuntimeError("Model destination unavailable")
    model = _get_client(
        api_key=role.api_key, model=role.model, base_url=role.base_url, timeout=role.timeout
    )
    tool = convert_to_openai_tool(schema)
    if role.is_external:
        from backend.chat.schema import QueryPlanResult

        if schema is QueryPlanResult:
            payload = json.dumps(_redact_plan_data(json.loads(payload)), ensure_ascii=False)
        else:
            payload = redact(payload)
    return model.async_client, {
        "model": role.model,
        "messages": [
            {"role": "system", "content": instruction},
            {"role": "user", "content": payload},
        ],
        "tools": [tool],
        "tool_choice": {"type": "function", "function": {"name": tool["function"]["name"]}},
    }


async def _call[T: BaseModel](role, schema: type[T], instruction: str, payload: str) -> T:
    client, body = await asyncio.to_thread(_request, role, schema, instruction, payload)
    async with asyncio.timeout(role.timeout):
        result = await client.create(**body, stream=False)
    if (
        not result.choices
        or len(result.choices) != 1
        or result.choices[0].finish_reason != "tool_calls"
    ):
        raise ValueError("Incomplete tool call")
    calls = getattr(result.choices[0].message, "tool_calls", None) or []
    if (
        len(calls) != 1
        or getattr(calls[0], "type", None) != "function"
        or getattr(getattr(calls[0], "function", None), "name", None) != schema.__name__
    ):
        raise ValueError("Unexpected tool")
    return parse_model_json(schema, getattr(calls[0].function, "arguments", None))


async def structured[T: BaseModel](schema: type[T], instruction: str, payload: str) -> T:
    from backend.chat.schema import MemorySummaryResult, QueryPlanResult, RagAnswerResult

    name = {
        QueryPlanResult: "planner",
        MemorySummaryResult: "summary",
        RagAnswerResult: "generation",
    }[schema]
    return await _call(model_role(name), schema, instruction, payload)


async def structured_router[T: BaseModel](schema: type[T], instruction: str, payload: str) -> T:
    return await _call(model_role("router"), schema, instruction, payload)


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON fields")
    return result


def parse_model_json(schema: type[BaseModel], payload: str):
    """Reject duplicate keys, including nested fields, before schema validation."""
    if not isinstance(payload, str) or len(payload) > 32768:
        raise ValueError("Invalid completion size")
    fenced = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", payload, re.DOTALL | re.IGNORECASE)
    if fenced:
        payload = fenced[1]
    try:
        value = schema.model_validate(json.loads(payload, object_pairs_hook=_unique), strict=True)
        timing.mark("structured_validation", schema=schema.__name__, repaired=bool(fenced))
        return value
    except RecursionError as exc:
        raise ValueError("JSON too deeply nested") from exc


async def stream_structured(schema, instruction, payload, on_text):
    """Stream only the answer field of a single, named tool call."""
    role = model_role("generation")
    client, body = await asyncio.to_thread(_request, role, schema, instruction, payload)
    timing.mark("generate_request", model=role.model)
    stream = await client.create(**body, stream=True)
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
                    if name != schema.__name__:
                        raise ValueError("Unexpected tool")
                    arguments += call.function.arguments or ""
                    if len(arguments) > 32768:
                        raise ValueError("Oversized completion")
                    if not arguments.strip() or arguments.lstrip().startswith("`"):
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
    result = parse_model_json(schema, arguments)
    if result.answerable and not sent:
        await on_text(result.answer)
    return result
