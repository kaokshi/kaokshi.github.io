"""Bounded Seedream reservations and scoped recovery of a recorded response.

No inference transport; no waiver, retry of the paid operation or QA approval.
"""
import base64
import hashlib
import json
import re
from decimal import Decimal
from .editorial_zen_core import CoreBlocked, amount

MODEL = "bytedance-seed/seedream-5-0-flash"
REASON = "actual_exceeds_reservation"
MARGIN = Decimal("1.5")


def image_bound(price, prompt, prompt_price=0):
    # The per-image catalogue quote excludes variable prompt-token charges.
    # UTF-8 bytes conservatively bound text tokens; the 50% buffer covers
    # quote drift/rounding, not an increase to the owner-approved daily budget.
    return amount(price) * MARGIN + (len(prompt.encode("utf-8")) + 256) * amount(prompt_price)


def reconcile_saved_image(store, core, scope, hold):
    """Simulate or commit one exact overrun, then reopen its blocked image stage.

    Call only on a disposable/preflight ledger or inside a revision-bound CAS.
    Requires an immutable successful provider response, matching generation ID
    receipt and already saved original bytes. Other pending charges fail closed.
    """
    pending = core.db.execute(
        "SELECT * FROM spend WHERE actual IS NULL AND id NOT IN "
        "(SELECT request FROM bounded_uncertain_charges)").fetchall()
    if len(pending) != 1:
        raise CoreBlocked("seedream_recovery_pending_scope_invalid")
    row = pending[0]
    article, operation = row["article"], row["id"]
    job_id = article.split("/", 1)[0]
    if (article not in scope or article.split("/")[1:2] != ["legends"]
            or row["stage"] != "images" or row["reason"] not in ("missing_image", "image_correction")
            or not isinstance(hold, dict) or hold.get("id") != job_id
            or hold.get("operation") != operation):
        raise CoreBlocked("seedream_recovery_pending_scope_invalid")
    step = operation.removeprefix(article + "/")
    match = re.fullmatch(r"image-(0[0-7])-attempt-[1-5]", step)
    if not match or int(match[1]) != row["slot"]:
        raise CoreBlocked("seedream_recovery_pending_scope_invalid")
    plan, stage = core.article_work(article)
    if (stage != "images" or plan.get("mode") != "autonomous"
            or plan.get("editorialSettings", {}).get("models", {}).get("value", {}).get("images") != MODEL):
        raise CoreBlocked("seedream_recovery_pending_scope_invalid")
    result = json.loads(core.check_stage(article, "images").get("images", "{}"))
    if result.get("status") != "blocked" or result.get("reason") != REASON:
        raise CoreBlocked("seedream_recovery_pending_scope_invalid")
    prefix = "articles/" + hashlib.sha256(article.encode()).hexdigest() + "/"
    try:
        raw = store.read(prefix + "requests/" + step + ".json")[0]
        record = json.loads(raw)
        generation = json.loads(store.read(prefix + "requests/" + step + ".generation.json")[0])
        answer = record["answer"]
        actual = amount(answer["usage"]["cost"])
        fingerprint = record["fingerprint"]
        image = answer["data"]
        if (not re.fullmatch(r"[a-f0-9]{64}", fingerprint)
                or generation["schema"] != "zen-core/provider-generation-v1"
                or generation["operation"] != operation or generation["model"] != MODEL
                or generation["fingerprint"] != fingerprint
                or not re.fullmatch(r"rai-[A-Za-z0-9_-]{1,180}", generation["generationId"])
                or len(image) != 1
                or actual <= amount(row["main"]) + amount(row["reserve"])):
            raise ValueError()
        asset = base64.b64decode(image[0]["b64_json"], validate=True)
        if not asset or asset != store.read(prefix + "legends/attempts/" + step + ".jpeg")[0]:
            raise ValueError()
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        raise CoreBlocked("seedream_recovery_evidence_invalid") from None
    # The actual paid charge is already incurred. Book it, never expand reserve.
    core.reconcile(operation, actual, hashlib.sha256(raw).hexdigest())
    core.clear_blocked_stage(article, "images", REASON)
    for day in {row["day"], core.day()}:
        budget = core.budget(day)
        if budget["overrun"] or budget["rollingOverrun"]:
            raise CoreBlocked("resume_budget_blocked")
    return {"operation": operation, "article": article, "actualRub": str(actual),
            "reservedRub": str(amount(row["main"]) + amount(row["reserve"]))}
