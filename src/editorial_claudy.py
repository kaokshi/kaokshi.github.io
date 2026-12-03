"""Native Claudy contract and transport for the editorial executor.

Native token usage is never a charge. The only settlement source is the owner
rule of 2026-11-28/29: the movement of the dedicated editorial key's monthly
counter (GET /v1/me key.spent_this_month) read immediately before and after
one request under strict single flight (see counter_settlement). Every
ambiguous case stays unsettled for owner reconciliation.
"""
import base64
import binascii
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from http.client import IncompleteRead
import json
import os
import re
import time
from types import MappingProxyType
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from .editorial_http import NoRedirect

RATES = MappingProxyType({
    "anthropic/claude-sonnet-5.5": ("claude-sonnet-5-5", 30, 150),
    "anthropic/claude-opus-5.5": ("claude-opus-5-5", 45, 225),
})
# The RouterAI text models are exactly the catalogue entries the transport
# accepts for /chat/completions. Keeping the two lists apart would let a
# model be pinned in the settings and then fail to route at preview time.
from .editorial_routerai import TEXT_CANDIDATES as ROUTER_TEXT, WRITE_MODELS
ROUTER_IMAGES = WRITE_MODELS["/images"]

def target_provider(model):
    if model in RATES:
        return "claudy"
    if model in ROUTER_TEXT or model in ROUTER_IMAGES:
        return "routerai"
    raise ValueError("provider_route_unconfigured")

def native_request(model, messages, reasoning, max_tokens):
    if model not in RATES or reasoning not in ("off", "low", "medium", "high"):
        raise ValueError("claudy_configuration_invalid")
    if type(max_tokens) is not int or not 1 <= max_tokens <= 32000:
        raise ValueError("claudy_output_cap_invalid")
    if not isinstance(messages, list) or len(messages) != 2:
        raise ValueError("claudy_messages_invalid")
    if (any(not isinstance(m, dict) or m.get("role") != role for m, role in zip(messages, ("system", "user")))
            or not isinstance(messages[0].get("content"), str) or not messages[0]["content"].strip()):
        raise ValueError("claudy_messages_invalid")
    content = messages[1].get("content")
    if not isinstance(content, str) or not content.strip():
        # Only the editorial executor's pinned image checks send pictures,
        # through editorial_request, as validated native image blocks.
        content = native_content(content)
    result = {"model": RATES[model][0], "system": messages[0]["content"],
              "messages": [{"role": "user", "content": content}],
              "max_tokens": max_tokens,
              "thinking": {"type": "disabled" if reasoning == "off" else "adaptive"}}
    if reasoning != "off":
        result["output_config"] = {"effort": reasoning}
    return result

def request_bound(model, payload):
    native, inp, out = RATES[model]
    maximum = payload.get("max_tokens")
    if payload.get("model") != native or type(maximum) is not int or not 1 <= maximum <= 32000:
        raise ValueError("claudy_configuration_invalid")
    count = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) + 1024
    upper = (Decimal(count * inp * 2 + maximum * out) / 1000000).quantize(Decimal(".01"), rounding=ROUND_CEILING)
    return {"input_bound": count, "output_bound": maximum, "estimated_upper_rub": str(upper),
            "estimate_only": True, "dispatch_authorized": False}

def response_evidence(response, request_id=None):
    def identifier(value):
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value) else None
    row = response if isinstance(response, dict) else {}
    u = row.get("usage")
    u = u if isinstance(u, dict) else {}
    fields = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    usage = {k: u.get(k) if type(u.get(k)) is int and u[k] >= 0 else None for k in fields}
    return {"provider": "claudy", "request_id": identifier(request_id), "message_id": identifier(row.get("id")),
            "usage": usage, "cost_verified": False, "settlement_source": None}

