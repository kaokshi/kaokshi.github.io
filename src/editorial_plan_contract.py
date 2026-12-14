"""Bounded planning contract and recovery of already-paid Sonnet assignments.

No transport, article generation, or mutation of provider evidence.
"""
import hashlib
import json
from decimal import Decimal

from .editorial_routerai_receipts import verified_reply
from .editorial_zen_core import CoreBlocked

# Free-form instructions are not article length or identity fields.
ASSIGNMENT_MAX = 6000
LEGENDS_ASSIGNMENT_MAX = ASSIGNMENT_MAX
STYLE_MAX = 3000
SUBJECT_MAX = 600
BRIEF_MAX = 2400
FIX_MAX = 3000
LEGENDS_VISUAL_REASON = "editorial_field_invalid_style"
LEGENDS_PLAN_REASON = "editorial_field_invalid_assignment"


def checkpoint_record(raw, reason, *, kind=dict):
    def unique_fields(pairs):
        record = dict(pairs)
        if len(record) != len(pairs):
            raise ValueError("duplicate_field")
        return record

    try:
        record = json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, TypeError, RecursionError):
        raise CoreBlocked(reason) from None
    if not isinstance(record, kind):
        raise CoreBlocked(reason)
    return record


def request_artifact_names(*stages):
    # A partial restore may leave only a follow-up or a settlement receipt.
    # This is presence evidence, never authority to reconstruct a paid reply.
    return tuple(f"requests/{operation}{suffix}" for stage in stages
                 for operation in ((stage,) if stage.endswith("-length-retry") else (stage, stage + "-length-retry"))
                 for suffix in (".json", ".generation.json", ".claudy-before.json",
                                ".claudy-after.json", ".claudy-settlement.json"))


def has_request_marker(checkpoints, *stages):
    """A provider dispatch without a durable reply still freezes its inputs."""
    stages = stages or ("plan", "draft", "edit", "editorial_and_image_plan")
    names = request_artifact_names(*stages)
    if callable(getattr(type(checkpoints), "has_request_artifacts", None)):
        return checkpoints.has_request_artifacts(names)
    return any(checkpoints.read(name) is not None for name in names)


def _paid_routerai_answer(store, prefix, article, step, model):
    """Check the same reply and optional generation receipt before dispatch and atomic release."""
    key = prefix + "requests/" + step
    record = json.loads(store.read(key + ".json")[0])
    receipt = store.read(key + ".generation.json")[0]
    if not isinstance(record, dict) or not verified_reply(record, receipt, article + "/" + step, model,
                                                          record.get("fingerprint")):
        raise ValueError()
    return record["answer"]


def verify_paid_legends_plan(store, core, article):
    """Only reopen an oversized, otherwise valid, settled RouterAI plan.

    The exact existing answer must agree with the immutable plan artifact.
    The executor still recomputes its original request fingerprint on replay.
    """
    prefix = "articles/" + hashlib.sha256(article.encode()).hexdigest() + "/"
    try:
        job, stage = core.article_work(article)
        settings = job["editorialSettings"]
        model = settings["models"]["value"]["plan"]
        if (article.split("/")[1] != "legends" or stage != "plan"
                or model != "anthropic/claude-sonnet-5.5"
                or settings.get("providers", {}).get("plan", "routerai") != "routerai"):
            raise ValueError()
        answer = _paid_routerai_answer(store, prefix, article, "plan", model)
        saved = json.loads(store.read(prefix + "legends/qwen-plan.json")[0])
        choice = answer["choices"][0]
        raw = choice["message"]["content"].strip()
        plan = json.loads(raw.removeprefix("```json").removesuffix("```").strip())
        assignment = plan["assignment"]
        title = plan["title"]
        if (answer["model"] != model or choice["finish_reason"] != "stop"
                or saved["output"] != raw
                or saved["sha256"] != hashlib.sha256(raw.encode()).hexdigest()
                or not isinstance(title, str) or not 4 <= len(title.strip()) <= 180
                or not isinstance(assignment, str)
                or not 2200 < len(assignment.strip()) <= LEGENDS_ASSIGNMENT_MAX
                or plan.get("source_topic") != ""):
            raise ValueError()
        charge = core.db.execute("SELECT actual FROM spend WHERE id=? AND article=? AND stage='plan'",
                                 (article + "/plan", article)).fetchone()
        if (charge is None or charge[0] is None
                or Decimal(charge[0]) != Decimal(str(answer["usage"]["cost"]))):
            raise ValueError()
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise CoreBlocked("saved_legends_plan_not_verified") from None


def release_paid_legends_plan(store, core, article):
    verify_paid_legends_plan(store, core, article)
    # No pass, no charge, no new operation ID. The normal pipeline must still
    # validate the original plan, all editorial rules and every later stage.
    return core.clear_blocked_stage(article, "plan", LEGENDS_PLAN_REASON)


def release_paid_legends_visual(store, core, article):
    """Reopen only a settled original visual audit rejected for the old style cap.

    Preserve the saved audit, exact provider response, costs and all completed
    stages. The executor checks the original request fingerprint and runs every
    normal semantic, anchor, image-count and quality check on replay.
    """
    prefix = "articles/" + hashlib.sha256(article.encode()).hexdigest() + "/"
    operation = "editorial_and_image_plan"
    try:
        job, stage = core.article_work(article)
        settings = job["editorialSettings"]
        model = settings["models"]["value"]["visual_plan"]
        if (article.split("/")[1] != "legends" or stage != "visual_plan"
                or model != "anthropic/claude-sonnet-5.5"
                or settings.get("providers", {}).get("visual_plan", "routerai") != "routerai"):
            raise ValueError()
        answer = _paid_routerai_answer(store, prefix, article, operation, model)
        saved = json.loads(store.read(prefix + "legends/qwen-visual-plan.json")[0])
        choice = answer["choices"][0]
        raw = choice["message"]["content"].strip()
        audit = json.loads(raw.removeprefix("```json").removesuffix("```").strip())
        style = audit["style"]
        if (answer["model"] != model or choice["finish_reason"] != "stop"
                or audit != saved or audit["issues"] != [] or audit["claims"] != []
                or not isinstance(style, str) or not 950 < len(style.strip()) <= STYLE_MAX
                or not isinstance(audit["images"], list) or len(audit["images"]) != 7
                or any(not isinstance(row, dict) for row in audit["images"])):
            raise ValueError()
        charge = core.db.execute("SELECT actual FROM spend WHERE id=? AND article=? AND stage='visual_plan'",
                                 (article + "/" + operation, article)).fetchone()
        if (charge is None or charge[0] is None
                or Decimal(charge[0]) != Decimal(str(answer["usage"]["cost"]))):
            raise ValueError()
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise CoreBlocked("saved_legends_visual_not_verified") from None
    return core.clear_blocked_stage(article, "visual_plan", LEGENDS_VISUAL_REASON)
