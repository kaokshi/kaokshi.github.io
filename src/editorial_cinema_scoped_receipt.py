"""Private, read-only cinema adapter for a separately authorized scoped revision.

No role, transport call, approval, budget reservation, ledger mutation, stage pass,
or publication exists here. A caller must acquire the common owner capability and
the real metered receipt. A local candidate or a hash is not permission to run.
"""
from dataclasses import dataclass
from decimal import Decimal

from . import editorial_cinema_intro_contract as intro
from .editorial_length import length_policy
from .editorial_memory import digest
from .editorial_review import CINEMA_WRITER_EXCERPT, WRITER_SOURCES
from .editorial_routerai import WRITE_MODELS, UnsafeToTest
from .editorial_routerai_receipts import SCHEMA, decode_evidence, recorded_cost, verified_reply
from .editorial_routerai_two_articles import chat_payload, check_text, json_bytes, object_response
from .editorial_subscription import approved_url, split_cta
from .editorial_zen_core import CoreBlocked, amount
from .editorial_zen_cloud import blob_sha

# Opaque digests of the approved scope and sorted private source manifest. No
# job ID, individual Git blobs, title, source URLs, draft or raw QA in public.
import json
import re
MODEL = 'deepseek/deepseek-v4-pro-0813'
TARGET = '2624141cca3b12e6557d168b5ab22c26ec9c31de06fc130a12c02e1275e9f159'
LOCK = '1ab804cfea558f704c8e519827ed77157ad0907ceccf79da19296709c15cbe6b'
PRIOR_MODELS = frozenset({'anthropic/claude-sonnet-5.5', 'google/gemini-3.5-flash'})
INPUTS = ('cinema/claude-draft.md', 'cinema/deepseek-edited.md', 'inputs/history.json',
          'inputs/cinema-evidence.json', 'cinema/qwen-plan.json')


def manifest_lock(mapping):
    return digest(json.dumps(mapping,sort_keys=True,separators=(',',':')))


@dataclass(frozen=True)
class ReviewCandidate:
    # Private bytes for re-entry to FULL original QA after a verified receipt.
    # This type neither authorizes persistence nor denotes publication readiness.
    source: bytes
    parent_sha256: str
    receipt_sha256: str
    generation_sha256: str
    output_sha256: str
    actual_rub: Decimal


def _inputs(read_at, basis, model):
    if (digest(basis.article) != TARGET or basis.operation != basis.article + '/scoped-text-revision-v1' or basis.variant != "cinema-intro"
            or (basis.stage, basis.blocked_reason) != ("edit", "edited_text_structural_check_failed")
            or {basis.original_author_model, basis.original_editor_model} != PRIOR_MODELS
            or model != MODEL or model not in WRITE_MODELS["/chat/completions"] or model in PRIOR_MODELS):
        raise CoreBlocked("cinema_scoped_revision_scope_invalid")
    # Match the shared prepare_basis() read_at(commit, path) signature; also
    # compare the provider's source snapshots to that evidence, independently.
    prefix = "articles/" + digest(basis.article) + "/"
    if not re.fullmatch('[a-f0-9]{64}',basis.report_sha256):raise CoreBlocked('cinema_scoped_revision_pin_changed')
    qa_path='reports/'+basis.report_sha256+'/cinema/text-structural-qa.json'
    saved, revisions = {}, {}
    for key in (*INPUTS, qa_path):
        raw, rev = read_at(basis.source_commit, prefix + key)
        if not isinstance(raw,bytes) or blob_sha(raw)!=rev:raise CoreBlocked('cinema_scoped_revision_pin_changed')
        saved[key]=raw; revisions[key]=rev
    if manifest_lock(revisions)!=LOCK:raise CoreBlocked('cinema_scoped_revision_pin_changed')
    if (digest(saved["inputs/history.json"]) != basis.history_sha256
            or digest(saved["inputs/cinema-evidence.json"]) != basis.parent_source_sha256):
        raise CoreBlocked("cinema_scoped_revision_pin_changed")
    origin = saved["cinema/deepseek-edited.md"]
    oldqa = decode_evidence(saved[qa_path])
    if (digest(origin) != basis.parent_text_sha256
            or basis.report_sha256 != digest(saved[qa_path])
            or oldqa["text_sha256"] != basis.parent_text_sha256 or oldqa["edited_from_sha256"] != digest(saved["cinema/claude-draft.md"])
            or oldqa["section_count"] != 6 or oldqa["issues"] != ["intro_missing"]):
        raise CoreBlocked("cinema_scoped_revision_parent_changed")
    history = [(name, set(terms)) for name, terms in decode_evidence(saved["inputs/history.json"])["prose"]]
    body = origin.decode("utf-8")
    with length_policy("v3"):
        article, checks = check_text(body, "cinema", history, final=True, strict=True, standard_cinema=True, reader_headings=3)
    if article["intro"] or len(article["sections"]) != 6 or checks["issues"] != ["intro_missing"]:
        raise CoreBlocked("cinema_scoped_revision_parent_not_intro_only")
    plan = decode_evidence(saved["cinema/qwen-plan.json"])
    plan = object_response(plan["output"], duplicate_blocker="cinema_scoped_revision_ambiguous")
    evidence = decode_evidence(saved["inputs/cinema-evidence.json"])
    if plan.get("qid") != evidence["film"]["qid"] or not re.fullmatch('Q[1-9][0-9]*',plan['qid']) or plan["year"] != evidence["film"]["year"]:
        raise CoreBlocked("cinema_scoped_revision_identity_changed")
    rows = evidence["records"][:WRITER_SOURCES]
    if len(rows) < 2 or any(row["status"] != "accessible" for row in rows):
        raise CoreBlocked("cinema_scoped_revision_sources_unavailable")
    supplied = "\n\n".join(f"S{i} {r['url']}\n{r['text'][:CINEMA_WRITER_EXCERPT]}" for i,r in enumerate(rows,1))
    # No personal instructions from retrieved sources: the stable system message and
    # the existing generic intro rule define behavior. No assistant-composed real text.
    prompt = intro.prompt(body, plan["title"], supplied, None)
    request = {"model": model, **chat_payload(prompt, 1200, "off")}
    return body, article, history, request


