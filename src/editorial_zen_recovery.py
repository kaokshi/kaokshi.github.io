"""Conservative recovery decisions for the existing durable executor. No paid transport."""
import json
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from .editorial_cinema import CREATOR_RECOVERY_ARTICLE, CREATOR_STUDIO_GALLERY
from .editorial_zen_core import CoreBlocked

AUTO_RETRY = {"cloud_ledger_busy", "cloud_storage_unavailable", "control_unavailable", "cloud_storage_busy",
              "cloud_storage_rate_limited"}
MAX_RETRIES = 2
COOLDOWN_MS = 15 * 60 * 1000

# Only explicit, known temporary failures are eligible. Unknown errors, rights,
# quality gates, and ambiguous billing never become automatic retries.
TRANSIENT = {"cloud_ledger_busy", "cloud_storage_unavailable", "control_unavailable",
             "daily_budget_exhausted", "rolling_budget_exhausted", "routerai_balance_insufficient",
             "human_stage_approval_required", "control_blocked", "control_mode_revision_changed",
             "cloud_storage_rate_limited"}


def cinema_duplicate_recovery(article, stage, reason):
    return (stage == "images" and article.split("/")[1:2] == ["cinema"]
            and reason in {"image_duplicate", "image_semantically_near_duplicate"})

def cinema_scoped_release_reason(article, stage, reason):
    """Owner-confirmed replay of a cinema image blocker, never a QA pass."""
    return (stage == "images" and article.split("/")[1:2] == ["cinema"]
            and (reason in {"image_semantic_review_rejected", "editorial_json_invalid",
                            "routerai_length_retry_exhausted", "routerai_http_429"}
                 or (article == CREATOR_RECOVERY_ARTICLE and reason == "cinema_gallery_recovery_invalid")
                 or cinema_duplicate_recovery(article, stage, reason)))


def archived_photo_release_reason(plan, article, stage, reason):
    return (plan.get("lengthPolicy", "v1") == "v1" and stage == "images"
            and article.split("/")[1:2] in (["science"], ["legends"])
            and (reason in {"verified_photo_unavailable", "verified_replacement_photo_unavailable",
                            "image_semantic_review_rejected", "image_duplicate",
                            "diagram_template_or_evidence_unavailable", "image_local_check_failed"}
                 or (reason == "science_image_repair_plan_invalid" and article.split("/")[1:2] == ["science"])
                 # The deployed NPS close-up reached an unregistered operation before reservation.
                 or (reason == "unknown_routerai_operation"
                     and article == "agent:733d32d2-8818-4686-bf8c-69ff8e62172d/science/1")))


# A whole-set visual review can be refused in two ways: the plain review and
# the ordered one. Both mean every individual image passed its own check, so
# neither is a reason to abandon the accepted image set.
SCIENCE_VISUAL_REVIEW_REASONS = ("article_visual_review_rejected",
                                 "article_ordered_visual_review_rejected")


def archived_science_visual_release_reason(plan, article, stage, reason):
    return (plan.get("lengthPolicy", "v1") == "v1" and stage == "qa"
            and article.split("/")[1:2] == ["science"]
            and reason in SCIENCE_VISUAL_REVIEW_REASONS)


def release_archived_science_visual(core, article, *, store=None):
    """Owner-confirmed replay of completed legacy image sets, not new orders."""
    plan, stage = core.article_work(article)
    state = recovery_status(core, article)
    reason = state.get("reason")
    if (not archived_science_visual_release_reason(plan, article, stage, reason)
            or reason not in SCIENCE_VISUAL_REVIEW_REASONS
            or state.get("acceptedImageSlots") != list(range(7))):
        raise CoreBlocked("recovery_reason_not_releasable")
    return release_blocked_stage(core, article, "qa", reason, confirm=True, store=store)


def recovery_status(core, article):
    plan, stage = core.article_work(article)
    if stage is None:
        return {"status": "complete"}
    budget = core.budget(core.day())
    if core.unsettled_in(article.split("/")[1]) or budget["overrun"] or budget["rollingOverrun"]:
        return {"status": "blocked", "reason": "financial_reconciliation_required", "stage": stage}
    rows = core.check_stage(article, stage)
    result = json.loads(rows.get(stage, "{}"))
    slots = [r[0] for r in core.db.execute("SELECT slot FROM images WHERE article=? ORDER BY slot", (article,))]
    expected = 8 if 7 in slots or "slot_7" in result.get("checks", {}) else 7
    missing = [i for i in range(expected) if i not in slots]
    base = {"stage": stage, "modeRevision": plan["modeRevision"], "acceptedImageSlots": slots, "missingImageSlots": missing}
    if result.get("status") not in ("failed", "blocked"):
        return {**base, "status": "ready", "reason": None}
    reason = result.get("reason")
    if (reason not in TRANSIENT and reason not in OWNER_ONLY
            and not cinema_scoped_release_reason(article, stage, reason)
            and not archived_photo_release_reason(plan, article, stage, reason)
            and not archived_science_visual_release_reason(plan, article, stage, reason)):
        return {**base, "status": "blocked", "reason": reason or "unknown_failure_requires_review"}
    return {**base, "status": "recheck_required", "reason": reason}

