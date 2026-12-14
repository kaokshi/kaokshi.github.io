"""Intake-only client for the existing editorial_zen_core.Core; no paid calls.
Run from a private, persistent executor host with the PR85 Core installed.
"""
import argparse
from decimal import Decimal
import json
import os
import re
import time
import urllib.request
from urllib.error import HTTPError
from urllib.parse import urlsplit
from src.editorial_plan_contract import checkpoint_record
from src.editorial_zen_transport import bridge_opener
from src.editorial_zen_core import CoreBlocked


PAGE_LIMIT = 20
# Match the worker's ASCII cursor alphabet, including its 15 timestamp digits.
CURSOR = re.compile(r"production:index:[0-9]{15}:[-a-zA-Z0-9:]{1,120}")


def _check_cursor(value, prior=None):
    if value is None:
        return
    if not isinstance(value, str) or not CURSOR.fullmatch(value):
        raise ValueError("invalid_queue_response")
    if prior is not None and value <= prior:
        raise ValueError("queue_cursor_not_advancing")


def accept(core, envelope, expected_id, *, production=False, enforce_future_models=False):
    if (not isinstance(envelope, dict)
            or envelope.get("schema") != "zen-core/intake-v1"
            or envelope.get("mode") != "intents_only"
            or any(envelope.get(k) is not False for k in
                   ("executionEnabled", "publicationAuthorized", "rssEnabled"))):
        raise ValueError("unsafe_intake_envelope")
    intent = envelope.get("intent")
    if not isinstance(intent, dict) or set(intent) != {"id", "plan", "releaseAt", "mode"} or intent["id"] != expected_id:
        raise ValueError("intent_id_or_schema_mismatch")
    if intent["mode"] not in ("manual", "semi_autonomous", "autonomous"):
        raise ValueError("invalid_execution_mode")
    if (core.policy.get("execution_enabled") is not production
            or any(core.policy.get(k) is not False for k in ("publication_enabled", "rss_enabled"))):
        raise ValueError("core_not_in_intake_only_mode")
    transition = envelope.get("modeTransition")
    if transition is not None and (not isinstance(transition, dict) or set(transition) != {"mode", "revision"}
            or transition["mode"] not in ("manual", "semi_autonomous", "autonomous")
            or type(transition["revision"]) is not int or not 0 < transition["revision"] <= 2**53-1):
        raise ValueError("invalid_mode_transition")
    if "editorialSettings" in envelope:
        from src.editorial_zen_core import validate_editorial_settings
        intent = {**intent, "editorialSettings": validate_editorial_settings(envelope["editorialSettings"])}
    # Only new cloud orders require the newly approved model policy. Existing
    # orders retain their exact pinned model revision and replay fingerprints.
    if enforce_future_models and not core.db.execute("SELECT 1 FROM jobs WHERE id=?", (expected_id,)).fetchone():
        target = core.policy.get("future_order_models")
        spec = intent.get("editorialSettings", {}).get("models", {})
        if (not isinstance(target, dict) or not target or spec.get("revision", 0) <= 0
                or spec.get("value") != target or intent.get("editorialSettings", {}).get("providers")):
            raise CoreBlocked("new_order_model_policy_pending")
    job_id = core.submit(intent)
    if transition is not None:
        core.apply_mode(job_id, transition["mode"], transition["revision"])
    if "stageIntent" in envelope:
        core.accept_stage_intent(job_id, envelope["stageIntent"])
    return job_id


def pull(endpoint, secret, job_id):
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path != "/internal/zen-core/intake"):
        raise ValueError("invalid_intake_endpoint")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", secret or ""):
        raise ValueError("missing_intake_secret")
    if not re.fullmatch(r"[-a-zA-Z0-9:]{1,120}", job_id):
        raise ValueError("invalid_job_id")
    request = urllib.request.Request(endpoint, data=json.dumps({"id": job_id}).encode(),
                                     headers={"Authorization": "Bearer " + secret,
                                              "Content-Type": "application/json"}, method="POST")
    with bridge_opener().open(request, timeout=15) as response:
        data = response.read(16385)
        if len(data) > 16384:
            raise ValueError("intake_too_large")
        return checkpoint_record(data, "unsafe_intake_envelope")


