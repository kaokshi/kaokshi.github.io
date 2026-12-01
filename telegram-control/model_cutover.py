"""One explicitly approved model cutover, no production requests or releases."""
import json
import os
from pathlib import Path
import re
import sys
from time import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from settings_client import publish_catalogue, synchronize
from chat_order import owner_request
from src.editorial_zen_chat_mailbox import read_data, model_readiness
from src.editorial_zen_cloud import CloudCore, GitHubStore
from src.editorial_zen_core import CoreBlocked, MODEL_ROLES, settings_canonical
from src.editorial_memory import digest, json_bytes

REQUEST = "model-cutover/request.json"
ENDPOINT = "https://zen-editorial-control.kvasrapr.workers.dev/internal/zen-core/intake"
CONFIG = Path(__file__).resolve().parents[1] / "config" / "zen_core.json"
# The two cutovers the owner already approved. Each names the single role it
# changes and the model that role had before it.
DRAFT_CUTOVER = ("draft", "anthropic/claude-sonnet-5.5")
EDITOR_CUTOVER = ("edit", "deepseek/deepseek-v4-pro-0813")


def pinned_target():
    """The model set the owner pinned in config/zen_core.json.

    The cutover code must never carry its own copy of the model set: a
    mismatch between the two would block a legitimate change or, worse,
    apply a change nobody approved.
    """
    settings = json.loads(CONFIG.read_text(encoding="utf-8"))
    target = settings.get("future_order_models")
    if not isinstance(target, dict) or set(target) != set(MODEL_ROLES):
        raise CoreBlocked("model_cutover_target_invalid")
    return target


def validate(raw, now):
    row = json.loads(raw or b"null")
    if (not isinstance(row, dict) or set(row) != {"schema", "id", "confirm", "issuedAt", "expiresAt",
                                                 "expectedRevision", "expectedHash"}
            or row["schema"] not in ("zen-core/model-cutover-v1", "zen-core/model-editor-cutover-v1")
            or row["confirm"] is not True
            or not isinstance(row["id"], str) or not re.fullmatch(r"[a-f0-9-]{36}", row["id"])
            or type(row["expectedRevision"]) is not int or not 1 <= row["expectedRevision"] < 2**53-1
            or not isinstance(row["expectedHash"], str) or not re.fullmatch(r"[a-f0-9]{64}", row["expectedHash"])
            or type(row["issuedAt"]) is not int or type(row["expiresAt"]) is not int
            or not 0 < row["expiresAt"] - row["issuedAt"] <= 3600000
            or not row["issuedAt"] - 30000 <= now <= row["expiresAt"]):
        raise CoreBlocked("model_cutover_request_invalid")
    return row


def prior_policy(target, req):
    """The policy in force before the approved cutover.

    Only the role the owner approved may differ from the pinned target, and
    it must differ in exactly the documented way. Every other role stays as
    config/zen_core.json declares it.
    """
    if target != pinned_target():
        raise CoreBlocked("model_cutover_target_invalid")
    role, previous = EDITOR_CUTOVER if req["schema"] == "zen-core/model-editor-cutover-v1" else DRAFT_CUTOVER
    if target.get(role) == previous:
        raise CoreBlocked("model_cutover_target_invalid")
    return {**target, role: previous}


def apply_editor(view, req, call):
    """Use the already-deployed owner settings endpoint, no Worker redeployment."""
    target = view["target"]
    prior = prior_policy(target, req)
    if req["schema"] != "zen-core/model-editor-cutover-v1":
        raise CoreBlocked("model_cutover_request_invalid")
    body = call("/api/core/models", {})
    old = body.get("requested", {})
    reasoning = old.get("reasoning")
    if (not isinstance(reasoning, dict) or set(reasoning) != set(target)
            or old.get("providers") or body.get("publicationAuthorized") is not False
            or body.get("rssEnabled") is not False
            or digest(settings_canonical(prior, reasoning)) != req["expectedHash"]
            or not all(any(m.get("id") == mid and m.get("available") is True
                           and m.get("priceVerified") is True for m in body.get("catalogue", []))
                       for mid in set(target.values()))):
        raise CoreBlocked("model_cutover_policy_changed")
    newhash = digest(settings_canonical(target, reasoning))
    if (old.get("revision") == req["expectedRevision"] + 1 and old.get("hash") == newhash
            and old.get("models") == target):
        return old["revision"]
    if (old.get("revision") != req["expectedRevision"] or old.get("hash") != req["expectedHash"]
            or old.get("models") != prior):
        raise CoreBlocked("model_cutover_policy_changed")
    result = call("/api/core/models/settings", {"confirm": True, "action": "set",
                  "revision": old["revision"], "models": target, "reasoning": reasoning})
    new = result.get("requested", {})
    if (new.get("revision") != req["expectedRevision"] + 1 or new.get("hash") != newhash
            or new.get("models") != target or new.get("reasoning") != reasoning or new.get("providers")):
        raise CoreBlocked("model_cutover_write_unverified")
    return new["revision"]


