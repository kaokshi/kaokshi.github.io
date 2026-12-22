"""Read-only admission for replay of v1 science contact sheets.

A saved rejection is not a new job. No network/model calls, reservations,
image replacement, QA pass or publication may be performed by this module.
"""
from hashlib import sha256
from .editorial_zen_cloud import StorageUnavailable
from .editorial_zen_core import CoreBlocked, amount, validate_editorial_settings
from .editorial_routerai import MODELS
from .editorial_routerai_receipts import decode_evidence, recorded_cost, verified_reply

PLAIN = "article_visual_review"
ORDERED = "science-ordered-visual-review"
INVALID = "science_visual_saved_evidence_unverified"
REPAIR = "science_visual_assets_require_revision"


def _need(value):
    if not value:
        raise CoreBlocked(INVALID)


def _cached(store, core, article, step, model):
    # These are legacy, fully settled, single-response runs. Anything outside
    # that bounded contract (including a length retry) requires reconciliation,
    # never a guessed replay or a self-issued second charge.
    prefix = "articles/" + sha256(article.encode()).hexdigest() + "/requests/" + step
    name = article + "/" + step
    charge = core.db.execute("SELECT article,stage,actual FROM spend WHERE id=?", (name,)).fetchone()
    raw, _ = store.read(prefix + ".json")
    receipt, _ = store.read(prefix + ".generation.json")
    for suffix in ("-length-retry.json", "-length-retry.generation.json"):
        _need(store.read(prefix + suffix)[0] is None)
    _need(core.db.execute("SELECT 1 FROM spend WHERE id=?", (name + "-length-retry",)).fetchone() is None)
    if raw is None and receipt is None and charge is None:
        return None
    _need(isinstance(raw, bytes) and 0 < len(raw) <= 128000
          and isinstance(receipt, bytes) and 0 < len(receipt) <= 8192
          and charge is not None and charge[0] == article and charge[1] == "qa" and charge[2] is not None)
    record = decode_evidence(raw)
    _need(isinstance(record, dict))
    _need(verified_reply(record, receipt, name, model, record.get("fingerprint")))
    answer, header = record["answer"], decode_evidence(receipt)
    _need(answer.get("id") == header["generationId"] and answer.get("model") == model
          and amount(recorded_cost(raw, answer["usage"])) == amount(charge[2]))
    choices = answer.get("choices")
    _need(isinstance(choices, list) and len(choices) == 1 and choices[0]["finish_reason"] == "stop")
    message = choices[0]["message"]
    _need(isinstance(message, dict) and message.get("refusal") is None and isinstance(message.get("content"), str))
    body = message["content"].strip().removeprefix("```json").removesuffix("```").strip()
    verdict = decode_evidence(body)
    _need(isinstance(verdict, dict) and type(verdict.get("passed")) is bool
          and type(verdict.get("best_cover_slot")) is int and 0 <= verdict["best_cover_slot"] < 7
          and isinstance(verdict.get("issues"), list) and all(isinstance(s, str) and s.strip() for s in verdict["issues"]))
    return verdict


def check_science_replay(store, core, article, plan, reason):
    """Only reopen an immutable first refusal when an unseen second opinion exists as a route.

    This mirrors the executor's actual v1 eligibility, not permission to spend.
    The executor still validates reconstructed fingerprints, limits and holds.
    """
    _need(store is not None)
    try:
        if "editorialSettings" in plan:
            spec = validate_editorial_settings(plan["editorialSettings"])
            models, providers = spec["models"]["value"], spec.get("providers", {})
            brain, reviewer, visual = models["plan"], models["draft"], models["visual_plan"]
            _need(all(providers.get(role, "routerai") == "routerai" for role in ("plan", "draft", "visual_plan")))
        else:
            brain, reviewer = MODELS["brain"], MODELS["draft"]
            visual = MODELS.get("visual_plan", brain)
        primary = _cached(store, core, article, PLAIN, brain)
        _need(primary is not None and primary["passed"] is False)
        # A non-zero cover from the first review never enters the ordered review
        # branch of the legacy executor. Replaying that exact input cannot fix it.
        if reason == "article_visual_review_rejected" and primary["best_cover_slot"] != 0:
            raise CoreBlocked(REPAIR)
        _need(primary["best_cover_slot"] == 0)
        if not reviewer.startswith(("anthropic/claude-", "google/gemini-")) or reviewer == visual:
            raise CoreBlocked(REPAIR)
        ordered = _cached(store, core, article, ORDERED, reviewer)
        if ordered is None:
            _need(reason == "article_visual_review_rejected")
            return
        _need(reason == "article_ordered_visual_review_rejected")
        if ordered["passed"] is False:
            raise CoreBlocked(REPAIR)
        # A discrepancy between paid evidence and the ledger is not permission.
        raise CoreBlocked(INVALID)
    except StorageUnavailable:
        # Temporary storage trouble is not evidence that editorial repair is needed.
        raise
    except CoreBlocked as exc:
        if str(exc) in (REPAIR, INVALID):
            raise
        raise CoreBlocked(INVALID) from None
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise CoreBlocked(INVALID) from None