def confirmed_retry(core, article, expected_stage, expected_revision, expected_reason):
    """Explicit retry only after the caller verified the blocker is resolved.
    Preserve all immutable results and spending; never reset operation IDs.
    """
    state = recovery_status(core, article)
    if (state.get("status") != "recheck_required" or state.get("stage") != expected_stage
            or state.get("modeRevision") != expected_revision or state.get("reason") != expected_reason):
        raise CoreBlocked("recovery_state_changed")
    # Do not erase diagnostic evidence or turn a failed stage into a passed stage.
    # A separate dispatch permit must be provided by the future execution host.
    return state

def retry_window(core, article, stage, reason, now):
    # A cinema duplicate is a recoverable candidate-selection failure, not
    # permission to accept the image. Allow one bounded checkpoint replay in
    # autonomous mode only; never reset paid operation IDs or QA.
    limit = MAX_RETRIES
    if cinema_duplicate_recovery(article, stage, reason):
        plan, pending = core.article_work(article)
        state = recovery_status(core, article)
        budget = core.budget(core.day())
        if (plan["mode"] != "autonomous" or pending != stage
                or state.get("status") != "recheck_required" or state.get("reason") != reason
                or not state.get("acceptedImageSlots") or not state.get("missingImageSlots")
                or Decimal(budget["rollingRemainingRub"]) <= 0
                or Decimal(budget["mainRemainingRub"]) + Decimal(budget["reserveRemainingRub"]) <= 0):
            return False
        limit = 1
    elif reason not in AUTO_RETRY:
        # Budget, balance, other quality failures, rights and uncertain charges
        # remain outside automatic recovery.
        return False
    row = core.db.execute("SELECT count,last_at FROM recovery_attempts WHERE article=? AND stage=?", (article, stage)).fetchone()
    if row is not None:
        return row["count"] < limit and now - row["last_at"] >= COOLDOWN_MS
    previous = core.db.execute("SELECT result FROM stages WHERE article=? AND stage=?", (article, stage)).fetchone()
    blocked_at = json.loads(previous[0]).get("blockedAt") if previous else None
    return blocked_at is None or now - blocked_at >= COOLDOWN_MS

# Non-transient blockers whose cause is outside the article and that a re-run
# re-verifies before any reservation: a checkpoint fingerprint mismatch raises
# again before reserve_call, and a connection failure that may have charged is
# already held by the ledger (request_already_seen / unsettled_request). They are
# never retried automatically and need the same explicit owner release.
# qwen_text_or_source_qa_failed: after the 2026-11-29 fact-check change an owner may
# re-run the stage; saved model replies replay without a new paid request.
OWNER_ONLY = {"paid_checkpoint_input_changed", "routerai_connection_failed", "qwen_text_or_source_qa_failed",
              # Released after the 2026-11-29 catalogue and plan-check changes; no paid
              # request was made from these blocked states.
              "cinema_verified_stills_unavailable", "science_topic_without_verified_diagram_template",
              "image_plan_anchor_outside_section", "cinema_plan_missing_exact_identity_or_format",
              # A replayed close refused by the worker before the 2026-11-29 lane fix.
              "account_gate_unavailable", "image_plan_template_invalid",
              # Parallel commit race before the 2026-11-29 storage retry.
              "cloud_immutable_artifact_conflict", "editorial_field_invalid_anchor",
              "article_quality_or_layout_blocked", "editorial_json_invalid", "routerai_incomplete_chat_response",
              "image_correction_incompatible", "image_semantic_review_rejected", "cloud_http_500",
              # Recheck source/matcher availability only after explicit release.
              "photo_search_unavailable", "photo_matcher_unavailable",
              "image_plan_photo_unavailable", "cloud_http_403"}

