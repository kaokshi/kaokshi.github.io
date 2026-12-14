"""Read-only pricing evidence for the two default-tier text proposals.

No transport or owner consent. The caller must independently verify a GET to
the exact model's endpoints and bind the archived proposal and response pins.
A positive comparison is never admission to an executor.
"""
from dataclasses import dataclass
from decimal import Decimal

from . import editorial_zen_pair_next_review as preview
from .editorial_memory import digest
from .editorial_routerai_receipts import decode_evidence
from .editorial_routerai_two_articles import SYSTEM, json_bytes
from .editorial_zen_core import CoreBlocked
from .editorial_zen_parallel import require


_DEFAULT = frozenset(("google-vertex", "google-ai-studio"))
_TAGS = frozenset(provider + tier for provider in _DEFAULT for tier in ("", "/flex", "/priority"))
_TOKEN = frozenset(("prompt", "completion", "internal_reasoning", "input_cache_read",
                    "input_cache_write", "audio", "image", "input_audio_cache"))
_INVALID = "next_route_unverified"


@dataclass(frozen=True, repr=False)
class RouteReview:
    """Normalized prices alone are not verified funds or a grant."""
    prices: bytes
    estimates: tuple
    executable = False


def _check(ok):
    require(ok, _INVALID)


def _default_bodies(pair, bodies):
    _check(type(bodies) is tuple and len(bodies) == 2)
    for proposal, body in zip(pair, bodies):
        _check(type(body) is bytes and 0 < len(body) <= 2_000_000 and digest(body) == proposal.request_sha)
        request = decode_evidence(body)
        prompt = request["body"]["messages"][1]["content"]
        # Exact byte equality excludes service_tier, model suffixes, provider
        # overrides, search/tools and multimodal or unpriced extra inputs.
        _check(type(prompt) is str and prompt.strip() and body == preview._body(prompt, proposal.max_tokens, "low")
               and len((SYSTEM + prompt).encode()) + 256 == proposal.units)


def _price(value):
    _check(type(value) in (int, Decimal) and Decimal(value).is_finite())
    _check(0 <= value < 1 and -36 <= Decimal(value).as_tuple().exponent <= 0)
    return Decimal(value)


def _normalise(payload, pair):
    record = decode_evidence(payload, parse_float=Decimal)
    data = record["data"]
    _check("error" not in record and "error" not in data and data["id"] == preview.MODEL)
    entries = data["endpoints"]
    _check(type(entries) is list and len(entries) == len(_TAGS))
    rows = {r["tag"]: r for r in entries}
    _check(rows.keys() == _TAGS)
    inputs, outputs = [], []
    # RouterAI uses default when service_tier and provider are both absent.
    # An alternative default route can be used after a provider failure, so
    # quoting only the first provider is insufficient. Neither /flex nor
    # /priority is permitted to substitute for a missing standard route.
    for tag in sorted(_DEFAULT):
        row = rows[tag]
        _check(type(row["status"]) is int and row["status"] == 0 and row["variable_pricings"] == [])
        supported = row["supported_parameters"]
        _check(type(supported) is list and {"reasoning", "max_tokens"} <= set(supported))
        context, output = row["context_length"], row["max_completion_tokens"]
        prompt = row.get("max_prompt_tokens", context)
        _check(all(type(n) is int and n > 0 for n in (context, prompt, output)))
        _check(all(p.units <= prompt and p.max_tokens <= output and p.units + p.max_tokens <= context
                   for p in pair))
        rates, units = row["pricing"], row["pricing_units"]
        _check(type(rates) is type(units) is dict and rates.keys() == units.keys()
               and _TOKEN | {"web_search"} <= rates.keys() <= _TOKEN | {"web_search", "input_cache_write_1h"})
        _check(all(units[k] == ("request" if k == "web_search" else "token") for k in rates))
        base = _price(rates["prompt"])
        out = _price(rates["completion"])
        _check(base > 0 and out > 0 and _price(rates["internal_reasoning"]) == out)
        inputs.append(max(base, *(_price(rates[k]) for k in rates if k.startswith("input_cache_"))))
        outputs.append(out)
    # Componentwise maxima are conservative even if they come from different
    # providers. No rounding and no silent discount from a cache hit.
    return json_bytes({"id": preview.MODEL,
                       "pricing": {"prompt": format(max(inputs), "f"), "completion": format(max(outputs), "f")},
                       "pricing_units": {"prompt": "token", "completion": "token"}})


def compare_routes(pair, bodies, *, ledger, source_revision, expected_scenario, raw_endpoints,
                   expected_response_sha, expected_price_sha, observed_ms, now_ms):
    """Derive a non-executable pair quote or stop. No private state is read."""
    try:
        _check(type(observed_ms) is type(now_ms) is int and 0 < observed_ms <= now_ms <= observed_ms + 30_000)
        _check(type(raw_endpoints) is bytes and 0 < len(raw_endpoints) <= 1_048_576
               and digest(raw_endpoints) == expected_response_sha)
        _check(preview.scenario_pin(pair, ledger, source_revision) == expected_scenario)
        _default_bodies(pair, bodies)
        prices = _normalise(raw_endpoints, pair)
        estimates = preview.estimate(pair, prices, expected_price_sha)
        return RouteReview(prices, estimates)
    except CoreBlocked:
        raise
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise CoreBlocked(_INVALID) from None