def request_preview(read_at, basis, model):
    """Fixed single-call payload. Its existence is NOT an authorization."""
    return _inputs(read_at, basis, model)[-1]


def verify_candidate(read_at, basis, model, *, reply, generation, charge, max_rub):
    """A trusted caller loads charge from Core and both immutable receipt blobs from
    the per-article request slot. Never accept these from an owner/model payload."""
    text, base, history, request = _inputs(read_at, basis, model)
    fp = digest(json_bytes({"path": "/chat/completions", "body": request}))
    try:
        # Legacy/unattested evidence or use of the raw response from the former edit
        # operations cannot qualify, even if its literary content looks plausible.
        record = decode_evidence(reply)
        if (record.get("schema") != SCHEMA or not isinstance(generation, bytes)
                or not verified_reply(record, generation, basis.operation, model, fp)):
            raise ValueError
        ans = record["answer"]
        actual = amount(recorded_cost(reply, ans["usage"]))
        if (ans["model"] != model or not 0 < actual <= amount(max_rub)
                or charge["id"] != basis.operation or charge["article"] != basis.article or charge["stage"] != "edit"
                or charge["reason"] != "required_correction" or charge["slot"] is not None
                or amount(charge["actual"]) != actual or amount(charge["main"]) + amount(charge["reserve"]) != actual
                or len(ans["choices"]) != 1):
            raise ValueError
        choice = ans["choices"][0]
        msg = choice["message"]
        if (choice.get("finish_reason") != "stop" or msg.get("role") != "assistant" or msg.get("tool_calls")
                or msg.get("function_call") or msg.get("refusal") or not isinstance(msg["content"],str)):
            raise ValueError
        output, error = intro.candidate(text, base, msg["content"], object_response)
        if error:
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError, ArithmeticError, UnsafeToTest):
        raise CoreBlocked("cinema_scoped_revision_receipt_or_reply_invalid") from None
    with length_policy("v3"):
        parsed, checks = check_text(output, "cinema", history, final=True, strict=True,
                                   standard_cinema=True, reader_headings=3)
    updated = output.encode("utf-8")
    if (checks["issues"] or parsed["sections"] != base["sections"] or len(parsed["intro"]) != 1
            or not updated.endswith(text.encode("utf-8")) or digest(updated) == basis.parent_text_sha256
            or not split_cta(parsed["sections"][-1]["paragraphs"][-1], "cinema", approved_url("cinema"))):
        raise CoreBlocked("cinema_scoped_revision_candidate_blocked")
    return ReviewCandidate(updated, digest(text), digest(reply), digest(generation), digest(updated), actual)


def recheck_for_original_runner(candidate, opaque, *, expected_output):
    """Pure re-entry seam AFTER the common service verified the receipt and claim.

    The caller must pass the fresh ReviewCandidate from verify_candidate(), NEVER
    one deserialized from the owner/model. Return byte-identical text for v3
    evaluate_channel replay. No persistence or original five-slot counter reset.
    """
    if (not isinstance(candidate, ReviewCandidate) or not isinstance(opaque, bytes)
            or not isinstance(expected_output, str) or expected_output != candidate.output_sha256
            or digest(candidate.source) != expected_output or digest(opaque) != candidate.parent_sha256
            or candidate.source == opaque
            or not candidate.source.endswith(opaque)):
        raise CoreBlocked("cinema_scoped_revision_reentry_invalid")
    return candidate.source.decode("utf-8")
