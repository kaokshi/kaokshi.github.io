"""Provider-only switch for future orders. No deployment, chat, order or inference."""
import argparse
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sys
from time import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chat_order import ENDPOINT, owner_request
from model_cutover import pinned_target
from settings_client import exchange, owner_budget_policy, synchronize
from src.editorial_memory import digest
from src.editorial_routerai import WRITE_MODELS, credits
from src.editorial_zen_chat_mailbox import model_readiness, read_data
from src.editorial_zen_cloud import CloudCore, GitHubStore
from src.editorial_zen_core import CoreBlocked, MODEL_ROLES, settings_canonical, validate_editorial_settings

REQUEST = "routerai-primary/request.json"
MODELS = "/api/core/models"
READ_ONLY = ("executionEnabled", "publicationAuthorized", "rssEnabled")


def approval(raw, now):
    try:
        if not isinstance(raw, bytes) or len(raw) > 1024:
            raise ValueError
        row = json.loads(raw)
        if (not isinstance(row, dict) or set(row) != {"schema", "confirm", "issuedAt", "expiresAt",
                                                    "expectedRevision", "expectedHash"}
                or row["schema"] != "zen-core/routerai-primary-v1" or row["confirm"] is not True
                or type(row["expectedRevision"]) is not int or not 1 <= row["expectedRevision"] < 2**53 - 1
                or not isinstance(row["expectedHash"], str) or not re.fullmatch(r"[a-f0-9]{64}", row["expectedHash"])
                or type(row["issuedAt"]) is not int or type(row["expiresAt"]) is not int
                or not row["issuedAt"] <= now < row["expiresAt"] <= row["issuedAt"] + 900_000):
            raise ValueError
        return row
    except (TypeError, ValueError):
        raise CoreBlocked("routerai_primary_approval_invalid") from None


def inspect_requested(secret):
    """Bridge-only projection. Never read a ledger, acknowledge settings or infer account readiness."""
    wire = exchange(ENDPOINT, secret, {"action": "read"})
    if (not isinstance(wire, dict) or wire.get("schema") != "zen-core/settings-v1"
            or any(wire.get(key) is not False for key in READ_ONLY)):
        raise CoreBlocked("routerai_primary_policy_unavailable")
    requested = validate_editorial_settings(wire.get("settings"))
    spec = requested["models"]
    # No approval hash: this view cannot confirm the executor, catalogue, balance or chat.
    return {"scope": "requested_policy_only", "requestedRevision": spec["revision"],
            "requestedModels": spec["value"],
            "requestedProviders": requested.get("providers", dict.fromkeys(MODEL_ROLES, "routerai")),
            "dailyPolicy": owner_budget_policy(ENDPOINT, secret, transport=exchange),
            "executorChecked": False, "catalogueChecked": False, "balanceStatus": "not_checked", "chatChecked": False}


def inspect(store, secret, token):
    """Read the bridge and private snapshot, not the owner page that refreshes its price cache."""
    target = pinned_target()
    view = model_readiness(store, secret, target)
    selected = validate_editorial_settings(view["requested"])
    models = selected["models"]
    balance = "unknown"
    try:
        available = credits(token)
        if isinstance(available, Decimal) and available.is_finite() and available >= 0:
            balance = "positive" if available > 0 else "zero"
    except Exception:
        # A refusal (including a 402) is not evidence that the balance is zero.
        pass
    supported = all(target[role] in WRITE_MODELS["/images" if role == "images" else "/chat/completions"]
                    for role in MODEL_ROLES)
    return {"revision": models["revision"], "hash": models["hash"], "models": models["value"],
            "reasoning": selected["reasoning"],
            "providers": selected.get("providers", dict.fromkeys(MODEL_ROLES, "routerai")),
            "approvedModels": supported and models["value"] == target,
            "snapshotMatches": selected == view.get("executorSnapshot"),
            "catalogueVerified": view.get("catalogueVerified") is True,
            "balanceStatus": balance, "chatChanged": False}


def owner_matches(body, expected, *, confirmed):
    if not isinstance(body, dict) or any(body.get(k) is not False for k in READ_ONLY):
        return False
    if confirmed and (body.get("pendingSync") is not False or body.get("executorSync") != "acknowledged"):
        return False
    for key in (("requested", "effective") if confirmed else ("requested",)):
        row = body.get(key)
        if (not isinstance(row, dict) or type(row.get("revision")) is not int
                or any(row.get(k) != expected[k] for k in ("revision", "hash", "models", "reasoning"))
                or row.get("providers", dict.fromkeys(MODEL_ROLES, "routerai")) != expected["providers"]):
            return False
    for model in set(expected["models"].values()):
        matches = [r for r in body.get("catalogue", []) if isinstance(r, dict) and r.get("id") == model]
        if (len(matches) != 1 or matches[0].get("available") is not True
                or matches[0].get("priceVerified") is not True or matches[0].get("priceSource") != "routerai:/models"):
            return False
    return True


