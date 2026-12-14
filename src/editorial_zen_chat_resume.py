"""Typed resumption of an approved private pilot, with a narrowly scoped owner cinema retry."""
import hashlib
import json
import os
import re
from contextlib import closing
from decimal import Decimal
from time import time
from urllib.request import Request, build_opener

from .editorial_http import NoRedirect
from .editorial_zen_chat_mailbox import UUID, encode, bridge_read, read_data
from .editorial_zen_cloud import GitHubStore, STATE
from .editorial_zen_control import control_guard
from .editorial_zen_core import (Core, CoreBlocked, MAX_ARTICLES_PER_ORDER,
                              SCOPED_PILOT_MAIN_CEILING)
from .editorial_zen_dispatch import select_stage
from .editorial_zen_recovery import (release_blocked_stage, recovery_status, cinema_scoped_release_reason,
                                     release_archived_science_visual)
from .editorial_seedream_billing import reconcile_saved_image
from .editorial_plan_contract import (LEGENDS_PLAN_REASON, LEGENDS_VISUAL_REASON,
                                      release_paid_legends_plan, release_paid_legends_visual)

REQUEST = "chat-resume/request.json"
RECEIPTS = "chat-resume/receipts/"
CLAIMS = "chat-resume/claims/"
CONTROL = "https://zen-editorial-control.kvasrapr.workers.dev/internal/zen-core/control"
DISPATCH = "https://api.github.com/repos/kaokshi/kaokshi.github.io/actions/workflows/zen-core-intake-runner.yml/dispatches"
RETRY_SCHEMA = "zen-core/chat-cinema-retry-v1"
LEGENDS_RETRY_SCHEMA = "zen-core/chat-legends-plan-replay-v1"
VISUAL_RETRY_SCHEMA = "zen-core/chat-legends-visual-replay-v1"
SEEDREAM_RECOVERY_SCHEMA = "zen-core/chat-seedream-recovery-v1"
SCIENCE_REVIEW_SCHEMA = "zen-core/chat-science-visual-retry-v1"
MARKER_RETRY_SCHEMA = "zen-core/chat-marker-cleanup-retry-v1"
from .editorial_marker_cleanup import RECOVERY_ARTICLE, RECOVERY_REASON, release_recovery
from .editorial_semantic_handoff import REASON as SEMANTIC_REASON, release_semantic
SEMANTIC_RETRY_SCHEMA = "zen-core/chat-assistant-semantic-retry-v1"

# Only fixed internal codes are suitable for a private receipt. No arbitrary
# exception messages, provider responses, URLs, credentials or article text.
PREFLIGHT_REASONS = frozenset({
    "resume_ledger_changed", "resume_control_or_hold",
    "marker_cleanup_scope_invalid", "marker_cleanup_state_changed",
    "marker_cleanup_paid_scope_changed", "marker_cleanup_source_changed",
    "marker_cleanup_structural_check_failed",
    "assistant_semantic_patch_invalid", "assistant_semantic_scope_invalid",
    "assistant_semantic_state_changed", "assistant_semantic_paid_scope_changed",
    "assistant_semantic_evidence_missing", "assistant_semantic_structure_failed",
    "seedream_recovery_pending_scope_invalid", "seedream_recovery_evidence_invalid",
    "resume_budget_policy_unavailable", "resume_executor_unavailable",
    "resume_budget_blocked", "resume_job_not_confirmed", "resume_mode_changed",
    "resume_mode_not_autonomous", "resume_article_not_confirmed",
    "resume_article_not_ready", "recovery_state_changed", "saved_legends_plan_not_verified", "saved_legends_visual_not_verified",
    "recovery_reason_not_releasable", "financial_reconciliation_required",
    "control_observation_invalid", "control_blocked", "control_mode_changed",
    "control_execution_disabled", "control_unavailable",
    "chat_bridge_not_available", "chat_bridge_network_unavailable",
    "chat_bridge_response_too_large", "chat_bridge_invalid_json",
    "chat_bridge_contract_invalid", "cloud_storage_rate_limited",
    "cloud_storage_unavailable", "cloud_ledger_busy",
})


