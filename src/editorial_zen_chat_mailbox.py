"""Owner-approved private GitHub mailbox. Read-only commands, never dispatch or publish."""
import hashlib
import json
import os
import re
from contextlib import closing
from decimal import Decimal
from time import time
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .editorial_zen_transport import bridge_opener
from .editorial_zen_cloud import GitHubStore, STATE
from .editorial_zen_core import Core, CoreBlocked, validate_editorial_settings
from .editorial_routerai import SUNBURST, call as routerai_read

REQUEST = "chat-control/request.json"
RECEIPTS = "chat-control/receipts/"
COMMANDS = frozenset(("get_status", "get_jobs", "get_budget", "get_models"))
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
ENDPOINT = "https://zen-editorial-control.kvasrapr.workers.dev/internal/zen-core/"
BUDGET_FIELDS = ("day", "timezone", "mainDailyRub", "mainRemainingRub",
                 "reserveDailyRub", "reserveRemainingRub", "meteredRub",
                 "rollingStart", "rollingCapRub", "rollingRemainingRub",
                 "rollingMeteredRub", "unsettledRequest", "overrun", "rollingOverrun",
                 "boundedUncertainRub", "rollingBoundedUncertainRub")


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def validate(raw):
    if not isinstance(raw, bytes) or len(raw) > 1024:
        raise CoreBlocked("invalid_chat_request")
    try:
        row = json.loads(raw)
        if (not isinstance(row, dict)
                or set(row) != {"schema", "id", "command", "issuedAt", "expiresAt"}
                or row["schema"] != "zen-core/chat-request-v1"
                or not isinstance(row["id"], str) or not UUID.fullmatch(row["id"])
                or not isinstance(row["command"], str) or row["command"] not in COMMANDS
                or type(row["issuedAt"]) is not int or type(row["expiresAt"]) is not int
                or not 1 <= row["expiresAt"] - row["issuedAt"] <= 3600000):
            raise ValueError
        return row
    except (ValueError, KeyError, TypeError):
        raise CoreBlocked("invalid_chat_request") from None


def bridge_read(secret, route):
    payloads = {"queue": ({}, "queue"), "account": ({"action": "status"}, "account"),
                "executor-settings": ({"action": "budget"}, "executor-settings"),
                "model-settings": ({"action": "read"}, "executor-settings")}
    if route not in payloads or not re.fullmatch(r"[a-fA-F0-9]{64}", secret or ""):
        raise CoreBlocked("chat_bridge_not_available")
    payload, target = payloads[route]
    req = Request(ENDPOINT + target, method="POST", data=encode(payload),
                  headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"})
    try:
        with bridge_opener().open(req, timeout=15) as response:
            raw = response.read(16385)
    except HTTPError as exc:
        # Fixed, non-sensitive diagnostics. Never propagate response bodies or credentials.
        code = exc.code if exc.code in (400, 401, 403, 404, 405, 409, 429, 500, 502, 503, 504) else "other"
        raise CoreBlocked(f"chat_bridge_{route.replace('-', '_')}_http_{code}") from None
    except (URLError, OSError):
        raise CoreBlocked("chat_bridge_network_unavailable") from None
    if len(raw) > 16384:
        raise CoreBlocked("chat_bridge_response_too_large")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise CoreBlocked("chat_bridge_invalid_json") from None
    if not isinstance(data, dict):
        raise CoreBlocked("chat_bridge_contract_invalid")
    return data


def jobs_projection(snap):
    rows = []
    for job in snap["jobs"][-20:]:
        articles = []
        for article in job["articles"]:
            stages = []
            for s in article["stages"]:
                stage = {"id": s["id"], "status": s["status"]}
                reason = s.get("reason")
                if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,120}", reason):
                    stage["reason"] = reason
                stages.append(stage)
            articles.append({"id": article["id"], "stages": stages,
                             "acceptedImageSlots": article["acceptedImageSlots"],
                             "meteredRub": article["meteredRub"]})
        rows.append({"id": job["id"], "day": job["day"], "mode": job["mode"],
                     "items": [{"channel": i["channel"], "count": i["count"]} for i in job["items"]],
                     "articles": articles})
    return {"jobs": rows, "totalJobs": len(snap["jobs"])}


def model_readiness(store, secret, target, *, bridge=bridge_read, provider=routerai_read):
    """Compare requested/effective models and current catalogue; never mutate settings."""
    if not isinstance(target, dict) or set(target) != {"plan", "draft", "edit", "visual_plan", "images"}:
        raise CoreBlocked("chat_model_policy_unavailable")
    envelope = bridge(secret, "model-settings")
    if (envelope.get("schema") != "zen-core/settings-v1" or any(
            envelope.get(k) is not False for k in ("executionEnabled", "publicationAuthorized", "rssEnabled"))):
        raise CoreBlocked("chat_bridge_contract_invalid")
    requested = validate_editorial_settings(envelope.get("settings"))
    raw, revision = store.read("editorial-model-settings.json")
    effective = validate_editorial_settings(json.loads(raw)) if raw is not None else None
    token = os.environ.get("ROUTERAI_API_KEY")
    catalogue = None
    if token:
        try:
            rows = provider("/models", token, limit=8_000_000, exact_numbers=True).get("data")
            if isinstance(rows, list):
                catalogue = {}
                for model in sorted(set(target.values())):
                    matches = [r for r in rows if isinstance(r, dict) and r.get("id") == model]
                    if len(matches) != 1:
                        catalogue[model] = {"available": False, "priceVerified": False}
                        continue
                    row = matches[0]
                    if model == SUNBURST:
                        fields = {"image_output": "token", "prompt": "token"}
                    elif model == target["images"]:
                        fields = {"image_output": "image"}
                    else:
                        fields = {"prompt": "token", "completion": "token"}
                    verified = True
                    for k, unit in fields.items():
                        try:
                            value = Decimal(str(row["pricing"][k]))
                            if not value.is_finite() or value < 0 or (k == "image_output" and value <= 0) or row["pricing_units"][k] != unit:
                                verified = False
                        except (KeyError, TypeError, ArithmeticError, ValueError):
                            verified = False
                    catalogue[model] = {"available": True, "priceVerified": verified}
        except Exception:
            catalogue = None
    return {"source": "live_requested_policy_and_private_executor_snapshot", "target": target,
            "requested": requested, "executorSnapshot": effective, "snapshotRevision": revision,
            "catalogue": catalogue, "catalogueVerified": bool(catalogue) and all(
                m["available"] and m["priceVerified"] for m in catalogue.values()),
            "policyMatches": bool(effective and requested == effective and requested["models"]["revision"] > 0
                                  and requested["models"]["value"] == target and not requested.get("providers")),
            "publicationAuthorized": False, "rssEnabled": False}


