"""Pure private reconciliation. No HTTP, API keys, dispatch, or account mutations."""
from dataclasses import dataclass
from decimal import Decimal, localcontext
import re

from .editorial_routerai_receipts import decode_evidence
from .editorial_zen_cloud import blob_sha
from .editorial_zen_core import CoreBlocked, amount
from .editorial_zen_pair_guard import Observation
from .editorial_zen_parallel import Headroom, plan_hash


def _check(value):
    if not value:
        raise CoreBlocked("batch_headroom_unverified")


def _record(raw):
    _check(type(raw) is bytes and 0 < len(raw) <= 65536)
    try:
        row = decode_evidence(raw, parse_float=Decimal)
    except (ValueError, RecursionError, TypeError):
        raise CoreBlocked("batch_headroom_unverified") from None
    _check(type(row) is dict and "error" not in row and row.get("isError", False) is False)
    return row


def _rub(value):
    # Never derive a receipt from a float that already lost precision.
    _check(type(value) in (Decimal, int) or
           (type(value) is str and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value)))
    result = amount(value)
    _check(len(result.as_tuple().digits) <= 40 and -36 <= result.as_tuple().exponent and result < 10**15)
    return result


@dataclass(frozen=True)
class Exposure:
    settled: Decimal
    held: Decimal
    evidence_sha256: str


def benchmark_exposure(records, expected_pin, external_cap):
    """All financial entries from a complete, pinned 3 x 3 private inventory.

    Read claims and bills only. A missing image does not erase a settlement,
    and a provider balance never reconciles a missing bill. An independently
    authenticated pin is mandatory, not obtained from the candidate records.
    """
    _check(type(records) is dict and 1 <= len(records) <= 18)
    claims, bills, pins = {}, {}, {}
    for name, raw in records.items():
        _check(type(name) is str)
        match = re.fullmatch(r"([a-z][1-3]-[A-Z])-(claim|billing)\.json", name)
        _check(match)
        key, kind = match.groups()
        row = _record(raw)
        pins[name] = blob_sha(raw)
        if kind == "claim":
            claims[key] = _rub(row.get("quoteRub"))
        else:
            bills[key] = _rub(row.get("quotedRub")), _rub(row.get("costRub"))
    _check(plan_hash(pins) == expected_pin and set(bills) <= set(claims))
    with localcontext() as ctx:
        ctx.prec = 64
        spent = held = Decimal(0)
        for key, bound in claims.items():
            _check(bound > 0)
            if key in bills:
                quote, cost = bills[key]
                _check(0 < cost <= quote == bound)
                spent += cost
            else:
                held += bound
        _check(spent + held <= _rub(external_cap))
        return Exposure(spent, held, expected_pin)


def _fields(data):
    _check(type(data) is dict and type(data.get("key_limit_rub")) is dict
           and "error" not in data and data.get("isError", False) is False)
    mirror = data["key_limit_rub"]
    return tuple(_rub(x) for x in (data.get("balance_rub"), mirror.get("limit_rub"),
                                    mirror.get("limit_remaining_rub"), mirror.get("usage_rub"),
                                    mirror.get("usage_monthly_rub")))


def _balance(result):
    data = result.get("structuredContent")
    if "content" in result:
        text = result["content"]
        _check(type(text) is list and len(text) == 1 and type(text[0]) is dict
               and text[0].get("type") == "text" and type(text[0].get("text")) is str)
        other = _record(text[0]["text"].encode("utf-8"))
        _check(data is None or (_fields(data) == _fields(other) and data == other))
        data = other
    return _fields(data)


def verified_observation(key_raw, credits_raw, mcp_raw, *, day, observed_ms, daily_limit,
                         prior_room, known_other_today, exposure):
    """Authenticated same-key response bodies; mcp_raw is the get_balance result.

    The caller checks the key identity, tool schema, period, and completeness
    of today's settled costs not already included in this same-day benchmark.
    No costs or key limits are inferred from an account's lifetime usage.
    """
    _check(type(exposure) is Exposure and type(observed_ms) is int and observed_ms > 0
           and type(day) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
           and type(exposure.evidence_sha256) is str and re.fullmatch("[0-9a-f]{64}", exposure.evidence_sha256)
           and all(type(v) is Decimal and _rub(v) >= 0 for v in (exposure.settled, exposure.held)))
    raw_key = _record(key_raw).get("data")
    credits = _record(credits_raw).get("data")
    _check(type(raw_key) is dict and type(credits) is dict and raw_key.get("disabled") is False
           and raw_key.get("limit_reset") == "daily")
    mirrored = _balance(_record(mcp_raw))
    _check(type(credits.get("credits")) in (int, Decimal) and all(
        type(raw_key.get(k)) in (int, Decimal) for k in ("limit", "limit_remaining", "usage", "usage_monthly")))
    money = _rub(credits.get("credits"))
    limit, left, total, month = [_rub(raw_key.get(k)) for k in ("limit", "limit_remaining", "usage", "usage_monthly")]
    _check(mirrored == (money, limit, left, total, month) and left <= limit and month <= total)
    with localcontext() as ctx:
        ctx.prec = 64
        spent = limit - left
        if "usage_daily" in raw_key:
            _check(type(raw_key["usage_daily"]) in (int, Decimal) and _rub(raw_key["usage_daily"]) == spent)
        confirmed = _rub(known_other_today) + exposure.settled
        _check(month >= spent and confirmed <= spent <= confirmed + exposure.held)
        wallet = Headroom(day, observed_ms, _rub(daily_limit), money, left)
        return Observation(wallet, mirrored[0], mirrored[2], _rub(prior_room),
                           exposure.held, exposure.evidence_sha256)