def check_state(store, secret, req):
    control = read_data(store, "get_status", secret)
    if (control["privateExecutionConfigured"] is not True or control["stopped"]
            or control["productionHold"] or control["claudyHold"] or control["chatHold"]
            or any(control["laneHolds"].values())):
        raise CoreBlocked("model_cutover_account_not_idle")
    core = CloudCore(store)
    if core.access(lambda c: c.snapshot()["budget"]["unsettledRequest"]):
        raise CoreBlocked("model_cutover_ledger_unsettled")
    target = core.access(lambda c: c.policy["future_order_models"])
    view = model_readiness(store, secret, target)
    if not view["catalogueVerified"]:
        raise CoreBlocked("model_cutover_catalogue_unverified")
    requested = view["requested"]
    models, reasoning = requested["models"], requested["reasoning"]
    prior = prior_policy(target, req)
    expected_hash = digest(settings_canonical(prior, reasoning))
    if requested.get("providers") or expected_hash != req["expectedHash"]:
        raise CoreBlocked("model_cutover_policy_changed")
    old = models["revision"] == req["expectedRevision"] and models["hash"] == expected_hash and models["value"] == prior
    new = (models["revision"] == req["expectedRevision"] + 1 and models["value"] == target
           and models["hash"] == digest(settings_canonical(target, reasoning)))
    if not (old or new):
        raise CoreBlocked("model_cutover_policy_changed")
    return view, new


def main():
    try:
        if len(sys.argv) != 2 or sys.argv[1] not in ("prepare", "apply_editor", "sync"):
            raise CoreBlocked("model_cutover_command_invalid")
        store = GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN"))
        raw, _ = store.read(REQUEST)
        req = validate(raw, int(time() * 1000))
        secret = os.environ.get("ZEN_CORE_INTAKE_SECRET")
        view, new = check_state(store, secret, req)
        if sys.argv[1] == "prepare":
            with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as out:
                out.write("ZEN_MODEL_CUTOVER_REQUEST=" + json.dumps({**req, "target": view["target"]}, separators=(",", ":")) + "\n")
                editor = req["schema"] == "zen-core/model-editor-cutover-v1"
                out.write("ZEN_MODEL_CUTOVER_DEPLOY=" + ("false" if new or editor else "true") + "\n")
                out.write("ZEN_MODEL_EDITOR_APPLY=" + ("true" if editor and not new else "false") + "\n")
            print("MODEL_CUTOVER_PREFLIGHT_PASSED")
            return 0
        if sys.argv[1] == "apply_editor":
            call = owner_request(os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_OWNER_ID"),
                                 model_write=True)
            revision = apply_editor(view, req, call)
            print("MODEL_EDITOR_REQUESTED_REVISION=" + str(revision), flush=True)
            return 0
        if not new:
            raise CoreBlocked("model_cutover_policy_not_requested")
        publish_catalogue(ENDPOINT, secret, os.environ["ROUTERAI_API_KEY"])
        ack = synchronize(CloudCore(store), ENDPOINT, secret)
        confirmed, new = check_state(store, secret, req)
        if not new or not confirmed["policyMatches"] or ack["models"] != {
                k: confirmed["requested"]["models"][k] for k in ("revision", "hash")}:
            raise CoreBlocked("model_cutover_ack_unverified")
        receipt = {"schema": "zen-core/model-cutover-receipt-v1", "id": req["id"],
                   "status": "synchronized", "settings": confirmed["requested"],
                   "ack": ack, "catalogueVerified": True, "paidRequests": 0,
                   "publicationAuthorized": False, "rssEnabled": False}
        store.immutable("model-cutover/receipts/" + req["id"] + ".json", json_bytes(receipt))
        print(json.dumps({"status": "synchronized", "revision": ack["models"]["revision"],
                          "paidRequests": 0, "publicationAuthorized": False, "rssEnabled": False}))
        return 0
    except Exception as exc:
        reason = str(exc)
        print("MODEL_CUTOVER_BLOCKED_" + (reason if isinstance(exc, CoreBlocked) and re.fullmatch(r"[a-z0-9_]{1,100}", reason) else "unavailable"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