def read_data(store, command, secret, *, bridge=bridge_read):
    if command not in COMMANDS:
        raise CoreBlocked("unsupported_chat_command")
    if command == "get_status":
        queue = bridge(secret, "queue")
        account = bridge(secret, "account")
        if (queue.get("schema") != "zen-core/queue-v1"
                or queue.get("publicationAuthorized") is not False or queue.get("rssEnabled") is not False
                or type(queue.get("stopped")) is not bool
                or account.get("schema") != "zen-core/account-status-v1"
                or type(account.get("executionEnabled")) is not bool):
            raise CoreBlocked("chat_bridge_contract_invalid")
        lanes = account.get("productionLanes") or {}
        return {"source": "live_control", "stopped": queue["stopped"],
                "privateExecutionConfigured": account["executionEnabled"],
                "productionHold": bool(account.get("production")),
                "claudyHold": bool(account.get("claudyEditorial")),
                "laneHolds": {k: bool(lanes.get(k)) for k in ("science", "cinema", "legends")},
                "chatHold": bool(account.get("chat")), "publicationAuthorized": False, "rssEnabled": False}
    raw, revision = store.read(STATE)
    if not raw or not revision:
        raise CoreBlocked("chat_ledger_unavailable")
    # Construct the read view from an in-memory copy; never write the ledger.
    core = Core(":memory:", checkpoint=raw)
    with closing(core.db):
        if command == "get_models":
            return model_readiness(store, secret, core.policy.get("future_order_models"), bridge=bridge)
        if command == "get_budget":
            policy = bridge(secret, "executor-settings")
            main = policy.get("mainKop")
            if (policy.get("schema") != "zen-core/budget-policy-v1"
                    or type(main) is not int or not 100 <= main <= 1000000
                    or policy.get("reserveKop") != 5000):
                raise CoreBlocked("chat_owner_budget_unavailable")
            core.main = Decimal(main) / 100
            core.rolling_cap = core.main * 30
            budget = core.budget(core.day())
            data = {k: budget[k] for k in BUDGET_FIELDS if k in budget}
            return {"source": "private_ledger_and_live_owner_policy", "ledgerRevision": revision,
                    "budget": data, "providerBalance": None}
        return {"source": "private_ledger", "ledgerRevision": revision,
                **jobs_projection(core.snapshot())}


def process(store, secret, *, clock=lambda: int(time() * 1000), reader=read_data):
    raw, _ = store.read(REQUEST)
    if raw is None:
        return "idle"
    req = validate(raw)
    digest = hashlib.sha256(raw).hexdigest()
    path = RECEIPTS + req["id"] + ".json"
    previous, _ = store.read(path)
    if previous is not None:
        if json.loads(previous).get("requestSha256") != digest:
            raise CoreBlocked("chat_request_id_conflict")
        return "already_recorded"
    now = clock()
    if not req["issuedAt"] - 30000 <= now <= req["expiresAt"]:
        outcome = {"status": "expired"}
    else:
        try:
            data = reader(store, req["command"], secret)
            outcome = {"status": "ok", "data": data}
        except CoreBlocked as exc:
            reason = str(exc)
            allowed = {"chat_bridge_not_available", "chat_bridge_network_unavailable",
                       "chat_bridge_response_too_large", "chat_bridge_invalid_json",
                       "chat_bridge_contract_invalid", "chat_ledger_unavailable",
                       "chat_owner_budget_unavailable", "chat_model_policy_unavailable",
                       "invalid_editorial_settings", "editorial_settings_hash_mismatch"}
            if reason not in allowed and not re.fullmatch(
                    r"chat_bridge_(queue|account|executor_settings|model_settings)_http_(400|401|403|404|405|409|429|500|502|503|504|other)",
                    reason):
                reason = "chat_read_unavailable"
            outcome = {"status": "unavailable", "reason": reason}
        except Exception:
            # Never include exceptions, provider responses, tokens or instructions.
            outcome = {"status": "unavailable", "reason": "chat_read_unavailable"}
    receipt = {"schema": "zen-core/chat-receipt-v1", "id": req["id"],
               "command": req["command"], "requestSha256": digest,
               "observedAt": clock(), "scope": "read_only", **outcome}
    store.immutable(path, encode(receipt))
    return outcome["status"]


def main():
    try:
        status = process(GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN")),
                         os.environ.get("ZEN_CORE_INTAKE_SECRET"))
    except Exception:
        print("ZEN chat mailbox: unavailable")
        return 1
    print("ZEN chat mailbox: " + status)
    return 0 if status not in ("unavailable",) else 1


if __name__ == "__main__":
    raise SystemExit(main())