def inspect_response(model, payload, response, request_id=None):
    evidence = response_evidence(response, request_id)
    def rejected(reason):
        return {"accepted": False, "reason": reason, "evidence": evidence, "settlement_verified": False}
    bound = request_bound(model, payload)
    if not isinstance(response, dict) or response.get("model") != RATES[model][0]:
        return rejected("claudy_model_mismatch")
    u = evidence["usage"]
    raw = response.get("usage")
    if u["input_tokens"] is None or u["output_tokens"] is None:
        return rejected("claudy_usage_invalid")
    for key in ("cache_read_input_tokens", "cache_creation_input_tokens"):
        if key in raw and u[key] is None:
            return rejected("claudy_usage_invalid")
    read, write = u["cache_read_input_tokens"] or 0, u["cache_creation_input_tokens"] or 0
    if u["input_tokens"] + read + write > bound["input_bound"] or u["output_tokens"] > bound["output_bound"]:
        return rejected("claudy_usage_over_bound")
    content = response.get("content")
    if not isinstance(content, list) or any(not isinstance(x, dict) for x in content):
        return rejected("claudy_content_invalid")
    parts = [x.get("text") for x in content if x.get("type") == "text"]
    if any(not isinstance(p, str) for p in parts):
        return rejected("claudy_content_invalid")
    text = "".join(parts).strip()
    if not text or response.get("stop_reason") != "end_turn":
        return rejected("claudy_incomplete_response")
    _, inp, out = RATES[model]
    estimate = (Decimal(inp) * (u["input_tokens"] + Decimal(".1") * read + 2 * write)
                + out * u["output_tokens"]) / 1000000
    return {"accepted": True, "text": text, "estimated_rub": str(estimate), "evidence": evidence,
            "settlement_verified": False, "dispatch_authorized": False}

def preview_editorial_routes(models):
    roles = ("plan", "draft", "edit", "visual_plan", "images")
    if not isinstance(models, dict) or set(models) != set(roles):
        raise ValueError("invalid_editorial_roles")
    routes = {}
    for role in roles:
        model = models[role]
        provider = target_provider(model)
        if (role == "images") != (model in ROUTER_IMAGES):
            raise ValueError("wrong_model_capability")
        routes[role] = {"model": model, "target_provider": provider,
                        "dispatch_authorized": False,
                        "reason": "provider_settlement_unavailable" if provider == "claudy" else "preview_only"}
    return routes

def preview_pinned_routes(settings):
    """Validate the exact immutable settings envelope used by the existing executor."""
    from .editorial_zen_core import validate_editorial_settings
    checked = validate_editorial_settings(settings)
    return {"schema": "zen-core/provider-preview-v1",
            "revision": checked["models"]["revision"],
            "hash": checked["models"]["hash"],
            "routes": preview_editorial_routes(checked["models"]["value"]),
            "reasoning": checked["reasoning"],
            "execution_enabled": False, "publication_authorized": False,
            "rss_enabled": False}


# --- Executor route (owner decision 2026-11-28/29: "подключи Claudy сразу") ---

CLAUDY_BASE = "https://api.claudy.shop"
# Checkpoint fingerprint namespace. RouterAI checkpoints use their API path
# ("/chat/completions"), so a Claudy fingerprint can never equal a RouterAI one.
CLAUDY_PATH = "claudy:/v1/messages"
EDITORIAL_LANE = "claudy_editorial"
# Same windows as the owner chat (telegram-control/claudy-chat.mjs).
COUNTER_WINDOW_MS = 100000
IN_FLIGHT_MS = 120000
# Native adaptive thinking shares max_tokens with the visible answer. The
# pipeline cap stays the answer budget; the bound is priced on the full total.
THINKING_HEADROOM = MappingProxyType({"off": 0, "low": 2000, "medium": 4000, "high": 8000})
MEDIA_TYPES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})
MAX_IMAGE_BYTES = 5_000_000


class ClaudyUnconfirmed(RuntimeError):
    """No HTTP answer was observed: the provider may still have completed and charged."""


