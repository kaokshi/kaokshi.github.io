"""Bounded planning contract and recovery of already-paid Sonnet assignments.

No transport, article generation, or mutation of provider evidence.
"""
import hashlib
import json
import re
from decimal import Decimal
from .editorial_zen_core import CoreBlocked

LEGENDS_ASSIGNMENT_MAX = 3000
LEGENDS_PLAN_REASON = "editorial_field_invalid_assignment"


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
        paid = json.loads(store.read(prefix + "requests/plan.json")[0])
        saved = json.loads(store.read(prefix + "legends/qwen-plan.json")[0])
        answer = paid["answer"]
        choice = answer["choices"][0]
        raw = choice["message"]["content"].strip()
        plan = json.loads(raw.removeprefix("```json").removesuffix("```").strip())
        assignment = plan["assignment"]
        title = plan["title"]
        if (not re.fullmatch(r"[a-f0-9]{64}", paid["fingerprint"])
                or answer["model"] != model or choice["finish_reason"] != "stop"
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
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
        raise CoreBlocked("saved_legends_plan_not_verified") from None


def release_paid_legends_plan(store, core, article):
    verify_paid_legends_plan(store, core, article)
    # No pass, no charge, no new operation ID. The normal pipeline must still
    # validate the original plan, all editorial rules and every later stage.
    return core.clear_blocked_stage(article, "plan", LEGENDS_PLAN_REASON)
