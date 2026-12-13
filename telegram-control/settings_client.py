"""Authenticated, read-only model policy handshake; no inference or release."""
import json
import re
from decimal import Decimal
from time import time
from urllib.parse import urlsplit
from urllib.request import Request

from src.editorial_zen_core import CoreBlocked, validate_editorial_settings
from src.editorial_zen_transport import bridge_opener
from src.editorial_routerai import MODELS, WRITE_MODELS, call


def exchange(endpoint, secret, payload):
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path != "/internal/zen-core/intake"):
        raise CoreBlocked("invalid_intake_endpoint")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", secret or ""):
        raise CoreBlocked("missing_intake_secret")
    request = Request(endpoint.removesuffix("/intake") + "/executor-settings",
                      data=json.dumps(payload).encode(),
                      headers={"Authorization": "Bearer " + secret,
                               "Content-Type": "application/json"}, method="POST")
    with bridge_opener().open(request, timeout=15) as response:
        raw = response.read(16385)
        if len(raw) > 16384:
            raise CoreBlocked("settings_response_too_large")
        return json.loads(raw)


def owner_budget_policy(endpoint, secret, *, transport=exchange):
    """Read the configured daily limits, not the ledger, available funds or spend."""
    row = transport(endpoint, secret, {"action": "budget"})
    main = row.get("mainKop") if isinstance(row, dict) else None
    if (not isinstance(row, dict) or row.get("schema") != "zen-core/budget-policy-v1"
            or type(main) is not int or not 100 <= main <= 1000000 or row.get("reserveKop") != 5000):
        raise CoreBlocked("owner_budget_unavailable")
    saved = row.get("ownerSaved")
    return {"mainDailyRub": str(Decimal(main) / 100),
            "reserveDailyRub": str(Decimal(int(row["reserveKop"])) / 100),
            "ownerSaved": saved if type(saved) is bool else None}


def owner_budget(endpoint, secret, *, transport=exchange):
    """Preserve the runner's existing validated string contract."""
    return owner_budget_policy(endpoint, secret, transport=transport)["mainDailyRub"]


def synchronize(core, endpoint, secret, *, transport=exchange):
    envelope = transport(endpoint, secret, {"action": "read"})
    if (not isinstance(envelope, dict) or envelope.get("schema") != "zen-core/settings-v1"
            or any(envelope.get(k) is not False for k in
                   ("executionEnabled", "publicationAuthorized", "rssEnabled"))):
        raise CoreBlocked("unsafe_settings_envelope")
    settings = validate_editorial_settings(envelope.get("settings"))
    spec = settings["models"]
    selected = spec["value"]
    if (selected["images"] not in WRITE_MODELS["/images"]
            or any(selected[r] not in WRITE_MODELS["/chat/completions"]
                   for r in ("plan", "draft", "edit", "visual_plan"))):
        raise CoreBlocked("unsupported_pinned_model_route")
    # Persist before acknowledging; compare-and-set prevents concurrent revision loss.
    name = "editorial-model-settings.json"
    raw, version = core.store.read(name)
    if raw is not None:
        old = validate_editorial_settings(json.loads(raw))["models"]
        if old["revision"] > spec["revision"] or (old["revision"] == spec["revision"]
                                                   and old["hash"] != spec["hash"]):
            raise CoreBlocked("stale_settings_revision")
    if raw is None or old["revision"] != spec["revision"]:
        core.store.write(name, json.dumps(settings, sort_keys=True).encode(), version)
    report = {"models": {"revision": spec["revision"], "hash": spec["hash"]}}
    ack = transport(endpoint, secret, {"action": "ack", "report": report})
    received = (ack.get("acks") or {}).get("models", {}) if isinstance(ack, dict) else {}
    if (not isinstance(ack, dict) or ack.get("ok") is not True
            or received.get("revision") != spec["revision"] or received.get("hash") != spec["hash"]):
        raise CoreBlocked("settings_ack_not_confirmed")
    return report

def publish_catalogue(endpoint, secret, token, *, transport=exchange, provider=call):
    """Transfer only allowlisted model pricing fields from the authenticated provider."""
    response = provider("/models", token, limit=8_000_000, exact_numbers=True)
    rows = response.get("data")
    if not isinstance(rows, list):
        raise CoreBlocked("routerai_catalogue_invalid")
    allowed = WRITE_MODELS["/chat/completions"] | WRITE_MODELS["/images"]
    clean = []
    fields = ("prompt", "completion", "image_output", "input_cache_write", "input_cache_write_1h")
    for row in rows:
        if not isinstance(row, dict) or row.get("id") not in allowed:
            continue
        pricing, units = row.get("pricing"), row.get("pricing_units")
        if not isinstance(pricing, dict) or not isinstance(units, dict):
            continue
        values = {}
        for field in fields:
            value = pricing.get(field)
            if isinstance(value, (str, int, Decimal)) and not isinstance(value, bool):
                values[field] = str(value)
        clean.append({"id": row["id"], "pricing": values,
                      "pricing_units": {k: units[k] for k in fields if units.get(k) in ("token", "image")}})
    if not clean or len(clean) > 16:
        raise CoreBlocked("routerai_catalogue_invalid")
    result = transport(endpoint, secret, {"action": "catalogue", "snapshot": {
        "source": "routerai:/models", "observedAt": int(time() * 1000), "data": clean}})
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise CoreBlocked("catalogue_not_confirmed")
    return result
