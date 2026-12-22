"""Fail-closed control observation from the owner-authenticated ZEN CORE Worker."""
import json
import os
import re
import time
from urllib.parse import urlsplit
from urllib.request import Request
from urllib.error import HTTPError
from .editorial_plan_contract import checkpoint_record
from .editorial_zen_transport import bridge_opener

from .editorial_zen_core import CoreBlocked


def validate_control(row, job_id, mode, *, now=None, require_execution=True):
    now = int(time.time() * 1000) if now is None else now
    if (not isinstance(row, dict) or row.get("schema") != "zen-core/control-v1"
            or row.get("jobId") != job_id or type(row.get("observedAt")) is not int
            or not now - 30000 <= row["observedAt"] <= now + 5000
            or type(row.get("version")) is not int or row["version"] < 0
            or row.get("publicationAuthorized") is not False or row.get("rssEnabled") is not False):
        raise CoreBlocked("control_observation_invalid")
    if row.get("stopped") is not False or row.get("controlClear") is not True or row.get("reason") is not None:
        raise CoreBlocked("control_blocked")
    if mode not in ("manual", "semi_autonomous", "autonomous") or row.get("mode") != mode or row.get("jobMode") != mode:
        raise CoreBlocked("control_mode_changed")
    if require_execution and row.get("executionEnabled") is not True:
        raise CoreBlocked("control_execution_disabled")
    if not require_execution and row.get("executionEnabled") is not False:
        raise CoreBlocked("control_not_in_test_mode")
    revision = row.get("modeRevision", 0)
    if type(revision) is not int or not 0 <= revision <= row["version"]:
        raise CoreBlocked("invalid_control_mode_revision")
    return revision


def account_flags(row, *, now=None):
    """Project a fresh, complete Worker observation. Missing or malformed never means free."""
    now = int(time.time() * 1000) if now is None else now
    keys = {"schema", "observedAt", "executionEnabled", "production", "claudyEditorial", "chat", "productionLanes"}
    if (not isinstance(row, dict) or not keys <= row.keys()
            or row["schema"] != "zen-core/account-status-v1" or type(row["executionEnabled"]) is not bool
            or type(row["observedAt"]) is not int or not now - 30000 <= row["observedAt"] <= now + 5000
            or not isinstance(row["productionLanes"], dict)
            or set(row["productionLanes"]) != {"cinema", "legends", "science"}):
        raise CoreBlocked("account_status_invalid")

    def occupied(hold, *, chat=False):
        if hold is None:
            return False
        field = "status" if chat else "operation"
        if (not isinstance(hold, dict) or not isinstance(hold.get("id"), str) or not hold["id"].strip()
                or type(hold.get("startedAt")) is not int or hold["startedAt"] <= 0
                or not isinstance(hold.get(field), str) or not hold[field].strip()):
            raise CoreBlocked("account_status_invalid")
        return True

    return {"privateExecutionConfigured": row["executionEnabled"],
            "productionHold": occupied(row["production"]), "claudyHold": occupied(row["claudyEditorial"]),
            "chatHold": occupied(row["chat"], chat=True),
            "laneHolds": {k: occupied(v) for k, v in row["productionLanes"].items()}}


def control_guard(endpoint, secret):
    parsed = urlsplit(endpoint or "")
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path != "/internal/zen-core/control"
            or not re.fullmatch(r"[a-fA-F0-9]{64}", secret or "")):
        raise CoreBlocked("control_configuration_missing")
    opener = bridge_opener()

    def check(job_id, mode):
        req = Request(endpoint, method="POST", data=json.dumps({"id": job_id}).encode(),
                      headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"})
        try:
            with opener.open(req, timeout=8) as response:
                raw = response.read(4097)
                if len(raw) > 4096:
                    raise ValueError
                row = checkpoint_record(raw, "control_unavailable")
        except (OSError, ValueError):
            raise CoreBlocked("control_unavailable") from None
        return validate_control(row, job_id, mode)

    return check


def configured_guard():
    return control_guard(os.getenv("ZEN_CORE_CONTROL_ENDPOINT"), os.getenv("ZEN_CORE_INTAKE_SECRET"))


def configured_account():
    endpoint = os.getenv("ZEN_CORE_CONTROL_ENDPOINT", "")
    secret = os.getenv("ZEN_CORE_INTAKE_SECRET", "")
    # Reuse endpoint validation; no redirect or credential fallback.
    control_guard(endpoint, secret)
    target = endpoint.removesuffix("/control") + "/account"
    opener = bridge_opener()

    def account(action, job_id=None, operation=None, outcome=None, *, lane=None, batch=None):
        data = {"action": action, "id": job_id, "operation": operation}
        if outcome is not None:
            data["outcome"] = outcome
        if lane is not None:
            # Separate Claudy editorial lock; RouterAI requests never carry a lane.
            if lane not in ("claudy_editorial", "cinema", "legends", "science"):
                raise CoreBlocked("invalid_account_lane")
            data["lane"] = lane
        if batch is not None:
            data["batch"] = batch
        req = Request(target, method="POST", data=json.dumps(data).encode(),
                      headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"})
        try:
            with opener.open(req, timeout=8) as response:
                # A status may contain three RouterAI lanes plus the other account
                # and chat holds. Claim/close acknowledgments remain small.
                limit = 4096 if action == "status" else 1024
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise ValueError
                # An ambiguous acknowledgement is not a definite rejection.
                # Keep any pending reservation for reconciliation.
                row = checkpoint_record(raw, "account_gate_unavailable")
        except HTTPError as exc:
            if action == "claim" and exc.code in (400, 401, 403, 409):
                raise CoreBlocked("account_claim_rejected") from None
            raise CoreBlocked("account_gate_unavailable") from None
        except (OSError, ValueError):
            raise CoreBlocked("account_gate_unavailable") from None
        if action == "status":
            if not isinstance(row, dict) or row.get("schema") != "zen-core/account-status-v1" or type(row.get("executionEnabled")) is not bool:
                raise CoreBlocked("account_status_invalid")
            return row
        if not isinstance(row, dict) or row.get("claimed" if action == "claim" else "closed") is not True:
            raise CoreBlocked("account_gate_denied")
        return row
    return account
