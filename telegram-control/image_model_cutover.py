"""Activate the approved image model and submit one private legends order."""
import json
import os
import re
import sys
from pathlib import Path
from time import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chat_order import ENDPOINT, owner_request, process
from model_cutover import pinned_target
from settings_client import publish_catalogue, synchronize
from src.editorial_memory import digest, json_bytes
from src.editorial_routerai import MODELS, SUNBURST
from src.editorial_zen_chat_mailbox import model_readiness, read_data
from src.editorial_zen_cloud import CloudCore, GitHubStore
from src.editorial_zen_core import CoreBlocked, settings_canonical

ORDER = "6a4e11a6-39c6-40da-a68a-a2c20b36c310"
PARALLEL_VALIDATION = "e8f62190-ad7e-41d9-8949-6fc5af7e61a6"


def main():
    store = GitHubStore(os.environ["EDITORIAL_PRIVATE_TOKEN"])
    secret = os.environ["ZEN_CORE_INTAKE_SECRET"]
    token = os.environ["ROUTERAI_API_KEY"]
    target = pinned_target()
    if target["images"] != SUNBURST:
        raise CoreBlocked("image_cutover_target_mismatch")
    api = owner_request(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_OWNER_ID"], model_write=True)
    state = read_data(store, "get_status", secret)
    if (not state["privateExecutionConfigured"] or state["stopped"] or state["productionHold"]
            or state["claudyHold"] or state["chatHold"] or any(state["laneHolds"].values())):
        raise CoreBlocked("image_cutover_account_not_idle")
    if read_data(store, "get_budget", secret)["budget"]["unsettledRequest"]:
        raise CoreBlocked("image_cutover_ledger_unsettled")
    if not model_readiness(store, secret, target)["catalogueVerified"]:
        raise CoreBlocked("image_cutover_catalogue_unverified")

    publish_catalogue(ENDPOINT, secret, token)
    body = api("/api/core/models", {})
    old = body["requested"]
    revision = old["revision"]
    reasoning = old["reasoning"]
    prior = {**target, "images": MODELS["image"]}
    if (body.get("publicationAuthorized") is not False or body.get("rssEnabled") is not False
            or old.get("providers") or old["models"] not in (prior, target)
            or old["hash"] != digest(settings_canonical(old["models"], reasoning))
            or not any(m.get("id") == SUNBURST and m.get("available") is True
                       and m.get("priceVerified") is True for m in body.get("catalogue", []))):
        raise CoreBlocked("image_cutover_policy_mismatch")
    if old["models"] == prior:
        body = api("/api/core/models/settings", {"confirm": True, "action": "set",
                   "revision": revision, "models": target, "reasoning": reasoning})
        revision += 1
        updated = body["requested"]
        if updated["revision"] != revision or updated["models"] != target or updated["reasoning"] != reasoning:
            raise CoreBlocked("image_cutover_write_unverified")

    ack = synchronize(CloudCore(store), ENDPOINT, secret)
    view = model_readiness(store, secret, target)
    model_hash = digest(settings_canonical(target, reasoning))
    if (not view["policyMatches"] or not view["catalogueVerified"]
            or ack["models"] != {"revision": revision, "hash": model_hash}):
        raise CoreBlocked("image_cutover_ack_unverified")
    print(f"SUNBURST_ACTIVE_REVISION={revision}", flush=True)

    parallel = os.environ.get("ZEN_PARALLEL_IMAGE_VALIDATION") == "true"
    order = PARALLEL_VALIDATION if parallel else ORDER
    request_path = f"chat-order/{order}/sunburst-request.json"
    raw, _ = store.read(request_path)
    if raw is None:
        now = int(time() * 1000)
        row = {"schema": "zen-core/chat-order-v1", "id": order, "confirm": True,
               "issuedAt": now, "expiresAt": now + 3600000, "channel": "legends", "count": 1,
               "modelRevision": revision, "modelHash": model_hash}
        store.immutable(request_path, json_bytes(row))
    result = process(store, secret, os.environ["ZEN_CHAT_DISPATCH_TOKEN"], api, request_path=request_path,
                     image_workers="3" if parallel else None)
    print(json.dumps({k: result[k] for k in ("status", "jobId", "count", "channel")}), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        reason = str(exc)
        print(reason if isinstance(exc, CoreBlocked) and re.fullmatch(r"[a-z0-9_]{1,100}", reason)
              else "image_model_cutover_unavailable", flush=True)
        sys.exit(1)