def build_receipt(core, job_id, observed_at=None, command_id=None, *, production=False):
    snapshot = core.snapshot()
    if (snapshot.get("schema") != "zen-core/v1" or snapshot.get("executionMode") != ("private_executor" if production else "intents_only") or
            snapshot.get("executionEnabled") is not production or any(
            snapshot.get(k) is not False for k in ("publicationAuthorized", "rssEnabled"))):
        raise ValueError("unsafe_core_snapshot")
    jobs = [j for j in snapshot["jobs"] if j["id"] == job_id]
    if len(jobs) != 1:
        raise ValueError("job_missing")
    from src.editorial_forecast import estimates
    observed_at = int(time.time() * 1000) if observed_at is None else observed_at
    forecast = estimates(core, snapshot, job_id, observed_at)
    reserve_by_reason = {}
    for item in snapshot["budget"]["reserveUses"]:
        reason = item["reason"]
        reserve_by_reason[reason] = reserve_by_reason.get(reason, Decimal(0)) + Decimal(item["rub"])
    stored = core.db.execute("SELECT intent FROM jobs WHERE id=?", (job_id,)).fetchone()
    pinned = json.loads(stored[0]).get("editorialSettings") if stored else None
    settings_report = {}
    if pinned is not None:
        from src.editorial_zen_core import validate_editorial_settings
        spec = validate_editorial_settings(pinned)["models"]
        settings_report = {"editorialSettingsReport": {"models": {
            "revision": spec["revision"], "hash": spec["hash"]}}}
    return {**settings_report, **({"stageAcknowledgment": core.stage_acknowledgment(job_id, command_id)} if command_id else {}),
            "schema": "zen-core/receipt-v1", "jobId": job_id,
            "observedAt": observed_at,
            "modeRevision": jobs[0]["modeRevision"], "effectiveMode": jobs[0]["mode"],
            "articles": [{"id": a["id"], "meteredRub": format(Decimal(a["meteredRub"]), "f"),
                          "acceptedImageSlots": a["acceptedImageSlots"], "forecast": forecast[a["id"]],
                          "stages": [{"id": s["id"],
                                      "status": "not_started" if s["status"] == "released" else s["status"],
                                      **({"reason": s["reason"]} if s.get("reason") else {})} for s in a["stages"]]}
                         for a in jobs[0]["articles"]],
            "budget": {k: (format(Decimal(snapshot["budget"][k]), "f") if k.endswith("Rub")
                           else snapshot["budget"][k]) for k in (
                "day", "timezone", "mainDailyRub", "reserveDailyRub", "mainRemainingRub",
                "reserveRemainingRub", "meteredRub", "unsettledRequest", "overrun",
                "rollingStart", "rollingCapRub", "rollingRemainingRub", "rollingMeteredRub", "rollingOverrun")},
            "reserveReasons": [{"reason": k, "rub": format(v, "f")} for k, v in sorted(reserve_by_reason.items())],
            "executionEnabled": False, "publicationAuthorized": False, "rssEnabled": False}


def push_receipt(endpoint, secret, receipt):
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path != "/internal/zen-core/intake"):
        raise ValueError("invalid_intake_endpoint")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", secret or ""):
        raise ValueError("missing_intake_secret")
    request = urllib.request.Request(endpoint.removesuffix("/intake") + "/receipt",
                                     data=json.dumps(receipt).encode(),
                                     headers={"Authorization": "Bearer " + secret,
                                              "Content-Type": "application/json"}, method="POST")
    with bridge_opener().open(request, timeout=15) as response:
        raw = response.read(1025)
        if len(raw) > 1024 or checkpoint_record(raw, "receipt_not_confirmed").get("accepted") is not True:
            raise ValueError("receipt_not_confirmed")


