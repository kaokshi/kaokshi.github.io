"""Read-only review of one truncated science draft. Never an execution grant.

Supply the complete private requests inventory and evidence from one revision,
the archived pair approval and the prompt rebuilt from the pinned inputs.
No client, scheduler, unblock, automatic retry, key or live account access.
"""
from dataclasses import dataclass, field
from decimal import Decimal
import re

from .editorial_memory import digest
from .editorial_review import distinct_science_bodies, source_context
from .editorial_routerai_receipts import decode_evidence, recorded_cost, verified_reply
from .editorial_routerai_two_articles import chat_payload, json_bytes
from .editorial_zen_core import CoreBlocked, amount, validate_editorial_settings
from .editorial_zen_pair_guard import CHANNELS, STEPS
from .editorial_zen_parallel import plan_hash, require


@dataclass(frozen=True)
class DraftReview:
    evidence_sha256: str = field(repr=False)
    request_sha256: str = field(repr=False)
    reason = "batch_draft_retry_authorization_required"
    operation = "draft-length-retry"
    executable = False


def _check(ok):
    require(ok, "batch_draft_evidence_unverified")


def _check_reply(core, article, step, model, records):
    op = article + "/" + step
    payment = core.checked_spend(op)
    _check(payment and payment["stage"] == step and payment["article"] == article
           and payment["reason"] == "new_article" and payment["slot"] is None
           and payment["actual"] is not None and not amount(payment["reserve"]))
    raw, receipt = records[step + ".json"], records[step + ".generation.json"]
    record = decode_evidence(raw)
    _check(record["schema"] == "zen-core/routerai-reply-v1"
           and verified_reply(record, receipt, op, model, record["fingerprint"]))
    answer = record["answer"]
    _check(0 < amount(recorded_cost(raw, answer["usage"])) == amount(payment["actual"]) == amount(payment["main"])
           and len(answer["choices"]) == 1 and not answer["choices"][0]["message"].get("refusal"))
    return payment["day"], record["fingerprint"], answer["choices"][0], decode_evidence(receipt)["generationId"]


def review_draft(core, job, *, cap_kop, approval, requests, saved_plan, sources, report, prompt):
    """Match the original request, return only opaque pins and an explicit STOP.

    The old ceiling verifies historical scope only. A future host still needs
    a fresh owner decision, balance/hold verification and an atomic one-use
    claim for the new request. No result from this function authorizes it.
    """
    try:
        _check(re.fullmatch(r"agent:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", job)
               and type(cap_kop) is int and 0 < cap_kop <= 1_000_000 and type(approval) is bytes)
        article = job + "/science/1"
        plan, stage = core.article_work(article)
        _check(stage == "draft" and plan["mode"] == "autonomous" and plan["modeRevision"] > 0
               and plan["lengthPolicy"] == "v3" and plan["day"] is None and plan["releaseAt"] is None
               and plan["items"] == [{"channel": ch, "count": 1} for ch in CHANNELS]
               and not core.outstanding_charge_bound())
        stages = core.check_stage(article, stage)
        held = decode_evidence(stages[stage])
        _check(set(stages) == {"plan", "draft"} and decode_evidence(stages["plan"])["status"] == "passed"
               and held["status"] == "blocked" and held["reason"] == "batch_step_not_approved")
        _check(type(requests) is dict and set(requests) == {
            step + suffix for step in ("plan", "draft") for suffix in (".json", ".generation.json")})
        _check(all(type(raw) is bytes and raw for raw in (*requests.values(), saved_plan, sources, report)))
        _check(core.db.execute("SELECT COUNT(*) FROM spend WHERE article=? OR id GLOB ?",
                               (article, article + "/*")).fetchone()[0] == 2)
        settings = validate_editorial_settings(plan["editorialSettings"])
        _check("providers" not in settings)
        models = settings["models"]["value"]
        day, _, first, plan_id = _check_reply(core, article, "plan", models["plan"], requests)
        draft_day, sent, draft, draft_id = _check_reply(core, article, "draft", models["draft"], requests)
        old_scope = [(job + "/" + ch + "/1", plan_hash(plan), sorted(STEPS)) for ch in CHANNELS]
        _check(approval == plan_hash(["private-batch-v1", day, str(Decimal(cap_kop) / 100), old_scope]).encode()
               and day == draft_day and plan_id != draft_id and DraftReview.operation not in STEPS)
        output = first["message"]["content"].strip()
        partial = draft["message"]["content"]
        _check(first["finish_reason"] == "stop" and draft["finish_reason"] == "length"
               and type(partial) is str and partial.strip() and output
               and decode_evidence(saved_plan) == {"output": output, "sha256": digest(output)})
        rows = decode_evidence(sources)
        _check(type(rows) is list and report == sources and distinct_science_bodies(rows)
               and all(row["status"] == "accessible" for row in rows) and type(prompt) is str
               and source_context(rows) in prompt)

        def fingerprint(limit):
            body = {"model": models["draft"], **chat_payload(prompt, limit, settings["reasoning"]["draft"])}
            return digest(json_bytes({"path": "/chat/completions", "body": body}))

        _check(fingerprint(3600) == sent)
        evidence = plan_hash([approval.decode(), stages, digest(saved_plan), digest(sources),
                              {name: digest(raw) for name, raw in requests.items()}])
        return DraftReview(evidence, fingerprint(7200))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise CoreBlocked("batch_draft_evidence_unverified") from None