def blocked_receipt(exc):
    reason = str(exc) if isinstance(exc, CoreBlocked) else ""
    if reason not in PREFLIGHT_REASONS and not re.fullmatch(
            r"chat_bridge_(queue|account|executor_settings)_http_(400|401|403|404|405|409|429|500|502|503|504|other)",
            reason):
        reason = "resume_preflight_unavailable"
    return {"status": "blocked", "reason": reason}



def validate(raw):
    try:
        if not isinstance(raw, bytes) or len(raw) > 2048:
            raise ValueError
        row = json.loads(raw)
        if (not isinstance(row, dict) or set(row) != {
                "schema", "id", "command", "confirm", "issuedAt", "expiresAt",
                "jobId", "articles", "ledgerRevision"}
                or (row["schema"], row["command"]) not in (("zen-core/chat-resume-v1", "resume_pilot"),
                                                             (RETRY_SCHEMA, "retry_cinema_images"),
                                                             (LEGENDS_RETRY_SCHEMA, "replay_legends_plan"),
                                                             (VISUAL_RETRY_SCHEMA, "replay_legends_visual"),
                                                             (SEEDREAM_RECOVERY_SCHEMA, "recover_seedream_charge"),
                                                             (SCIENCE_REVIEW_SCHEMA, "retry_archived_science_visual"),
                                                             (MARKER_RETRY_SCHEMA, "retry_marker_cleanup"),
                                                             (SEMANTIC_RETRY_SCHEMA, "retry_assistant_semantic"))
                or row["confirm"] is not True
                or not isinstance(row["id"], str) or not UUID.fullmatch(row["id"])
                or not isinstance(row["jobId"], str) or not re.fullmatch(r"agent:[a-f0-9-]{36}", row["jobId"])
                or not isinstance(row["ledgerRevision"], str)
                or not re.fullmatch(r"[a-f0-9]{40}", row["ledgerRevision"])
                or type(row["issuedAt"]) is not int or type(row["expiresAt"]) is not int
                or not 1 <= row["expiresAt"] - row["issuedAt"] <= 1800000):
            raise ValueError
        articles = row["articles"]
        # A confirmed order holds up to nine articles; the resume request must
        # be able to name every one of them.
        if (not isinstance(articles, list) or not 1 <= len(articles) <= MAX_ARTICLES_PER_ORDER
                or any(not isinstance(a, str) or not re.fullmatch(r"(cinema|science|legends)/[1-9]", a) for a in articles)
                or len(set(articles)) != len(articles)
                or len({a.split("/")[0] for a in articles}) != 1):
            raise ValueError
        if row["schema"] == RETRY_SCHEMA and any(not a.startswith("cinema/") for a in articles):
            raise ValueError
        if row["schema"] in (LEGENDS_RETRY_SCHEMA, VISUAL_RETRY_SCHEMA, SEEDREAM_RECOVERY_SCHEMA) and (len(articles) > 2 or any(not a.startswith("legends/") for a in articles)):
            raise ValueError
        if row["schema"] == SCIENCE_REVIEW_SCHEMA and (len(articles) > 2 or any(not a.startswith("science/") for a in articles)):
            raise ValueError
        if row["schema"] in (MARKER_RETRY_SCHEMA, SEMANTIC_RETRY_SCHEMA) and (
                row["jobId"] + "/" + "/".join(articles) != RECOVERY_ARTICLE or articles != ["legends/1"]):
            raise ValueError
        return row
    except (ValueError, KeyError, TypeError):
        raise CoreBlocked("invalid_chat_resume_request") from None