def discover(endpoint, secret, cursor=None):
    _check_cursor(cursor)
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path != "/internal/zen-core/intake"):
        raise ValueError("invalid_intake_endpoint")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", secret or ""):
        raise ValueError("missing_intake_secret")
    request = urllib.request.Request(endpoint.removesuffix("/intake") + "/queue",
                                     data=json.dumps({"cursor": cursor}).encode(),
                                     headers={"Authorization": "Bearer " + secret,
                                              "Content-Type": "application/json"}, method="POST")
    with bridge_opener().open(request, timeout=15) as response:
        raw = response.read(8193)
        if len(raw) > 8192:
            raise ValueError("queue_response_too_large")
        row = checkpoint_record(raw, "invalid_queue_response")
    if (row.get("schema") != "zen-core/queue-v1" or "nextCursor" not in row
            or row.get("mode") != "intents_only" or type(row.get("stopped")) is not bool
            or any(row.get(k) is not False for k in ("executionEnabled", "publicationAuthorized", "rssEnabled"))):
        raise ValueError("unsafe_queue_response")
    ids = row.get("ids")
    nxt = row.get("nextCursor")
    if (not isinstance(ids, list) or len(ids) > PAGE_LIMIT
            or any(not isinstance(i, str) or not re.fullmatch(r"[-a-zA-Z0-9:]{1,120}", i) for i in ids)
            or len(set(ids)) != len(ids) or row["stopped"] and (ids or nxt is not None)):
        raise ValueError("invalid_queue_response")
    _check_cursor(nxt, cursor)
    return ids, nxt


def drain(core, endpoint, secret, *, max_pages=10, cursor=None, fetch_page=discover,
          fetch_intent=pull, send_receipt=push_receipt, production=False, enforce_future_models=False):
    # One bounded polling cycle. Only durable intent submission and receipt delivery.
    if type(max_pages) is not int or not 1 <= max_pages <= 10:
        raise ValueError("invalid_intake_page_limit")
    _check_cursor(cursor)
    delivered, skipped = 0, 0
    seen = set()
    for _ in range(max_pages):
        ids, nxt = fetch_page(endpoint, secret, cursor)
        # Reject the entire stale page before fetching, accepting or acknowledging
        # any of its orders, including when a different page adapter is used.
        _check_cursor(nxt, cursor)
        for job_id in ids:
            if job_id in seen:
                continue
            seen.add(job_id)
            try:
                envelope = fetch_intent(endpoint, secret, job_id)
            except HTTPError as exc:
                if exc.code in (404, 409):
                    skipped += 1
                    continue
                raise
            try:
                core.access(lambda c: accept(c, envelope, job_id, production=production,
                                             enforce_future_models=enforce_future_models), change=True)
            except CoreBlocked as exc:
                if str(exc) != "new_order_model_policy_pending":
                    raise
                # This order is not accepted or acknowledged. Continue existing
                # work; the queue can be rescanned after the owner fixes its pin.
                print("ZEN_NEW_ORDER_MODEL_POLICY_PENDING", flush=True)
                skipped += 1
                continue
            receipt = core.access(lambda c: build_receipt(c, job_id, command_id=(envelope.get("stageIntent") or {}).get("id"), production=production))
            try:
                send_receipt(endpoint, secret, receipt)
            except HTTPError as exc:
                if exc.code in (404, 409):
                    skipped += 1
                    continue
                raise
            delivered += 1
        if nxt is None:
            return {"delivered": delivered, "skipped": skipped, "nextCursor": None}
        cursor = nxt
    return {"delivered": delivered, "skipped": skipped, "nextCursor": cursor}


def main():
    from src.editorial_zen_cloud import CloudCore, GitHubStore
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--job")
    group.add_argument("--queue", action="store_true")
    parser.add_argument("--cursor")
    parser.add_argument("--report", action="store_true", help="Send informational snapshot after intake")
    args = parser.parse_args()
    core = CloudCore(GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN")))
    if args.queue:
        result = drain(core, args.endpoint, os.environ.get("ZEN_CORE_INTAKE_SECRET"), cursor=args.cursor, enforce_future_models=True)
        print(json.dumps({**result, "mode": "intents_only", "executed": False, "publicationAuthorized": False}))
        return
    envelope = pull(args.endpoint, os.environ.get("ZEN_CORE_INTAKE_SECRET"), args.job)
    job_id = core.access(lambda c: accept(c, envelope, args.job, enforce_future_models=True), change=True)
    if args.report:
        push_receipt(args.endpoint, os.environ.get("ZEN_CORE_INTAKE_SECRET"), core.access(lambda c: build_receipt(c, job_id, command_id=(envelope.get("stageIntent") or {}).get("id"))))
    print(json.dumps({"id": job_id, "mode": "intents_only", "receiptConfirmed": args.report,
                      "executed": False, "publicationAuthorized": False}))


if __name__ == "__main__":
    main()
