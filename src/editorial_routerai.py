"""Bounded RouterAI transport shared by private evaluation and ZEN CORE."""
from decimal import Decimal, InvalidOperation
import json
import re
from http.client import IncompleteRead
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from .editorial_http import NoRedirect

BASE = "https://routerai.ru/api/v1"
SUNBURST = "openai/gpt-image-2.5-sunburst"
MODELS = {
    "brain": "qwen/qwen3.6-plus",
    "draft": "anthropic/claude-sonnet-5.5",
    "edit": "deepseek/deepseek-v4-pro-0813",
    "image": "bytedance-seed/seedream-5-0-flash",
}
# Candidates the owner may choose between. Only a model whose price the live
# /models snapshot verified may be used, and the snapshot itself is the gate.
TEXT_CANDIDATES = {
    "google/gemini-3.5-flash",
    "qwen/qwen3.6-plus",
    "anthropic/claude-haiku-5.5",
    "anthropic/claude-sonnet-5.5",
    "anthropic/claude-opus-5.5",
    "deepseek/deepseek-v4-pro-0813",
}
READ_PATHS = {"/models", "/credits", "/models/" + MODELS["image"] + "/endpoints", "/models/" + SUNBURST + "/endpoints"}
WRITE_MODELS = {
    "/chat/completions": set(TEXT_CANDIDATES),
    "/images": {MODELS["image"], SUNBURST},
}


class UnsafeToTest(RuntimeError):
    pass


def generation_id(headers):
    """Accept only a bounded provider identifier, never arbitrary header contents."""
    value = headers.get("X-Generation-Id") if headers is not None else None
    return value if isinstance(value, str) and re.fullmatch(r"rai-[A-Za-z0-9_-]{1,180}", value) else None


def call(path, token, payload=None, *, limit=350000, timeout=None, exact_numbers=False,
         on_generation_id=None):
    if payload is None:
        if path not in READ_PATHS:
            raise UnsafeToTest("routerai_request_not_allowlisted")
    elif path not in WRITE_MODELS or not isinstance(payload, dict):
        raise UnsafeToTest("routerai_request_not_allowlisted")
    elif payload.get("model") not in WRITE_MODELS[path]:
        raise UnsafeToTest("routerai_model_not_allowlisted")
    if not token:
        raise UnsafeToTest("routerai_api_key_missing")
    request = Request(BASE + path,
                      data=(json.dumps(payload, ensure_ascii=False).encode("utf-8")
                            if payload is not None else None),
                      method="POST" if payload is not None else "GET",
                      headers={"Authorization": "Bearer " + token,
                               "Accept": "application/json",
                               "Content-Type": "application/json"},
                      )
    # Catalogue and balance reads can be repeated. Any inference request may
    # have been billed before an error, even when the response has no ID.
    opener = build_opener(NoRedirect())
    attempts = 3 if payload is None else 1
    for attempt in range(attempts):
        delay = attempt + 1
        try:
            with opener.open(request, timeout=timeout or (75 if payload else 20)) as response:
                if payload is not None and on_generation_id is not None:
                    identifier = generation_id(getattr(response, "headers", None))
                    if identifier is not None:
                        on_generation_id(identifier)
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise UnsafeToTest("routerai_response_too_large")
            break
        except HTTPError as exc:
            if payload is not None and on_generation_id is not None:
                identifier = generation_id(exc.headers)
                if identifier is not None:
                    on_generation_id(identifier)
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            if retry_after is not None:
                # Date-based or long backoffs should leave the next run to
                # recover instead of occupying the current live worker.
                delay = int(retry_after) if re.fullmatch(r"[0-9]{1,3}", retry_after) else 3
            if attempt + 1 == attempts or exc.code not in {429, 500, 502, 503, 504} or delay > 2:
                raise UnsafeToTest("routerai_http_" + str(exc.code)) from None
        except (URLError, TimeoutError, OSError, IncompleteRead):
            if attempt + 1 == attempts:
                raise UnsafeToTest("routerai_connection_failed") from None
        sleep(delay)
    try:
        answer = json.loads(raw, parse_float=Decimal if exact_numbers else float)
    except (UnicodeError, ValueError):
        raise UnsafeToTest("routerai_non_json_response") from None
    if not isinstance(answer, dict):
        raise UnsafeToTest("routerai_unexpected_schema")
    return answer


def credits(token):
    result = call("/credits", token, exact_numbers=True)
    data = result.get("data") or {}
    if not isinstance(data, dict):
        raise UnsafeToTest("balance_schema_not_recognized")
    # Response variants from RouterAI own examples. Never use missing => zero.
    value = data.get("credits", data.get("total_credits"))
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise UnsafeToTest("balance_unavailable") from None
    if not amount.is_finite() or amount < 0 or amount > Decimal("10000000"):
        raise UnsafeToTest("balance_invalid")
    return amount