def preflight(store, row, secret, *, bridge=bridge_read, guard_factory=control_guard):
    raw, revision = store.read(STATE)
    if not raw or revision != row["ledgerRevision"]:
        raise CoreBlocked("resume_ledger_changed")
    channel = row["articles"][0].split("/")[0]
    finance = row["schema"] == SEEDREAM_RECOVERY_SCHEMA
    state = read_data(store, "get_status", secret, bridge=bridge)
    if (state["stopped"] or not state["privateExecutionConfigured"]
            or state["productionHold"] or state["claudyHold"] or state["chatHold"]
            or (not finance and state["laneHolds"][channel])):
        raise CoreBlocked("resume_control_or_hold")
    policy = bridge(secret, "executor-settings")
    main = policy.get("mainKop")
    if (policy.get("schema") != "zen-core/budget-policy-v1" or type(main) is not int
            or not 100 <= main <= 1000000 or policy.get("reserveKop") != 5000):
        raise CoreBlocked("resume_budget_policy_unavailable")
    core = Core(":memory:", checkpoint=raw)
    with closing(core.db):
        if core.policy.get("private_executor_available") is not True:
            raise CoreBlocked("resume_executor_unavailable")
        # In-memory planning only; the actual runner retains every execution gate.
        core.policy["execution_enabled"] = True
        core.main = min(Decimal(main) / 100, SCOPED_PILOT_MAIN_CEILING)
        core.rolling_cap = core.main * 30
        if finance:
            account = bridge(secret, "account")
            if (account.get("schema") != "zen-core/account-status-v1"
                    or account.get("executionEnabled") is not True or account.get("production")
                    or account.get("claudyEditorial") or account.get("chat")):
                raise CoreBlocked("resume_control_or_hold")
            scope = {row["jobId"] + "/" + name for name in row["articles"]}
            reconcile_saved_image(store, core, scope, (account.get("productionLanes") or {}).get("legends"))
        snap = core.snapshot()
        budget = snap["budget"]
        if (budget["unsettledRequest"] or budget["overrun"] or budget["rollingOverrun"]
                or Decimal(budget["mainRemainingRub"]) <= 0 or Decimal(budget["rollingRemainingRub"]) <= 0):
            raise CoreBlocked("resume_budget_blocked")
        job = next((j for j in snap["jobs"] if j["id"] == row["jobId"]), None)
        if job is None:
            raise CoreBlocked("resume_job_not_confirmed")
        articles = {a["id"]: a for a in job["articles"]}
        guard = guard_factory(CONTROL, secret)
        if guard(job["id"], job["mode"]) != job["modeRevision"]:
            raise CoreBlocked("resume_mode_changed")
        retry = row["schema"] in (RETRY_SCHEMA, LEGENDS_RETRY_SCHEMA, VISUAL_RETRY_SCHEMA, SEEDREAM_RECOVERY_SCHEMA, SCIENCE_REVIEW_SCHEMA, MARKER_RETRY_SCHEMA, SEMANTIC_RETRY_SCHEMA)
        if retry and job["mode"] != "autonomous":
            raise CoreBlocked("resume_mode_not_autonomous")
        releases = []
        for name in row["articles"]:
            article = row["jobId"] + "/" + name
            if article not in articles:
                raise CoreBlocked("resume_article_not_confirmed")
            if row["schema"] == LEGENDS_RETRY_SCHEMA:
                release_paid_legends_plan(store, core, article)
                releases.append(f"{name}:plan:{LEGENDS_PLAN_REASON}")
            elif row["schema"] == VISUAL_RETRY_SCHEMA:
                release_paid_legends_visual(store, core, article)
                releases.append(f"{name}:visual_plan:{LEGENDS_VISUAL_REASON}")
            elif row["schema"] == SCIENCE_REVIEW_SCHEMA:
                reason = recovery_status(core, article).get("reason")
                release_archived_science_visual(core, article)
                releases.append(f"{name}:qa:{reason}")
            elif row["schema"] == MARKER_RETRY_SCHEMA:
                release_recovery(store, core, article)
                releases.append(f"{name}:edit:{RECOVERY_REASON}")
            elif row["schema"] == SEMANTIC_RETRY_SCHEMA:
                release_semantic(store, core, article)
                releases.append(f"{name}:visual_plan:{SEMANTIC_REASON}")
            elif retry and not finance:
                # Simulate the exact owner release on this disposable ledger copy.
                # The actual runner must verify the same blob and re-run all QA.
                reason = recovery_status(core, article).get("reason")
                if not cinema_scoped_release_reason(article, "images", reason):
                    raise CoreBlocked("recovery_reason_not_releasable")
                release_blocked_stage(core, article, "images", reason, confirm=True)
                releases.append(f"{name}:images:{reason}")
            if select_stage(core, article)["status"] != "ready":
                raise CoreBlocked("resume_article_not_ready")
    # Do not let a stale preflight authorize a later ledger version.
    if store.read(STATE)[1] != revision:
        raise CoreBlocked("resume_ledger_changed")
    inputs = {
        "pilot_job": row["jobId"], "pilot_articles": ",".join(row["articles"]),
        "pilot_channel": channel, "pilot_passes": "auto" if retry else "1",
        "release_stages": ",".join(releases), "waive_lanes": "", "settings_only": "false"}
    if finance:
        inputs["release_stages"] = "seedream:reconcile_saved_image"
    if retry:
        inputs["resume_ledger_revision"] = revision
    if row["schema"] in (MARKER_RETRY_SCHEMA, SEMANTIC_RETRY_SCHEMA):
        inputs.update(image_workers="3", profile_performance="true")
    return {"ref": "main", "inputs": inputs}