def image_block(url):
    match = re.fullmatch(r"data:(image/[a-z]+);base64,([A-Za-z0-9+/]+={0,2})", url) if isinstance(url, str) else None
    if not match or match[1] not in MEDIA_TYPES:
        raise ValueError("claudy_image_invalid")
    try:
        raw = base64.b64decode(match[2], validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("claudy_image_invalid") from None
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("claudy_image_invalid")
    return {"type": "image", "source": {"type": "base64", "media_type": match[1], "data": match[2]}}


def native_content(blocks):
    """Validate native user content: one leading text block, then image blocks only."""
    if (not isinstance(blocks, list) or len(blocks) < 2 or len(blocks) > 9
            or not isinstance(blocks[0], dict) or blocks[0].get("type") != "text"
            or set(blocks[0]) != {"type", "text"}
            or not isinstance(blocks[0]["text"], str) or not blocks[0]["text"].strip()):
        raise ValueError("claudy_messages_invalid")
    for block in blocks[1:]:
        source = block.get("source") if isinstance(block, dict) else None
        if (not isinstance(source, dict) or set(block) != {"type", "source"} or block["type"] != "image"
                or set(source) != {"type", "media_type", "data"} or source["type"] != "base64"
                or image_block("data:%s;base64,%s" % (source["media_type"], source["data"])) != block):
            raise ValueError("claudy_messages_invalid")
    return [dict(b) for b in blocks]


def editorial_request(model, system, prompt, pictures, reasoning, cap):
    """Native body for one editorial chat call. Pictures are RouterAI data URLs."""
    if reasoning not in THINKING_HEADROOM or type(cap) is not int or cap < 1:
        raise ValueError("claudy_configuration_invalid")
    content = prompt
    if pictures:
        content = [{"type": "text", "text": prompt}] + [image_block(p) for p in pictures]
    return native_request(model, [{"role": "system", "content": system}, {"role": "user", "content": content}],
                          reasoning, min(32000, cap + THINKING_HEADROOM[reasoning]))


def _rub(value):
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


def counter_from_me(body, observed_at):
    """Monthly counter of the key that made the /v1/me request (RUB per support)."""
    key = body.get("key") if isinstance(body, dict) else None
    if not isinstance(key, dict) or type(observed_at) is not int:
        return {"status": "counter_schema_unverified", "observedAt": observed_at}
    limit, spent, left = (_rub(key.get(k)) for k in ("monthly_limit", "spent_this_month", "left"))
    if None in (limit, spent, left):
        return {"status": "counter_schema_unverified", "observedAt": observed_at}
    balance = None
    for name in ("balance_rub", "balanceRub", "credits_rub", "balance_rubles"):
        balance = _rub(body.get(name))
        if balance is not None:
            break
    if balance is None and str(body.get("currency", "")).lower() == "rub":
        balance = _rub(body.get("balance"))
    return {"status": "ok", "observedAt": observed_at,
            "keyLimit": {"limitRub": str(limit), "spentRub": str(spent), "leftRub": str(left),
                         "consistent": abs(max(Decimal(0), limit - spent) - left) <= Decimal("0.02")},
            "balanceRub": None if balance is None else str(balance)}


def read_counter(key, *, opener=None, clock=time.time):
    """GET /v1/me with the editorial key. Never raises: failures are statuses."""
    if not isinstance(key, str) or not key.strip():
        return {"status": "not_configured", "observedAt": int(clock() * 1000)}
    request = Request(CLAUDY_BASE + "/v1/me", method="GET",
                      headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
    try:
        with (opener or build_opener(NoRedirect())).open(request, timeout=12) as response:
            raw = response.read(65537)
        observed = int(clock() * 1000)
        if len(raw) > 65536:
            return {"status": "unavailable", "observedAt": observed}
        return counter_from_me(json.loads(raw, parse_float=Decimal), observed)
    except HTTPError as exc:
        return {"status": "auth_failed" if exc.code in (401, 403) else "rate_limited" if exc.code == 429
                else "unavailable", "observedAt": int(clock() * 1000)}
    except (URLError, TimeoutError, OSError, IncompleteRead, UnicodeError, ValueError):
        return {"status": "unavailable", "observedAt": int(clock() * 1000)}


def _snapshot(status):
    k = status.get("keyLimit") if isinstance(status, dict) else None
    if (not isinstance(status, dict) or status.get("status") != "ok" or type(status.get("observedAt")) is not int
            or not isinstance(k, dict) or k.get("consistent") is not True):
        return None
    values = [_rub(k.get(name)) for name in ("limitRub", "spentRub", "leftRub")]
    return None if None in values else (status["observedAt"], *values)


def counter_eligible(status, needed):
    """Pre-dispatch check: the key's monthly remainder and the account balance cover the bound."""
    snap = _snapshot(status)
    balance = _rub(status.get("balanceRub")) if isinstance(status, dict) else None
    return bool(snap and balance is not None and snap[3] >= needed and balance >= needed)


def counter_settlement(before, after, bound, *, responded, output_tokens=0, overlap=False,
                       max_window_ms=COUNTER_WINDOW_MS):
    """Python twin of claudyCounterSettlement (telegram-control/claudy-chat.mjs).

    settled: both reads ok and internally consistent, same UTC month and limit,
    reads within the window, a terminal HTTP answer, no overlap, 0 <= delta <=
    bound, and not (delta == 0 while the reply reported output tokens).
    overrun: delta > bound. unknown: anything else. Never a guess.
    """
    def unknown(reason):
        return {"outcome": "unknown", "reason": reason, "cost_verified": False}
    if overlap is not False:
        return unknown("overlapping_operation")
    if responded is not True:
        return unknown("transport_unconfirmed")
    bound = _rub(bound)
    if bound is None or bound <= 0:
        return unknown("bound_invalid")
    b, a = _snapshot(before), _snapshot(after)
    if not b or not a or a[0] <= b[0]:
        return unknown("counter_read_failed")
    def month(ms):
        return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m")
    if month(a[0]) != month(b[0]) or a[1] != b[1] or a[2] < b[2]:
        return unknown("counter_reset_or_adjustment")
    if max_window_ms is not None and a[0] - b[0] > max_window_ms:
        return unknown("counter_reads_stale")
    delta = a[2] - b[2]
    if not delta.is_finite() or delta < 0:
        return unknown("counter_delta_invalid")
    if delta > bound:
        return {"outcome": "overrun", "observed_rub": str(delta), "cost_verified": False}
    if delta == 0 and type(output_tokens) is int and output_tokens > 0:
        return unknown("counter_not_updated")
    return {"outcome": "settled", "cost_rub": str(delta), "cost_verified": True,
            "source": "claudy_monthly_counter_delta"}


def request_identifier(headers):
    value = headers.get("X-Request-ID") if headers is not None else None
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value) else None


def send_message(key, body, *, opener=None, timeout=180, limit=350000):
    """One POST /v1/messages, no retry. Returns (http_status, json_or_None, request_id).

    Raises ClaudyUnconfirmed when no HTTP answer was observed.
    """
    if not isinstance(key, str) or not key.strip():
        raise ValueError("claudy_key_missing")
    if not isinstance(body, dict) or body.get("model") not in {row[0] for row in RATES.values()}:
        raise ValueError("claudy_model_not_allowlisted")
    request = Request(CLAUDY_BASE + "/v1/messages", method="POST",
                      data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                               "Content-Type": "application/json", "Accept": "application/json",
                               "X-Claudy-Cache": "off"})
    try:
        with (opener or build_opener(NoRedirect())).open(request, timeout=timeout) as response:
            status, headers = response.status, getattr(response, "headers", None)
            raw = response.read(limit + 1)
    except HTTPError as exc:
        status, headers = exc.code, exc.headers
        try:
            raw = exc.read(limit + 1)
        except (OSError, IncompleteRead):
            raw = b""
    except (URLError, TimeoutError, OSError, IncompleteRead):
        raise ClaudyUnconfirmed("claudy_transport_unconfirmed") from None
    try:
        answer = json.loads(raw) if raw and len(raw) <= limit else None
    except (UnicodeError, ValueError):
        answer = None
    return status, answer if isinstance(answer, dict) else None, request_identifier(headers)


class ClaudyClient:
    """Dedicated editorial key, only ever constructed behind the explicit opt-in."""
    def __init__(self, key, *, send=send_message, counter=read_counter):
        if not isinstance(key, str) or not key.strip() or key.strip() != key:
            raise ValueError("claudy_key_missing")
        self._key, self._send, self._counter = key, send, counter

    def counter(self):
        return self._counter(self._key)

    def send(self, body):
        return self._send(self._key, body)


def configured_claudy(environ=None):
    """None unless the owner set ZEN_CLAUDY_EDITORIAL_ENABLED=true and provided the editorial key."""
    environ = os.environ if environ is None else environ
    if environ.get("ZEN_CLAUDY_EDITORIAL_ENABLED") != "true":
        return None
    key = environ.get("CLAUDY_EDITORIAL_API_KEY", "")
    return ClaudyClient(key) if key and key.strip() == key else None