# Quality-gate failures never become automatic retries (recovery_status keeps them
# blocked), but the owner may release them explicitly after fixing the cause,
# e.g. the missing Model A weights of 2026-11-29.
OWNER_FORCE_RELEASE = {"quality_gate_incomplete"}

# Reasons that stop the lane but have neither an automatic nor a claimable path.
# They require an explicit owner release after the blocker is verifiably gone.
OWNER_RELEASE = (TRANSIENT - AUTO_RETRY) | OWNER_ONLY

def release_blocked_stage(core, article, stage, reason, *, confirm=False, store=None):
    """Explicit owner release of a transient blocker that nothing else can clear.

    No provider call, no charge and no pass: the stage becomes unattempted again
    while every checkpoint, charge and accepted artifact is preserved.
    """
    if confirm is not True:
        raise CoreBlocked("explicit_release_confirmation_required")
    if (reason not in OWNER_RELEASE and reason not in OWNER_FORCE_RELEASE
            and not cinema_scoped_release_reason(article, stage, reason)):
        plan, _ = core.article_work(article)
        if (not archived_photo_release_reason(plan, article, stage, reason)
                and not archived_science_visual_release_reason(plan, article, stage, reason)):
            raise CoreBlocked("recovery_reason_not_releasable")
    if reason == "routerai_http_429":
        # Explicit owner release is limited to the exact gallery whose
        # uncertain charge was already retained in the ledger.
        operation = article + "/cinema-fresh-gallery-recovery"
        if not core.db.execute(
                "SELECT 1 FROM spend s JOIN bounded_uncertain_charges b ON b.request=s.id "
                "WHERE s.id=? AND s.article=? AND s.actual IS NULL", (operation, article)).fetchone():
            raise CoreBlocked("recovery_reason_not_releasable")
    if reason == "cinema_gallery_recovery_invalid" and not core.db.execute(
            "SELECT 1 FROM spend WHERE id=? AND actual IS NOT NULL",
            (article + "/" + CREATOR_STUDIO_GALLERY,)).fetchone():
        raise CoreBlocked("recovery_reason_not_releasable")
    state = recovery_status(core, article)
    expected = "blocked" if reason in OWNER_FORCE_RELEASE else "recheck_required"
    if (state.get("status") != expected or state.get("stage") != stage
            or state.get("reason") != reason):
        raise CoreBlocked("recovery_state_changed")
    if reason in SCIENCE_VISUAL_REVIEW_REASONS:
        from .editorial_science_replay import check_science_replay
        plan, _ = core.article_work(article)
        if not archived_science_visual_release_reason(plan, article, stage, reason) or state["acceptedImageSlots"] != list(range(7)):
            raise CoreBlocked("recovery_reason_not_releasable")
        check_science_replay(store, core, article, plan, reason)
    advisories = _budget_advisories(core, article, stage, reason)
    released = core.clear_blocked_stage(article, stage, reason)
    return {**released, "advisories": advisories}

def _budget_advisories(core, article, stage, reason):
    """Local evidence the blocker may still be present. Reported, never guessed away.

    A release stays permitted for every OWNER_RELEASE reason: budget, balance and
    control state can only be proven by the provider or the current day, and the
    executor rechecks balance, budget and control before any reservation or call.
    These codes tell the operator what to verify first.
    """
    found = []
    row = core.db.execute("SELECT result FROM stages WHERE article=? AND stage=?", (article, stage)).fetchone()
    blocked_at = json.loads(row[0]).get("blockedAt") if row else None
    zone = ZoneInfo(core.policy["timezone"])
    if reason == "daily_budget_exhausted":
        if type(blocked_at) is not int:
            found.append("release_evidence_missing")
        elif datetime.fromtimestamp(blocked_at / 1000, timezone.utc).astimezone(zone).date().isoformat() >= core.day():
            found.append("daily_budget_not_reset")
    elif reason == "rolling_budget_exhausted":
        if Decimal(core.budget(core.day())["rollingRemainingRub"]) <= 0:
            found.append("rolling_budget_not_available")
    return found

def claim_retry(core, article, stage, revision, reason, now):
    confirmed_retry(core, article, stage, revision, reason)
    with core.db:
        core.db.execute("BEGIN IMMEDIATE")
        if not retry_window(core, article, stage, reason, now):
            raise CoreBlocked("recovery_retry_not_due")
        core.db.execute("INSERT INTO recovery_attempts VALUES (?,?,1,?) ON CONFLICT(article,stage) DO UPDATE SET count=count+1,last_at=excluded.last_at", (article, stage, now))