def dispatch(payload, token):
    if not token:
        raise CoreBlocked("resume_dispatch_not_configured")
    req = Request(DISPATCH, method="POST", data=encode(payload), headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json",
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    # Never retry a dispatch POST: its response can be lost after acceptance.
    with build_opener(NoRedirect()).open(req, timeout=20) as response:
        if response.status not in (200, 204):
            raise CoreBlocked("resume_dispatch_unknown")


def process(store, secret, token, *, enabled=False, clock=lambda: int(time() * 1000),
            planner=preflight, submit=dispatch):
    raw, _ = store.read(REQUEST)
    if raw is None:
        return "idle"
    row = validate(raw)
    digest = hashlib.sha256(raw).hexdigest()
    receipt_path = RECEIPTS + row["id"] + ".json"
    claim_path = CLAIMS + row["id"] + ".json"
    old, _ = store.read(receipt_path)
    if old is not None:
        if json.loads(old).get("requestSha256") != digest:
            raise CoreBlocked("resume_id_conflict")
        return "already_recorded"
    # An interrupted or uncertain submission is never replayed.
    claim, _ = store.read(claim_path)
    if claim is not None:
        if json.loads(claim).get("requestSha256") != digest:
            raise CoreBlocked("resume_id_conflict")
        return "claim_requires_reconciliation"
    now = clock()
    if not row["issuedAt"] - 30000 <= now <= row["expiresAt"]:
        outcome = {"status": "expired"}
    elif not enabled:
        # Preflight only: a separate explicit deployment decision enables dispatch.
        try:
            planner(store, row, secret)
            outcome = {"status": "preflight_passed"}
        except Exception as exc:
            outcome = blocked_receipt(exc)
    else:
        try:
            payload = planner(store, row, secret)
        except Exception as exc:
            outcome = blocked_receipt(exc)
        else:
            if clock() > row["expiresAt"]:
                outcome = {"status": "expired"}
            else:
                # Compare-and-swap CREATE, not immutable(): only the creator may submit.
                # Any ambiguous create response aborts before dispatch.
                store.write(claim_path, encode({"requestSha256": digest, "claimedAt": clock()}), None)
                try:
                    if clock() > row["expiresAt"]:
                        outcome = {"status": "expired"}
                    else:
                        submit(payload, token)
                        outcome = {"status": "dispatch_accepted"}
                except Exception:
                    outcome = {"status": "dispatch_unknown"}
    receipt = {"schema": "zen-core/chat-resume-receipt-v1", "id": row["id"],
               "requestSha256": digest, "observedAt": clock(), "jobId": row["jobId"],
               "articles": row["articles"], "publicationAuthorized": False, "rssEnabled": False,
               **outcome}
    store.immutable(receipt_path, encode(receipt))
    return outcome["status"]


def main():
    event = os.environ.get("GITHUB_EVENT_NAME")
    enabled = os.environ.get("ZEN_CHAT_RESUME_ENABLED") == "true"
    # A code push may run the offline suite but must not consume a queued
    # instruction or access its private store, even if resume is enabled.
    if event not in (None, "workflow_dispatch") and not (event == "schedule" and enabled):
        print("ZEN chat resume: skipped_event")
        return 0
    try:
        status = process(GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN")),
                         os.environ.get("ZEN_CORE_INTAKE_SECRET"),
                         os.environ.get("ZEN_CHAT_DISPATCH_TOKEN"),
                         enabled=enabled)
    except Exception:
        print("ZEN chat resume: unavailable")
        return 1
    print("ZEN chat resume: " + status)
    return 0 if status in ("idle", "already_recorded", "preflight_passed", "dispatch_accepted") else 1


if __name__ == "__main__":
    raise SystemExit(main())
