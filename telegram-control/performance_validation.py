"""One explicitly confirmed, isolated performance validation; never a model cutover."""
from decimal import Decimal
import json
import os
from time import time

from chat_order import REQUEST, owner_request, process
from src.editorial_memory import digest, json_bytes
from src.editorial_routerai import SUNBURST
from src.editorial_zen_chat_mailbox import read_data
from src.editorial_zen_cloud import GitHubStore
from src.editorial_zen_core import CoreBlocked

# Separate from both the four-article autonomous test and prior image pilots.
# Owner confirmed one new comparison after #263 and #264; never reuse the previous order.
ORDER = "b74de379-5366-4cee-bec4-e1de0edaf291"
PREFIX = "chat-order/" + ORDER + "/"
PROFILE_REQUEST = PREFIX + "performance-request.json"
APPROVAL = PREFIX + "performance-approval.json"
ATTEMPT = PREFIX + "performance-attempt.json"


def prepare(store, secret, *, clock=lambda: int(time() * 1000), reader=read_data):
    for name in (PROFILE_REQUEST, PREFIX + "receipt.json", PREFIX + "dispatch-claim.json"):
        if store.read(name)[0] is not None:
            raise CoreBlocked("profile_order_already_attempted")
    # Do not displace or compete with a pending general mailbox request.
    general, _ = store.read(REQUEST)
    if general is not None:
        row = json.loads(general)
        identifier = row.get("id", "")
        import re
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9-]{36}", identifier):
            raise CoreBlocked("profile_shared_mailbox_unverified")
        receipt, _ = store.read("chat-order/" + identifier + "/receipt.json")
        if receipt is None or json.loads(receipt).get("requestSha256") != digest(general):
            raise CoreBlocked("profile_shared_mailbox_pending")
    state = reader(store, "get_status", secret)
    if (not state["privateExecutionConfigured"] or state["stopped"] or state["productionHold"]
            or state["claudyHold"] or state["chatHold"] or any(state["laneHolds"].values())):
        raise CoreBlocked("profile_account_not_idle")
    budget = reader(store, "get_budget", secret)["budget"]
    if (budget["unsettledRequest"] or budget["overrun"] or budget["rollingOverrun"]
            or not 0 < Decimal(budget["mainDailyRub"]) <= 500
            or Decimal(budget["rollingCapRub"]) > 15000
            or Decimal(budget["mainRemainingRub"]) <= 0):
        raise CoreBlocked("profile_budget_blocked")
    view = reader(store, "get_models", secret)
    if (not view["policyMatches"] or not view["catalogueVerified"]
            or view["target"]["images"] != SUNBURST):
        raise CoreBlocked("profile_models_not_verified")
    # New request is immutable. A lost response is never permission to resend.
    models = view["requested"]["models"]
    now = clock()
    row = {"schema": "zen-core/chat-order-v1", "id": ORDER, "confirm": True,
           "issuedAt": now, "expiresAt": now + 3600000, "channel": "legends", "count": 1,
           "modelRevision": models["revision"], "modelHash": models["hash"]}
    store.write(PROFILE_REQUEST, json_bytes(row), None)


def approval_ready(store, *, clock=lambda: int(time() * 1000)):
    # Only the dedicated private approval can authorize a scheduled run.
    # A previous attempt (even if it failed before dispatch) is never repeated.
    for path in (ATTEMPT, PROFILE_REQUEST, PREFIX + "receipt.json", PREFIX + "dispatch-claim.json"):
        if store.read(path)[0] is not None:
            return False
    raw, _ = store.read(APPROVAL)
    if raw is None:
        return False
    try:
        row = json.loads(raw)
        now = clock()
        return (isinstance(row, dict)
                and set(row) == {"schema", "id", "confirm", "issuedAt", "expiresAt"}
                and row["schema"] == "zen-core/performance-approval-v1"
                and row["id"] == ORDER and row["confirm"] is True
                and type(row["issuedAt"]) is int and type(row["expiresAt"]) is int
                and 0 < row["expiresAt"] - row["issuedAt"] <= 3600000
                and row["issuedAt"] - 30000 <= now <= row["expiresAt"])
    except (ValueError, TypeError, KeyError):
        return False


def claim_attempt(store, *, scheduled, clock=lambda: int(time() * 1000)):
    if scheduled and not approval_ready(store, clock=clock):
        return False
    if any(store.read(path)[0] is not None for path in
           (ATTEMPT, PROFILE_REQUEST, PREFIX + "receipt.json", PREFIX + "dispatch-claim.json")):
        return False
    # CAS creation, before any provider request. No retry on an uncertain write.
    store.write(ATTEMPT, json_bytes({"id": ORDER, "startedAt": clock()}), None)
    return True


def main():
    store = GitHubStore(os.environ["EDITORIAL_PRIVATE_TOKEN"])
    secret = os.environ["ZEN_CORE_INTAKE_SECRET"]
    if not claim_attempt(store, scheduled=os.environ.get("ZEN_PROFILE_SCHEDULED") == "true"):
        print("profile_order_idle_or_already_attempted", flush=True)
        return
    api = owner_request(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_OWNER_ID"])
    prepare(store, secret)
    result = process(store, secret, os.environ["ZEN_CHAT_DISPATCH_TOKEN"], api,
                     request_path=PROFILE_REQUEST, image_workers="3", profile_performance=True)
    print(json.dumps({k: result[k] for k in ("status", "jobId", "count", "channel")}), flush=True)


if __name__ == "__main__":
    try:
        main()
    except CoreBlocked as exc:
        import re
        reason = str(exc)
        print(reason if re.fullmatch(r"[a-z0-9_]{1,100}", reason) else "profile_order_blocked", flush=True)
        raise SystemExit(1)
    except Exception:
        print("profile_order_unavailable", flush=True)
        raise SystemExit(1)