def idle(store, secret):
    state = read_data(store, "get_status", secret)
    budget = read_data(store, "get_budget", secret)["budget"]
    lanes = state.get("laneHolds")
    if (state.get("privateExecutionConfigured") is not True
            or any(state.get(k) is not False for k in ("stopped", "productionHold", "claudyHold", "chatHold"))
            or not isinstance(lanes, dict) or not {"science", "cinema", "legends"} <= set(lanes)
            or any(value is not False for value in lanes.values())
            or any(budget.get(k) is not False for k in ("unsettledRequest", "overrun", "rollingOverrun"))):
        raise CoreBlocked("routerai_primary_account_not_idle")


def apply(store, secret, token, owner, *, clock=lambda: int(time() * 1000)):
    """Never infer approval from a default, automatically retry a write, or rewrite an order pin."""
    raw, _ = store.read(REQUEST)
    req = approval(raw, clock())
    current = inspect(store, secret, token)
    if (current["revision"] != req["expectedRevision"] or current["hash"] != req["expectedHash"]
            or not current["approvedModels"] or not current["snapshotMatches"]):
        raise CoreBlocked("routerai_primary_policy_changed")
    if not current["catalogueVerified"] or current["balanceStatus"] != "positive":
        raise CoreBlocked("routerai_primary_provider_unverified")
    idle(store, secret)
    if not owner_matches(owner(MODELS, {}), current, confirmed=True):
        raise CoreBlocked("routerai_primary_owner_policy_changed")
    routes = dict.fromkeys(MODEL_ROLES, "routerai")
    if current["providers"] == routes:
        return {"status": "already_routerai", "revision": current["revision"]}
    models, reasoning = current["models"], current["reasoning"]
    revision = current["revision"] + 1
    sha = digest(settings_canonical(models, reasoning))
    expected = {**current, "revision": revision, "hash": sha, "providers": routes}
    # The canonical all-RouterAI policy omits providers on the wire. The SET
    # instruction, however, must explicitly replace the previous mixed routes.
    wire = {"models": {"revision": revision, "hash": sha, "value": models}, "reasoning": reasoning}

    def checked_exchange(endpoint, credential, payload):
        answer = exchange(endpoint, credential, payload)
        if payload["action"] == "read" and answer.get("settings") != wire:
            raise CoreBlocked("routerai_primary_policy_changed")
        return answer

    if store.read(REQUEST)[0] != raw:
        raise CoreBlocked("routerai_primary_approval_changed")
    approval(raw, clock())
    try:
        answer = owner(MODELS + "/settings", {"action": "set", "confirm": True, "revision": current["revision"],
                                             "models": models, "reasoning": reasoning, "providers": routes})
        if not owner_matches(answer, expected, confirmed=False):
            raise CoreBlocked("routerai_primary_write_unverified")
        report = synchronize(CloudCore(store), ENDPOINT, secret, transport=checked_exchange)
        if (report != {"models": {"revision": revision, "hash": sha}}
                or inspect(store, secret, token) != expected
                or not owner_matches(owner(MODELS, {}), expected, confirmed=True)):
            raise CoreBlocked("routerai_primary_readback_failed")
    except Exception:
        # Even a timeout can follow a committed change. Never fall back to
        # another provider and never issue a second SET on an uncertain reply.
        raise CoreBlocked("routerai_primary_reconciliation_required") from None
    return {"status": "routerai_confirmed", "revision": revision}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Require a fresh, private revision-bound approval")
    mode.add_argument("--policy-only", action="store_true", help="Read requested routes and limits from the bridge only")
    args = parser.parse_args()
    secret = os.environ["ZEN_CORE_INTAKE_SECRET"]
    if args.policy_only:
        return inspect_requested(secret)
    store = GitHubStore(os.environ["EDITORIAL_PRIVATE_TOKEN"])
    token = os.environ["ROUTERAI_API_KEY"]
    if args.apply:
        owner = owner_request(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_OWNER_ID"], model_write=True)
        return apply(store, secret, token, owner)
    return inspect(store, secret, token)


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except CoreBlocked as exc:
        reason = str(exc)
        print(reason if re.fullmatch(r"routerai_primary_[a-z_]+", reason) else "routerai_primary_check_blocked")
        sys.exit(1)
    except Exception:
        print("routerai_primary_check_unavailable")
        sys.exit(1)
