"""Offline selection of one complete revised science draft, never authorisation.

This module is deliberately not imported by the normal runner. The caller must
independently pin historical evidence and a read-only snapshot. An archived
partial answer stays a financial receipt, not the current text.
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re

from . import editorial_review as review
from . import editorial_zen_pair_next_review as next_review
from .editorial_length import length_policy
from .editorial_manifest import SCHEMA
from .editorial_memory import digest
from .editorial_routerai_receipts import decode_evidence, recorded_cost, verified_reply
from .editorial_routerai_two_articles import json_bytes
from .editorial_rss_preflight import preflight
from .editorial_zen_core import CoreBlocked, amount
from .editorial_zen_pair_draft_preflight import _check_reply
from .editorial_zen_parallel import plan_hash, require


STAGE = next_review.REVISION
HISTORY = ("plan", "draft")
SUFFIXES = (".json", ".generation.json")
ERROR = "science_revision_evidence_unverified"


def _require(ok):
    require(ok, ERROR)


def _sha(value, length=64):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{%d}" % length, value) is not None


def _visible(records, windows, pin):
    context = next_review._clips(records, windows, pin)
    pages = [{**row, "text": " … ".join(row["text"][a:b].strip() for a, b in spans)}
             for row, spans in zip(records, windows)]
    return context, json_bytes(pages)


@dataclass(frozen=True, repr=False)
class VerifiedDraft:
    article: str
    old_scope: str
    evidence_sha: str
    text: str
    records: bytes
    executable = False
    publication_authorized = False


def archived_scope(article, snapshot, previous_request, old_records):
    """Fingerprint of already verified historical bytes; this grants nothing."""
    _require(re.fullmatch(r"agent:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}/science/1", article)
             and type(snapshot) is next_review.Snapshot and not snapshot.executable
             and _sha(snapshot.ledger, 40) and _sha(snapshot.archived_evidence_sha)
             and _sha(snapshot.science_review.evidence_sha256) and _sha(snapshot.science_review.request_sha256)
             and type(previous_request) is bytes and 0 < len(previous_request) <= 2_000_000
             and type(old_records) is dict and set(old_records) == {s+t for s in HISTORY for t in SUFFIXES}
             and all(type(v) is bytes and 0 < len(v) <= 350_000 for v in old_records.values()))
    return plan_hash(["science-archive-link-v1", article, snapshot.ledger, snapshot.archived_evidence_sha,
                      snapshot.science_review.evidence_sha256, snapshot.science_review.request_sha256,
                      digest(previous_request), {k: digest(v) for k, v in old_records.items()}])


def select_draft(core, article, *, snapshot, expected_scope, previous_request, comparison,
                 expected_comparison, body, records, windows, source_pin, replies, expected_new_receipts):
    """Read three paid replies and their closed ledger rows, without a write."""
    try:
        frozen = {k: replies[k] for k in (s+t for s in HISTORY for t in SUFFIXES)}
        _require(type(replies) is dict and set(replies) == set(frozen) | {STAGE + t for t in SUFFIXES}
                 and all(type(v) is bytes and 0 < len(v) <= 350_000 for v in replies.values()))
        _require(archived_scope(article, snapshot, previous_request, frozen) == expected_scope)
        context, view = _visible(records, windows, source_pin)
        _require(type(comparison) is next_review.Comparison and not comparison.executable
                 and all(type(x) is int for x in (comparison.max_tokens, comparison.cap_kop, comparison.units))
                 and (comparison.channel, comparison.suffix, comparison.max_tokens, comparison.cap_kop)
                 == next_review.ONLY[1] and 256 < comparison.units < 1_000_000 and _sha(comparison.evidence_sha))
        _require(type(body) is bytes and 0 < len(body) <= 2_000_000 and digest(body) == comparison.request_sha
                 and plan_hash([comparison.request_sha, comparison.evidence_sha, source_pin, digest(view)])
                 == expected_comparison)
        new_prompt = decode_evidence(body)["body"]["messages"][1]["content"]
        old_prompt = decode_evidence(previous_request)["body"]["messages"][1]["content"]
        _require(body == next_review._body(new_prompt, comparison.max_tokens, "low")
                 and new_prompt.count(context) == 1 and "coral_bleach.html" not in new_prompt
                 and "\n" + context not in old_prompt
                 and previous_request == next_review._body(old_prompt, 3600, "low")
                 and digest(next_review._body(old_prompt, 7200, "low")) == snapshot.science_review.request_sha256
                 and len({digest(previous_request), comparison.request_sha,
                          snapshot.science_review.request_sha256}) == 3)
        _require(len((next_review.SYSTEM + new_prompt).encode()) + 256 == comparison.units)

        plan, _ = core.article_work(article)
        models = plan["editorialSettings"]["models"]["value"]
        _require(plan["mode"] == "autonomous" and plan["lengthPolicy"] == "v3"
                 and models["draft"] == next_review.MODEL and plan["editorialSettings"]["reasoning"]["draft"] == "low")
        old_day, _, old_plan, first = _check_reply(core, article, "plan", models["plan"], frozen)
        day, prior_request, partial, second = _check_reply(core, article, "draft", models["draft"], frozen)
        _require(old_day == day and digest(previous_request) == prior_request and first != second)
        _require(old_plan["finish_reason"] == "stop" and partial["finish_reason"] == "length"
                 and partial["message"]["content"].strip())
        # No previously unknown derivative can masquerade as this single revision.
        _require({r[0] for r in core.db.execute("SELECT id FROM spend WHERE article=? AND id GLOB ?",
                                               (article, article + "/draft*"))}
                 == {article + "/draft", article + "/" + STAGE})
        op = article + "/" + STAGE
        spend = core.checked_spend(op)
        raw, generation = replies[STAGE + ".json"], replies[STAGE + ".generation.json"]
        _require(plan_hash([comparison.request_sha, digest(raw), digest(generation)]) == expected_new_receipts)
        saved, gen = decode_evidence(raw), decode_evidence(generation)
        _require(saved["schema"] == "zen-core/routerai-reply-v1"
                 and verified_reply(saved, generation, op, models["draft"], comparison.request_sha)
                 and gen["generationId"] not in (first, second))
        _require(spend and spend["article"] == article and spend["stage"] == "draft"
                 and spend["reason"] == "new_article" and spend["slot"] is None
                 and date.fromisoformat(day) <= date.fromisoformat(spend["day"]) <= date.fromisoformat(core.day())
                 and spend["actual"] is not None and not amount(spend["reserve"]))
        answer = saved["answer"]
        actual = amount(recorded_cost(raw, answer["usage"]))
        _require(0 < actual == amount(spend["actual"]) == amount(spend["main"]) <= Decimal(comparison.cap_kop)/100)
        _require(len(answer["choices"]) == 1 and answer["choices"][0]["finish_reason"] == "stop"
                 and not answer["choices"][0]["message"].get("refusal"))
        text = answer["choices"][0]["message"]["content"].strip()
        with length_policy("v3"):
            article_body = review.parse_article(text)
            _require(type(text) is str and text != partial["message"]["content"].strip()
                     and len(article_body["sections"]) == 6 and not review.structural_checks(article_body, [])["issues"]
                     and not review.working_heading_issues(article_body))
        seal = plan_hash(["science-current-draft-v1", expected_scope, expected_comparison,
                          expected_new_receipts, digest(text), digest(view), str(actual)])
        return VerifiedDraft(article, expected_scope, seal, text, view)
    except CoreBlocked:
        raise
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise CoreBlocked(ERROR) from None


def verify_quality(proof, *, expected_draft, expected_review, checker, edited, text_review, report, audit):
    """Bind the selected later edit and semantic QA without creating a result."""
    try:
        _require(type(proof) is VerifiedDraft and proof.executable is False
                 and proof.evidence_sha == expected_draft
                 and type(edited) is str and type(text_review) is bytes and type(report) is bytes and type(audit) is bytes)
        x, y, verdict = map(decode_evidence, (text_review, report, audit))
        _require(plan_hash([expected_draft, checker, digest(edited), digest(text_review), digest(report), digest(audit)])
                 == expected_review)
        content = review.parse_article(edited)
        visible = review.canonical(content)
        with length_policy("v3"):
            structural = review.structural_checks(content, [])
        _require(len(content["sections"]) == 6 and not structural["issues"] and not review.working_heading_issues(content)
                 and x["chars_without_spaces"] == y["chars_without_spaces"] == structural["chars_without_spaces"])
        _require(x["edited_from_sha256"] == digest(proof.text) and x["text_sha256"] == digest(edited)
                 and y["source_markdown_sha256"] == digest(edited) and y["text_sha256"] == digest(visible)
                 and y["article"] == content and verdict["issues"] == x["issues"] == y["issues"] == []
                 and x["fact_issues"] == x["editorial_issues"] == y["editorial"]["issues"] == []
                 and y["editorial"]["status"] == y["facts"]["status"] == "completed"
                 and y["grammar"]["status"] == y["model_a"]["status"] == "completed")
        pages = decode_evidence(proof.records)
        checked, findings = review.fact_evidence_for_version(checker, visible, verdict, pages)
        _require(checked and not findings and checked == x["fact_evidence"] == y["facts"]["evidence"]
                 and y["facts"]["issues"] == [])
        return digest(visible)
    except CoreBlocked:
        raise
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise CoreBlocked("science_revision_quality_unverified") from None


@dataclass(frozen=True)
class VerifiedWord:
    sha256: str
    executable = False
    publication_authorized = False


def verify_word(core, proof, *, selection, expected_manifest, manifest, word, rows, images, **review_pins):
    """Additional integrity check, never a substitute for the ordinary receipts.

    The scheduler still needs a scoped extension for the paid derivative in
    the existing package-receipt list. This does not enable that extension.
    """
    try:
        # Never pass a proof carried over from a changed ledger or a missing
        # receipt. Revalidate it inside the same read snapshot as Word's seal.
        _require(type(proof) is VerifiedDraft and type(selection) is dict
                 and select_draft(core, proof.article, **selection) == proof)
        visible = verify_quality(proof, **review_pins)
        _require(core.article_work(proof.article)[1] is None)
        _require(type(manifest) is bytes and digest(manifest) == expected_manifest)
        meta = decode_evidence(manifest)
        _require(meta["schema"] == SCHEMA and meta["article"] == proof.article
                 and type(meta["images"]) is int and meta["images"] == len(rows) == len(images) == 7
                 and meta["publication_authorized"] is False and type(word) is bytes
                 and meta["sha256"] == digest(word) and _sha(meta["title_sha256"])
                 and meta["text_sha256"] == visible
                 and meta["chars_without_spaces"] == decode_evidence(review_pins["text_review"])["chars_without_spaces"]
                 and meta["source_markdown_sha256"] == digest(review_pins["edited"])
                 and meta["text_qa_sha256"] == digest(review_pins["text_review"])
                 and meta["quality_sha256"] == digest(review_pins["report"]))
        _require(decode_evidence(review_pins["report"])["contact_sheet"]["reviewed_set_matches"] is True)
        with length_policy("v3"):
            verified = preflight(proof.article, word, review_pins["report"], rows, images,
                                 title_sha256=meta["title_sha256"])
        _require(verified["text_sha256"] == visible)
        return VerifiedWord(meta["sha256"])
    except CoreBlocked:
        raise
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise CoreBlocked("science_revision_word_unverified") from None
