"""Opt-in private executor for the RouterAI editorial chain."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from collections import OrderedDict
from contextlib import nullcontext
from contextvars import copy_context
import json
import os
from pathlib import Path
import re
import tempfile
from time import monotonic
from threading import Lock, Event
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

from .editorial_claudy import (CLAUDY_PATH, EDITORIAL_LANE, RATES as CLAUDY_RATES, ClaudyUnconfirmed,
                               configured_claudy, counter_eligible, counter_settlement, editorial_request,
                               inspect_response, request_bound, request_identifier)
from .editorial_cinema import (CINEMA_GALLERY_ROUNDS, CREATOR_STUDIO_GALLERY, CinemaAssets, archive_film_identity, archive_source_record, eligible_year, prepare_fresh_stills,
                               current_still_grant, press_scene_candidate, read_cinema_index, registered_stills,
                               validate_evidence_binding, verify_fresh_release)
from .editorial_images import ImageIndex
from .editorial_image_provenance import metadata_matches, metadata_sha256
from .editorial_memory import digest
from .editorial_length import DEFAULT_POLICY, length_policy
from .editorial_http import Blocked, ProviderError, check_url
from .editorial_review import distinct_science_bodies, qa, sources
from .editorial_no_repeat import topic_duplicate_reason
from .editorial_plan_contract import checkpoint_record, has_request_marker, request_artifact_names
from .editorial_routerai import SUNBURST, WRITE_MODELS, UnsafeToTest, call, credits
from .editorial_routerai_receipts import decode_evidence, recorded_cost, reply_proof, verified_reply
from .editorial_routerai_two_articles import (ARCHIVED_DIAGRAM_ROUND, ARCHIVED_PHOTO_ROUND, CINEMA_SOURCE_REPLACEMENT, MODELS, ROOT,
                                              SCIENCE_ORDERED_VISUAL_REVIEW, SCIENCE_SOURCE_EDITOR, SCIENCE_SOURCE_EDITOR_FINAL,
                                              SCIENCE_SOURCE_REVIEW, SCIENCE_SOURCE_REVIEW_FINAL,
                                              SCIENCE_SOURCE_SECOND_OPINION, SEEDREAM_ASSIGNMENT,
                                              SYSTEM, ROUTERAI_LENGTH_RETRY_SUFFIX, Spend, chat_payload, cinema_key, evaluate_channel, json_bytes,
                                              cinema_source_version, correction_fact_checkers, money, safe_reason,
                                              saved_cinema_evidence, science_plan_options, _saved_text_reply,
                                              reviewed_layout_rows, saved_editorial_selection, science_source_domains, science_source_urls, usage_details)
from .editorial_performance import measure, timed, profile_execution
from .editorial_zen_cloud import CloudCore, GitHubStore, RequestInventory
from .editorial_zen_core import CONFIG, SEEDREAM_EDITOR_PLAN, SEEDREAM_EDITOR_ROUND, STAGES, CoreBlocked, image_evidence, image_registration
from .editorial_zen_recovery import release_blocked_stage
from .editorial_zen_control import configured_guard, configured_account
from .editorial_seedream_billing import image_bound
from .editorial_channels import CINEMA_CHANNELS, LEGENDS_CHANNELS, SCIENCE_CHANNELS

SEED_ROUTE = "/models/" + MODELS["image"] + "/endpoints"
IMAGE_CHECKS = ("qas", "features-qas", "scene-review", "correction", "retry-check",
                "revised-brief", "revised-brief-check")


def private_photo_provenance(row):
    """A pending licence may enter a private package only with a pinned real source."""
    try:
        page = urlsplit(row.get("source_page") or "")
        asset = urlsplit(row.get("original_asset_url") or row.get("asset_url") or "")
    except ValueError:
        return False
    return (row.get("kind") == "photo" and row.get("source") == "Wikimedia Commons"
            and row.get("rights_status") == "rights_review_pending" and row.get("ai_generated") is False
            and page.scheme == asset.scheme == "https" and page.hostname == "commons.wikimedia.org"
            and page.path.startswith("/wiki/File:") and asset.hostname == "upload.wikimedia.org"
            and bool(row.get("creator")) and bool(re.fullmatch(r"[a-f0-9]{64}", str(row.get("sha256")))))


class Pause(CoreBlocked):
    pass


CINEMA_CORRECTION_INPUTS = {
    "film-plan-correction": "inputs/cinema-correction-options.json",
    "film-source-plan-correction": CINEMA_SOURCE_REPLACEMENT,
}


def classify(step, role):
    if role != "image":
        step = step.removesuffix(ROUTERAI_LENGTH_RETRY_SUFFIX)
    if {"plan": "brain", "draft": "draft", "edit": "edit"}.get(step) == role:
        return step, "new_article" if step != "edit" else "required_correction", None
    if step in {"film-plan-correction", "film-source-plan-correction"} and role == "brain":
        return "plan", "required_correction", None
    if re.fullmatch(r"edit-correction-[2-5]", step) and role == "edit":
        return "edit", "required_correction", None
    if re.fullmatch(r"audit-correction-[2-5]", step) and role == "edit":
        return "visual_plan", "required_correction", None
    if (step in {"editorial_and_image_plan", "image-plan-correction"} or re.fullmatch(r"audit-correction-[2-5]-qa", step)) and role == "brain":
        return "visual_plan", "required_check", None
    if (step, role) in {("article_visual_review", "brain"), (SCIENCE_ORDERED_VISUAL_REVIEW, "draft")}:
        return "qa", "required_check", None
    if step == "science-plan-photo-recovery" and role == "brain":
        return "visual_plan", "required_check", None
    if (step, role) in {("science-title-recovery", "edit"), ("science-title-recovery-qa", "brain")}:
        return "qa", "required_check", None
    editor_image = re.fullmatch(rf"image-(\d{{2}})-{SEEDREAM_EDITOR_ROUND}-attempt-1(?:-(qas|scene-review))?", step)
    if editor_image and role == "image" and editor_image[2] is None:
        return "images", "image_correction", int(editor_image[1])
    if (step == SEEDREAM_EDITOR_PLAN and role == "edit") or (editor_image and editor_image[2] and role == "brain"):
        return "images", "required_check", None
    gallery_rounds = "".join(map(str, CINEMA_GALLERY_ROUNDS))
    if role == "brain" and (step in {SCIENCE_SOURCE_EDITOR, SCIENCE_SOURCE_EDITOR_FINAL} or re.fullmatch(
            rf"image-\d{{2}}-(?:{SCIENCE_SOURCE_REVIEW}|{SCIENCE_SOURCE_REVIEW_FINAL})-attempt-1-(qas|scene-review)", step)):
        return "images", "required_check", None
    if role == "draft" and re.fullmatch(
            rf"image-\d{{2}}-(?:{SCIENCE_SOURCE_REVIEW}|{SCIENCE_SOURCE_REVIEW_FINAL})-attempt-1-{SCIENCE_SOURCE_SECOND_OPINION}", step):
        return "images", "required_check", None
    if role == "brain" and (step == SEEDREAM_ASSIGNMENT or
                            re.fullmatch(r"image-\d{2}-(?:seedream-assignment|nps(?:-detail)?-recovery)-attempt-1-(qas|scene-review)", step)):
        return "images", "required_check", None
    if role == "brain" and (step in {"science-image-repair", "science-cover-repair",
                                    "cinema-image-repair", "cinema-image-repair-final", "cinema-gallery-recovery",
                                    "cinema-press-gallery-recovery", "cinema-fresh-gallery-recovery",
                                    "cinema-fresh-gallery-recovery-after-waiver", "cinema-unused-gallery-recovery", "archived-photo-repair", "archived-diagram-repair",
                                    CREATOR_STUDIO_GALLERY} or
                             re.fullmatch(rf"image-\d{{2}}-repair(?:-attempt-1|-2-attempt-[1-3]|-[{gallery_rounds}]-attempt-1|-{ARCHIVED_PHOTO_ROUND}-attempt-[1-3]|-{ARCHIVED_DIAGRAM_ROUND}-attempt-1)-(qas|scene-review)", step)):
        return "images", "required_check", None
    image = re.fullmatch(rf"image-(\d{{2}})(?:-seedream-recovery)?-attempt-([1-5])(?:-({'|'.join(IMAGE_CHECKS)}))?", step)
    if image and role == "image" and not image[3]:
        return "images", "missing_image" if image[2] == "1" else "image_correction", int(image[1])
    if image and role == "brain" and image[3]:
        return "images", "required_check", None
    raise CoreBlocked("unknown_routerai_operation")


ARTICLE_REPLIES = ("plan", "draft", "edit", "editorial_and_image_plan")


def _required_replies(name):
    """Count guaranteed earlier answers, not files that merely resemble a dispatch."""
    operation = name.removeprefix("requests/").split(".", 1)[0]
    step = operation.removesuffix(ROUTERAI_LENGTH_RETRY_SUFFIX)
    if name not in request_artifact_names(step):
        return None
    if step in ARTICLE_REPLIES:
        return ARTICLE_REPLIES.index(step) + int(operation != step)
    for role in ("brain", "draft", "edit", "image"):
        try:
            phase = classify(step, role)[0]
        except CoreBlocked:
            continue
        # A correction requires its own base step too. Image and quality
        # requests follow all four text responses, not every parallel slot.
        return min(STAGES.index(phase) + 1, len(ARTICLE_REPLIES))
    return None


def verify_seed_route(token, transport=call):
    endpoints = transport(SEED_ROUTE, token).get("data", {}).get("endpoints", [])
    actual = {(row.get("tag"), row.get("country")) for row in endpoints}
    if actual != {("seed", "sg")} or len(endpoints) != 1:
        raise CoreBlocked("seedream_route_unverified")


def seed_rights_verified(store):
    raw, _ = store.read("rights/seedream.json")
    try:
        attestation = decode_evidence(raw) if raw else {}
    except (ValueError, TypeError, RecursionError):
        return False
    if (not isinstance(attestation, dict) or attestation.get("model") != MODELS["image"] or attestation.get("provider") != "seed"
            or attestation.get("country") != "sg" or attestation.get("via") != "RouterAI"
            or attestation.get("commercial_editorial_use") is not True
            or not isinstance(attestation.get("evidence_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", attestation["evidence_sha256"])):
        return False
    evidence, _ = store.read("rights/seedream-commercial-evidence")
    return bool(evidence and digest(evidence) == attestation["evidence_sha256"])


def _claudy_artifact(raw):
    return checkpoint_record(raw, "claudy_settlement_evidence_invalid")


def _claudy_settlement(operation, model, fingerprint, bound, record, saved_before, saved_after):
    """Derive a v1 receipt from this operation's counters, even on replay."""
    if saved_before is None or saved_after is None:
        raise CoreBlocked("claudy_settlement_counter_missing")
    baseline, final = _claudy_artifact(saved_before), _claudy_artifact(saved_after)
    if any(item.get("schema") != "zen-core/claudy-counter-v1" or item.get("operation") != operation
           for item in (baseline, final)):
        raise CoreBlocked("claudy_settlement_evidence_invalid")
    if (baseline.get("fingerprint") != fingerprint or baseline.get("model") != model
            or baseline.get("boundRub") != str(bound)):
        raise CoreBlocked("paid_checkpoint_input_changed")
    if (type(record.get("httpStatus")) is not int or "answer" not in record or "requestId" not in record
            or record["requestId"] != request_identifier({"X-Request-ID": record["requestId"]})):
        raise CoreBlocked("claudy_settlement_evidence_invalid")
    answer = record["answer"] if isinstance(record["answer"], dict) else {}
    usage = answer.get("usage") if isinstance(answer.get("usage"), dict) else {}
    # A missing usage block on a 200 counts as output, so a lagging counter stays unknown.
    produced = usage["output_tokens"] if type(usage.get("output_tokens")) is int else (
        1 if record["httpStatus"] == 200 else 0)
    try:
        result = counter_settlement(baseline.get("counter"), final.get("counter"), bound,
                                    responded=True, output_tokens=produced)
    except (ValueError, OSError, ArithmeticError):
        raise CoreBlocked("claudy_settlement_evidence_invalid") from None
    if result["outcome"] == "overrun":
        raise CoreBlocked("claudy_counter_overrun")
    if result["outcome"] != "settled":
        raise CoreBlocked("claudy_settlement_" + result["reason"])
    return {"schema": "zen-core/claudy-settlement-v1", "operation": operation,
            "costRub": str(money(result["cost_rub"])), "boundRub": str(bound),
            "source": result["source"], "requestId": record["requestId"]}


class MeteredRouter(Spend):
    """Use the shared provider payloads, with durable reservations and response replay."""
    def __init__(self, session, token, *, transport=call, balance=credits, use_seedream=True, claudy=None):
        if not token:
            raise CoreBlocked("routerai_api_key_missing")
        self.session, self.token, self.transport, self.balance = session, token, transport, balance
        self.report = {"calls": []}
        self.image_batch = None
        self.models = dict(MODELS)
        # Executor role -> "claudy" only when the order's pinned settings chose it.
        self.providers = {}
        self.claudy = None
        self.reasoning = {"brain": "off", "draft": "low", "edit": "low", "visual_plan": "low"}
        spec = getattr(session, "plan", {}).get("editorialSettings")
        if spec is not None:
            from .editorial_zen_core import validate_editorial_settings
            checked = validate_editorial_settings(spec)
            selected = checked["models"]["value"]
            self.reasoning = {**checked["reasoning"], "brain": checked["reasoning"]["plan"]}
            # The visual plan and the image stage use their own pinned models;
            # a distinct visual model is allowed as long as the transport allows it.
            if selected["images"] not in WRITE_MODELS["/images"]:
                raise CoreBlocked("unsupported_pinned_model_route")
            self.models.update(brain=selected["plan"], draft=selected["draft"], edit=selected["edit"],
                                visual_plan=selected["visual_plan"], image=selected["images"])
            if "providers" in checked:
                pinned = checked["providers"]
                self.providers = {role: "claudy" for role, name in (("brain", "plan"), ("draft", "draft"),
                                                                    ("edit", "edit"), ("visual_plan", "visual_plan"))
                                  if pinned[name] == "claudy"}
                if any(self.models[r] not in CLAUDY_RATES for r in self.providers):
                    raise CoreBlocked("claudy_model_not_configured")
                if claudy is None:
                    raise CoreBlocked("claudy_execution_disabled")
                self.claudy = claudy
            if any(self.models[r] not in WRITE_MODELS["/chat/completions"]
                   for r in ("brain", "draft", "edit", "visual_plan") if r not in self.providers):
                raise CoreBlocked("routerai_model_not_allowlisted")
        self.package_only = getattr(session, "next_stage", None) == "package"
        if self.package_only:
            # No live prices or new reservations are needed after completed QA.
            # Verify even image replies skipped by the accepted-asset fast path.
            self.package_proofs = self._package_receipts()
            self.replay_illustrations = use_seedream
            self.image_price = 0
            return
        catalog = transport("/models", token, limit=8_000_000, exact_numbers=True).get("data", [])
        # Only models routed through RouterAI need a RouterAI catalogue price.
        routed = {self.models[r] for r in self.models if r not in self.providers}
        required = routed if use_seedream else routed - {self.models["image"]}
        self.prices = {}
        for row in catalog:
            if row.get("id") in required:
                if row["id"] in self.prices:
                    raise CoreBlocked("duplicate_model_in_catalog")
                self.prices[row["id"]] = row
        if not required <= self.prices.keys():
            raise CoreBlocked("required_model_missing_in_catalog")
        image_model = self.models["image"]
        self.image_quote = 0
        if use_seedream:
            if image_model == SUNBURST:
                row = self.prices[image_model]
                if ("16:9" not in row.get("supported_aspect_ratios", [])
                        or "1K" not in row.get("supported_image_sizes", [])
                        or "medium" not in row.get("supported_qualities", [])):
                    raise CoreBlocked("sunburst_image_settings_unavailable")
                # 1K medium used about 280 output tokens in the private benchmark.
                # Reserve 1,800 (the documented 1K high square reference), plus the
                # existing billing margin and a bound for the actual prompt.
                self.image_quote = 1800 * self.price("image", "image_output", "token")
            else:
                self.image_quote = self.price("image", "image_output", "image")
        self.image_prompt_price = (self.price("image", "prompt", "token") if use_seedream
                                   and "prompt" in self.prices[self.models["image"]]["pricing"] else 0)
        self.image_price = image_bound(self.image_quote, "", self.image_prompt_price) if use_seedream else 0
        if use_seedream and self.image_quote <= 0:
            raise CoreBlocked("seedream_price_unverified")

    def _settled_legends_gallery_replay(self):
        # Decide only whether the archive can wait. The normal replay still
        # reconstructs and authenticates the ordered contact sheet and its QA.
        session = self.session
        settled = session.settled_legends_contact
        role = "visual_plan" if "visual_plan" in self.models else "brain"
        if settled is None or self.providers.get(role) == "claudy":
            return False
        key = "requests/article_visual_review"
        raw = session.read(key + ".json")
        if not isinstance(raw, bytes) or len(raw) > 128_000:
            return False
        receipt = session.read(key + ".generation.json")
        try:
            reply = checkpoint_record(raw, "package_receipt_invalid")
            # Legacy replies without a digest still replay via the usual path.
            if "schema" not in reply or not verified_reply(
                    reply, receipt, session.article + "/article_visual_review",
                    self.models[role], reply.get("fingerprint")):
                return False
            answer = reply["answer"]
            choices = answer["choices"]
            if not isinstance(choices, list) or len(choices) != 1 or choices[0]["finish_reason"] != "stop":
                return False  # A truncated first response can require another paid check.
            body = choices[0]["message"]["content"]
            actual, main, reserve = map(money, settled)
            return (isinstance(body, str) and bool(body.strip())
                    and main + reserve == actual == money(recorded_cost(raw, answer["usage"])))
        except (ValueError, UnsafeToTest, KeyError, TypeError, ArithmeticError, RecursionError):
            return False

    def _unused_lost_reply(self, step):
        # Only the pre-existing owner-closed paths can be skipped, never
        # evidence used for this package. No such operation enters the replay map.
        session = self.session
        correction = re.fullmatch(r"audit-correction-([2-5])(?:-qa)?", step)
        if correction:
            selected = saved_editorial_selection(session)
            return selected is not None and selected["attempt"] != int(correction[1])
        if step in {"cinema-fresh-gallery-recovery", "cinema-fresh-gallery-recovery-after-waiver"}:
            return session.channel == "cinema" and any(
                "requests/" + other + ".json" in session.package_requests and step != other
                for other in ("cinema-fresh-gallery-recovery-after-waiver", "cinema-unused-gallery-recovery"))
        if step.startswith("image-") and step.endswith("-qas"):
            attempt = step.removesuffix("-qas")
            stage = session.channel + "/" + attempt
            rejected = session.closed_review_evidence(step)
            original = rejected.get("original_sha256")

            def different(raw):
                row = checkpoint_record(raw, "image_evidence_invalid")
                return all(isinstance(row.get(field), str) and re.fullmatch("[a-fA-F0-9]{64}", row[field])
                           and row[field].lower() != original for field in ("original_sha256", "sha256"))

            return (rejected.get("status") == "rejected" and rejected.get("stage") == stage
                    and rejected.get("reason") == "image_qa_reply_lost_charge_closed"
                    and isinstance(original, str) and re.fullmatch(r"[a-f0-9]{64}", original)
                    and all(different(raw) for raw in session.registered_images.values()))
        return False

    def _package_receipts(self, *, science_review=None):
        session = self.session
        invalid = "package_receipt_invalid"
        scoped = science_review is not None
        if scoped:
            # This argument is NOT wired to the constructor or dispatcher.
            # Only the future explicit no-spend package route may supply it.
            from .editorial_science_package_scope import SciencePackageScope, STEMS as revision_steps
            from .editorial_science_draft_revision_review import STAGE as revision_stage
            if type(science_review) is not SciencePackageScope or self.package_only is not True:
                raise CoreBlocked(invalid)

        def settled(core):
            plan, stage = core.article_work(session.article)
            if stage != "package" or plan != session.plan:
                raise CoreBlocked("package_article_changed")
            witness = science_review.inspect(core, session) if scoped else None
            rows = list(core.db.execute(
                "SELECT s.*, b.evidence_sha, b.maximum FROM spend s LEFT JOIN bounded_uncertain_charges b "
                "ON b.request=s.id WHERE s.article=?", (session.article,)))
            return rows, witness

        if not isinstance(getattr(session, "package_requests", None), frozenset):
            raise CoreBlocked(invalid)
        if (len(session.registered_images) not in (7, 8)
                or set(session.registered_images) != set(range(len(session.registered_images)))):
            raise CoreBlocked("image_slots_incomplete")
        rows, witness = (session.core.access(settled, expected_revision=science_review.ledger)
                         if scoped else session.core.access(settled))
        expected = {name.removeprefix("requests/").split(".", 1)[0] for name in session.package_requests
                    if _required_replies(name) is not None}
        if witness is not None:
            expected.add(revision_stage)
        if not {session.article + "/" + step for step in expected} <= {row["id"] for row in rows}:
            raise CoreBlocked(invalid)
        proofs = {}
        for row in rows:
            operation = row["id"]
            step = operation.rsplit("/", 1)[-1]
            if witness is not None and step == revision_stage:
                if operation != witness.article + "/" + revision_stage:
                    raise CoreBlocked(invalid)
                role, phase, reason, slot = "draft", "draft", "new_article", None
            else:
                for role in ("brain", "draft", "edit", "image"):
                    try:
                        phase, reason, slot = classify(step, role)
                        break
                    except CoreBlocked:
                        continue
                else:
                    raise CoreBlocked(invalid)
            if (operation != session.article + "/" + step or
                    (phase, reason, slot) != (row["stage"], row["reason"], row["slot"])):
                raise CoreBlocked(invalid)
            if role == "brain" and "visual_plan" in self.models and phase != "plan":
                role = "visual_plan"
            key = "requests/" + step
            pinned_revision_receipt = witness is not None and step in revision_steps
            raw = (session._science_revision_bytes(key + ".json") if pinned_revision_receipt
                   else session.read(key + ".json"))
            if row["actual"] is None:
                if (raw is not None or not re.fullmatch(r"[a-f0-9]{64}", str(row["evidence_sha"]))
                        or money(row["maximum"]) > money(row["main"]) + money(row["reserve"])
                        or not self._unused_lost_reply(step)):
                    raise CoreBlocked("package_required_reply_missing")
                continue
            if step not in expected or raw is None:
                raise CoreBlocked("package_required_reply_missing")
            if pinned_revision_receipt:
                receipt = session._science_revision_bytes(key + ".generation.json")
                witness.check_bytes(step, raw, receipt)
                actual = self._package_cost(role, operation, key, raw, generation_receipt=receipt)
            else:
                actual = self._package_cost(role, operation, key, raw)
            if money(row["actual"]) != actual or money(row["main"]) + money(row["reserve"]) != actual:
                raise CoreBlocked(invalid)
            proofs[step] = digest(raw)
        required = {*ARTICLE_REPLIES, "article_visual_review"}
        if witness is not None:
            required.add(revision_stage)
        if not required <= proofs.keys():
            raise CoreBlocked("package_required_reply_missing")
        return proofs

    def _package_cost(self, role, operation, key, raw, *, generation_receipt=None):
        session = self.session
        model = self.models[role]
        invalid = "package_receipt_invalid"
        reply = checkpoint_record(raw, invalid)
        fingerprint = reply.get("fingerprint")
        if not isinstance(fingerprint, str) or not re.fullmatch("[a-f0-9]{64}", fingerprint):
            raise CoreBlocked(invalid)
        if self.providers.get(role) == "claudy":
            if (generation_receipt is not None or reply.get("provider") != "claudy"
                    or key + ".generation.json" in session.package_requests):
                raise CoreBlocked(invalid)
            before, after = (session.read(key + ".claudy-" + moment + ".json") for moment in ("before", "after"))
            bound = money(checkpoint_record(before, invalid).get("boundRub"))
            checkpoint_record(after, invalid)
            receipt = checkpoint_record(session.read(key + ".claudy-settlement.json"), invalid)
            native = CLAUDY_RATES[model][0]
            if receipt != _claudy_settlement(operation, native, fingerprint, bound, reply, before, after):
                raise CoreBlocked(invalid)
            actual = money(receipt["costRub"])
        else:
            if any(key + ".claudy-" + label + ".json" in session.package_requests
                   for label in ("before", "after", "settlement")):
                raise CoreBlocked(invalid)
            receipt = generation_receipt if generation_receipt is not None else session.read(key + ".generation.json")
            if receipt is not None:
                checkpoint_record(receipt, invalid)
            if not verified_reply(reply, receipt, operation, model, fingerprint):
                raise CoreBlocked(invalid)
            usage = reply["answer"].get("usage")
            if not isinstance(usage, dict):
                raise CoreBlocked(invalid)
            actual = money(recorded_cost(raw, usage))
        return actual

    def _read_response(self, step):
        raw = self.session.read(f"requests/{step}.json")
        if self.package_only:
            if not raw or step not in self.package_proofs:
                raise CoreBlocked("package_required_reply_missing")
            if self.package_proofs[step] != digest(raw):
                raise CoreBlocked("package_receipt_invalid")
        return raw

    def chat_reasoning(self, stage, base_level, short_check):
        if not short_check or base_level == "off":
            return base_level
        policy = f"requests/{stage}.reasoning.json"
        saved = self.session.read(policy)
        if saved is not None:
            reason = "invalid_saved_reasoning_policy"
            if checkpoint_record(saved, reason) != {"reasoning": "off"}:
                raise CoreBlocked(reason)
            return "off"
        if has_request_marker(self.session, stage):
            return base_level
        self.session.save(policy, json_bytes({"reasoning": "off"}))
        return "off"

    def chat_attempt(self, operation, role, prompt, cap, pictures):
        # An old empty-image verdict may be truncated. Authenticate any saved
        # retry as usual, but don't buy a new judgement without the picture.
        if (not pictures and operation.startswith("image-")
                and operation.endswith("-qas" + ROUTERAI_LENGTH_RETRY_SUFFIX)
                and self.session.read(f"requests/{operation}.json") is None):
            raise CoreBlocked("image_review_reply_missing_after_dispatch")
        # Contact sheets are not individual scene reviews. Keep all criteria,
        # the ordered sheet and advisory semantics; only compress the response.
        if (operation.removesuffix(ROUTERAI_LENGTH_RETRY_SUFFIX) == "article_visual_review"
                and role in {"brain", "visual_plan"} and len(pictures) == 1
                and self.session.compact_visual_review(operation)):
            prompt += ("\nВерни один короткий JSON без Markdown и без пересказа кадров. "
                       "Ключи только passed, best_cover_slot, issues. Оцени все слоты, включая обложку. "
                       "В issues сохрани каждый обнаруженный недостаток и нарушение запрета: "
                       "номер слота и одна короткая фраза без повтора. Если замечаний нет, issues = []. "
                       "Не смягчай вердикт ради краткости.")
            if operation == "article_visual_review" and cap == 1000:
                cap = 1536  # Existing second-attempt ceiling stays at 2000, not 3072.
        return prompt, cap

    def chat(self, channel, stage, role, prompt, cap, **kwargs):
        if (role in {"brain", "visual_plan"} and kwargs.get("pictures")
                and stage.endswith(("-qas", "-scene-review"))
                and self.session.compact_visual_review(stage)):
            prompt += ("\nВерни один компактный JSON без Markdown. Для evidence достаточно одного "
                       "короткого наблюдения. В issues перечисли только блокирующие замечания, "
                       "одной короткой фразой на каждое. Сохрани все обязательные поля.")
        if role == "brain" and "visual_plan" in self.models and classify(stage, role)[0] != "plan":
            role = "visual_plan"
        if self.providers.get(role) == "claudy":
            return self.claudy_chat(channel, stage, role, prompt, cap, **kwargs)
        return super().chat(channel, stage, role, prompt, cap, **kwargs)

    def matches_saved_chat(self, stage, role, prompt, cap):
        """Compare a reconstructed text request without settling or dispatching it."""
        if role == "brain" and "visual_plan" in self.models and classify(stage, role)[0] != "plan":
            role = "visual_plan"
        claudy = self.providers.get(role) == "claudy"
        response = self.session.read(f"requests/{stage}.json")
        if response is None:
            receipt = "claudy-before" if claudy else "generation"
            response = self.session.read(f"requests/{stage}.{receipt}.json")
        if response is None:
            return False
        level = self.reasoning.get(role, "off")
        if claudy:
            path = CLAUDY_PATH
            body = editorial_request(self.models[role], SYSTEM, prompt, (), level, cap)
        else:
            path = "/chat/completions"
            body = {"model": self.models[role], **chat_payload(prompt, cap, level)}
        return json.loads(response).get("fingerprint") == digest(json_bytes({"path": path, "body": body}))

    def matches_saved_visual_plan_correction(self, prompt):
        return self.matches_saved_chat("image-plan-correction", "brain", prompt, 5000)

    def claudy_chat(self, channel, stage, role, prompt, cap, *, pictures=(), reserve=0):
        model = self.models[role]
        try:
            body = editorial_request(model, SYSTEM, prompt, pictures, self.reasoning.get(role, "off"), cap)
            bound = money(request_bound(model, body)["estimated_upper_rub"])
        except ValueError as exc:
            raise CoreBlocked(str(exc)) from None
        answer = self.claudy_request(channel, stage, role, body, bound, reserve=reserve)
        # Settlement is independent of content quality: a charged reply is booked first.
        checked = inspect_response(model, body, answer)
        self.report["calls"][-1]["finish_reason"] = "stop" if checked["accepted"] else "other"
        if not checked["accepted"]:
            raise UnsafeToTest(checked["reason"])
        return checked["text"]

    @timed("claudy_request_total")
    def claudy_request(self, channel, stage, role, body, bound, *, reserve=0):
        """One Claudy call settled from the editorial key's monthly counter delta.

        Never resent and never settled from an estimate. Durable immutable artifacts
        per stage: the counter read before dispatch, the reply (or HTTP failure),
        the counter read after it, and the settlement record.
        """
        phase, reason, slot = classify(stage, "brain" if role == "visual_plan" else role)
        operation = self.session.article + "/" + stage
        fingerprint = digest(json_bytes({"path": CLAUDY_PATH, "body": body}))
        name, before_name = f"requests/{stage}.json", f"requests/{stage}.claudy-before.json"
        after_name, settled_name = f"requests/{stage}.claudy-after.json", f"requests/{stage}.claudy-settlement.json"
        needed = bound + money(reserve)
        response = self._read_response(stage)
        if response is None:
            if has_request_marker(self.session, stage):
                # Dispatched without a durable reply: it may have been charged. Never resend.
                raise CoreBlocked("claudy_reply_missing_after_dispatch")
            if self.session.account is None:
                raise CoreBlocked("claudy_single_flight_unavailable")
            if self.session.paid_call_cutoff is not None and monotonic() >= self.session.paid_call_cutoff:
                raise Pause("pilot_paid_call_deadline")
            self.session.permit(phase)
            if not counter_eligible(self.claudy.counter(), needed):
                raise CoreBlocked("claudy_balance_or_counter_unverified")
            self.session.core.access(
                lambda core: core.reserve_call(operation, self.session.article, phase, reason, bound, slot=slot,
                                               hold=reserve), change=True)
            try:
                self.session.account_call("claim", operation, lane=EDITORIAL_LANE)
            except CoreBlocked as exc:
                if str(exc) == "account_claim_rejected":
                    self.session.core.access(lambda core: core.release_unsent(operation), change=True)
                raise
            try:
                # The single-flight lane is held: this read is the attribution baseline.
                before = self.claudy.counter()
                if not counter_eligible(before, needed):
                    raise CoreBlocked("claudy_balance_or_counter_unverified")
                self.session.check_control()
                self.session.save(before_name, json_bytes({
                    "schema": "zen-core/claudy-counter-v1", "operation": operation, "model": body["model"],
                    "fingerprint": fingerprint, "boundRub": str(bound), "counter": before}))
            except Exception:
                # Definitely not sent while no baseline is persisted. Release the lane at zero.
                if self.session.read(before_name) is None:
                    self.session.core.access(lambda core: core.release_unsent(operation), change=True)
                    self.session.account_call("close", operation, "not_sent", lane=EDITORIAL_LANE)
                raise
            try:
                with measure("claudy_transport"):
                    status, answer, request_id = self.claudy.send(body)
            except ClaudyUnconfirmed:
                # Keep the reservation and the lane until the owner reconciles.
                raise CoreBlocked("claudy_transport_unconfirmed") from None
            record = {"fingerprint": fingerprint, "provider": "claudy", "httpStatus": status,
                      "requestId": request_id, "answer": answer}
            self.session.save(name, json.dumps(record, ensure_ascii=False, default=str).encode())
            after = self.claudy.counter()
            self.session.save(after_name, json_bytes({"schema": "zen-core/claudy-counter-v1",
                                                      "operation": operation, "counter": after}))
        else:
            record = _claudy_artifact(response)
            if record.get("fingerprint") != fingerprint or record.get("provider") != "claudy":
                raise CoreBlocked("paid_checkpoint_input_changed")
        expected = _claudy_settlement(operation, body["model"], fingerprint, bound, record,
                                       self.session.read(before_name), self.session.read(after_name))
        prior = self.session.read(settled_name)
        if prior is None:
            if self.package_only:
                raise CoreBlocked("package_receipt_invalid")
            self.session.save(settled_name, json_bytes(expected))
        elif _claudy_artifact(prior) != expected:
            # Never close a claim or rewrite a receipt from another request.
            raise CoreBlocked("claudy_settlement_receipt_mismatch")
        actual = money(expected["costRub"])
        answer = record["answer"] if isinstance(record["answer"], dict) else {}
        if not self.package_only:
            self.session.core.access(lambda core: core.settle(operation, actual), change=True)
            self.session.account_call("close", operation, "settled", lane=EDITORIAL_LANE)
        self.report["calls"].append({"operation": operation, "model": self.models[role], "provider": "claudy",
                                     "cost_rub": str(actual), "replayed": response is not None})
        if record.get("httpStatus") != 200:
            raise CoreBlocked("claudy_http_" + str(record.get("httpStatus")))
        return answer

    def price(self, role, name, unit):
        row = self.prices[self.models[role]]
        if row.get("pricing_units", {}).get(name) != unit:
            raise CoreBlocked("routerai_pricing_unit_unverified")
        return money(row.get("pricing", {}).get(name))

    def text_bound(self, role, input_tokens, output_tokens):
        if self.package_only:
            return None  # No quote: _read_response refuses every missing or unverified reply.
        row = self.prices[self.models[role]]
        prompt = self.price(role, "prompt", "token")
        for field in ("input_cache_write", "input_cache_write_1h"):
            if field in row["pricing"]:
                prompt = max(prompt, self.price(role, field, "token"))
        return input_tokens * prompt + output_tokens * self.price(role, "completion", "token")

    def image_workers(self):
        value = os.getenv("ZEN_CORE_IMAGE_WORKERS", "1")
        if value not in {"1", "2", "3"}:
            raise CoreBlocked("invalid_image_worker_count")
        if (self.models["image"] != SUNBURST or not self.session.account
                or self.session.account_lane != self.session.channel or self.providers.get("visual_plan")):
            return 1
        return int(value)

    def image_slots(self, slots, worker, *, workers=3):
        batch = SimpleNamespace(id=uuid4().hex, pending={}, lock=Lock(), stopped=Event())

        def run(slot):
            router = copy(self)
            router.report = {"calls": []}
            router.image_batch = batch
            try:
                if batch.stopped.is_set():
                    raise Pause("image_batch_stopped")
                return worker(router, slot)
            except Exception:
                batch.stopped.set()
                raise
            finally:
                # The per-slot call report must stay private to that thread while
                # Spend.chat annotates its last entry.
                with batch.lock:
                    self.report["calls"].extend(router.report["calls"])
        if not slots:
            return []
        with ThreadPoolExecutor(max_workers=min(workers, len(slots))) as pool:
            futures = [pool.submit(copy_context().run, run, slot) for slot in slots]
            # Do not let a sibling's fail-closed Pause hide the underlying error.
            results, pause = [], None
            for future in futures:
                try:
                    results.append(future.result())
                except Pause as exc:
                    pause = exc
            if pause is not None:
                raise pause
            return results

    @timed("routerai_request_total")
    def request(self, channel, stage, role, path, payload, bound, *, reserve=0, retain_image=None):
        if role == "image":
            if self.models["image"] == SUNBURST:
                payload = {**payload, "aspect_ratio": "16:9", "quality": "medium"}
            if not self.image_price and not (self.package_only and self.replay_illustrations):
                raise CoreBlocked("paid_image_generation_disabled")
            if not self.package_only:
                bound = max(bound, image_bound(self.image_quote, payload["prompt"], self.image_prompt_price))
        phase, reason, slot = classify(stage, "brain" if role == "visual_plan" else role)
        operation = self.session.article + "/" + stage
        if "model" in payload:
            raise CoreBlocked("payload_must_not_choose_model")
        # Key order is part of the checkpoint fingerprint (json_bytes does not sort keys).
        # Keep "model" first: every paid checkpoint saved since the start uses this order.
        body = {"model": self.models[role], **payload}
        fingerprint = digest(json_bytes({"path": path, "body": body}))
        name = f"requests/{stage}.json"
        response = self._read_response(stage)
        if response is None:
            # Even if the spend ledger was restored from an older snapshot, a
            # generation ID or related receipt forbids a second dispatch.
            if has_request_marker(self.session, stage):
                raise CoreBlocked("routerai_reply_missing_after_dispatch")
            if self.session.paid_call_cutoff is not None and monotonic() >= self.session.paid_call_cutoff:
                raise Pause("pilot_paid_call_deadline")
            self.session.permit(phase)
            if role == "image":
                if self.models["image"] == SUNBURST:
                    route = self.transport("/models/" + SUNBURST + "/endpoints", self.token).get("data", {})
                    if not any(row.get("provider_name") == "OpenAI" for row in route.get("endpoints", [])):
                        raise CoreBlocked("sunburst_route_unverified")
                else:
                    verify_seed_route(self.token, self.transport)
            batch = self.image_batch
            guard = batch.lock if batch else nullcontext()
            with guard:
                if batch and batch.stopped.is_set():
                    raise Pause("image_batch_stopped")
                outstanding = sum(batch.pending.values(), 0) if batch else 0
                needed = bound + reserve + outstanding
                if self.balance(self.token) < needed:
                    raise CoreBlocked("routerai_balance_insufficient")
                self.session.core.access(
                    lambda core: core.reserve_call(operation, self.session.article, phase, reason, bound, slot=slot,
                                                   hold=reserve, parallel_requests=tuple(batch.pending) if batch else ()),
                    change=True)
                if batch:
                    outstanding = self.session.core.access(lambda core: core.outstanding_charge_bound())
                    needed = max(needed, reserve + outstanding)
                    if self.balance(self.token) < needed:
                        self.session.core.access(lambda core: core.release_unsent(operation), change=True)
                        raise CoreBlocked("routerai_balance_insufficient")
                    batch.pending[operation] = bound
                try:
                    self.session.account_call("claim", operation, lane=self.session.account_lane,
                                              batch=batch.id if batch else None)
                except CoreBlocked as exc:
                    if str(exc) == "account_claim_rejected":
                        self.session.core.access(lambda core: core.release_unsent(operation), change=True)
                        if batch:
                            batch.pending.pop(operation)
                    raise
                # Pending siblings may still debit the same balance. Recheck
                # after claiming; never refund an indeterminate transport.
                if self.session.account is not None and self.balance(self.token) < needed:
                    raise CoreBlocked("routerai_balance_insufficient")
            self.session.check_control()
            receipt_seconds = 0
            generation = None

            def save_generation_id(identifier):
                nonlocal receipt_seconds, generation
                receipt_started = monotonic()
                # Private immutable receipt survives timeouts and malformed bodies.
                self.session.save(f"requests/{stage}.generation.json",
                                  json_bytes({"schema": "zen-core/provider-generation-v1",
                                              "operation": operation, "model": self.models[role],
                                              "fingerprint": fingerprint, "generationId": identifier}))
                generation = identifier
                receipt_seconds += monotonic() - receipt_started

            started = monotonic()
            with measure("routerai_image_transport" if role == "image" else "routerai_text_transport"):
                answer = self.transport(path, self.token, body,
                                        limit=12_000_000 if role == "image" else 350000,
                                        timeout=180, exact_numbers=True,
                                        on_generation_id=save_generation_id)
            elapsed = round(monotonic() - started - receipt_seconds, 3)
            proof = reply_proof(operation, self.models[role], fingerprint, answer, generation)
            self.session.save(name, json.dumps({"fingerprint": fingerprint, "answer": answer,
                                                "transport_seconds": elapsed, **proof},
                                               ensure_ascii=False, default=str).encode())
        else:
            try:
                saved = decode_evidence(response)
            except (TypeError, ValueError, RecursionError):
                raise CoreBlocked("routerai_checkpoint_evidence_invalid") from None
            if not isinstance(saved, dict) or saved.get("fingerprint") != fingerprint:
                raise CoreBlocked("paid_checkpoint_input_changed")
            receipt = self.session.read(f"requests/{stage}.generation.json")
            if not verified_reply(saved, receipt, operation, self.models[role], fingerprint):
                raise CoreBlocked("routerai_checkpoint_evidence_invalid")
            answer = saved["answer"]

        usage = answer.get("usage")
        if not isinstance(usage, dict):
            raise CoreBlocked("provider_usage_unavailable")
        actual = money(recorded_cost(response, usage))
        if retain_image:
            import base64
            try:
                images = answer["data"]
                if len(images) != 1:
                    raise ValueError
                raw = base64.b64decode(images[0]["b64_json"], validate=True)
                if not raw:
                    raise ValueError
            except (KeyError, IndexError, TypeError, ValueError):
                raise CoreBlocked("seedream_invalid_image_response") from None
            retain_image(raw)
        if not self.package_only:
            self.session.core.access(lambda core: core.settle(operation, actual), change=True)
            self.session.account_call("close", operation, "settled", lane=self.session.account_lane)
        if self.image_batch:
            with self.image_batch.lock:
                self.image_batch.pending.pop(operation, None)
        self.report["calls"].append({"operation": operation, "model": self.models[role],
                                     "cost_rub": str(actual), "replayed": response is not None,
                                     **usage_details(usage)})
        return answer


def _string_list(items):
    return isinstance(items, list) and all(isinstance(item, str) and item.strip() for item in items)


def _article_history(raw):
    """Preserve old ordered titles and token sets, never iterate a damaged string as a list."""
    reason = "history_snapshot_invalid"
    history = checkpoint_record(raw, reason)
    prose = history.get("prose")
    if (not _string_list(history.get("titles")) or not isinstance(prose, list)
            or any(not isinstance(row, list) or len(row) != 2 or not isinstance(row[0], str)
                   or not _string_list(row[1]) for row in prose)):
        raise CoreBlocked(reason)
    return history


def _delivery_seal(raw, read, channel):
    """Read only the two exact report paths authorized by a valid seal."""
    from .editorial_manifest import delivery_hashes

    manifest = checkpoint_record(raw, "delivery_manifest_conflict")
    try:
        source, visible = delivery_hashes(manifest)
    except ValueError:
        raise CoreBlocked("delivery_manifest_conflict") from None
    if "quality_sha256" not in manifest:
        return manifest, source, visible, None  # Pre-pin records stay immutable.

    def pinned(key, template):
        pin = manifest[key]
        body = read(template.format(pin))
        if not isinstance(body, bytes) or digest(body) != pin:
            raise CoreBlocked("delivery_review_conflict")
        return checkpoint_record(body, "delivery_review_conflict")

    text = pinned("text_qa_sha256", "reports/{}/" + channel + "/text-qa.json")
    quality = pinned("quality_sha256", "quality/{}.json")
    return manifest, source, visible, (text, quality)


def _check_delivery_reviews(reviews, checks, current, rows, visible):
    """Compare stable review evidence, not run durations or diagnostic timestamps."""
    from .editorial_ai_check import threshold_review
    from .editorial_review import canonical

    text, quality = reviews
    try:
        valid = (
            text["text_sha256"] == quality["source_markdown_sha256"] == checks["text_sha256"]
            and all(type(text[key]) is int and text[key] == checks[key]
                    for key in ("chars_without_spaces", "editorial_attempts"))
            and text["issues"] == [] and text.get("fact_issues", []) == []
            and text.get("fact_evidence", []) == checks.get("fact_evidence", [])
            and text.get("editorial_issues", []) == checks.get("editorial_issues", [])
            and quality["text_sha256"] == digest(canonical(quality["article"])) == visible
            and all(quality["article"][key] == current["article"][key] for key in ("intro", "sections"))
            and quality["image_sha256"] == [row["sha256"] for row in rows]
            and metadata_matches(quality, rows)
            and quality["contact_sheet"]["reviewed_set_matches"] is True
            and quality["issues"] == [] and quality["editorial"].get("issues", []) == []
            and all(quality[key]["status"] == "completed" for key in ("model_a", "grammar", "editorial"))
            and threshold_review(quality["detectors"])["status"] == "completed"
            and quality["facts"]["status"] == current["facts"]["status"]
            and quality["facts"].get("issues", []) == []
            and quality["facts"].get("evidence", []) == current["facts"].get("evidence", []))
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        valid = False
    if not valid:
        raise CoreBlocked("delivery_review_conflict")


def delivery_feed(article, channel, word, rows, cached, *, check_blocks=None):
    """Derive the private feed from the exact DOCX, including on interrupted assembly."""
    from zipfile import BadZipFile
    from .editorial_rss_body import rss_article
    from .editorial_rss_preflight import PreflightBlocked

    namespace = digest(article)
    if cached is not None:
        previous = checkpoint_record(cached, "delivery_feed_conflict")
        if type(previous.get("images")) is not int or previous.get("publication_authorized") is not False:
            raise CoreBlocked("delivery_feed_conflict")
        # Early exports used channel-relative assets. Verify that exact layout
        # rather than normalizing arbitrary paths or replacing a pinned record.
        if "asset_namespace" not in previous:
            namespace = None
    try:
        feed = rss_article(word, len(rows), channel, rows, namespace=namespace, check_blocks=check_blocks)
    except PreflightBlocked as exc:
        raise CoreBlocked("docx_quality_version_mismatch") from exc
    except (OSError, ValueError, BadZipFile, KeyError, TypeError, IndexError, AttributeError) as exc:
        raise CoreBlocked("rss_body_packaging_failed") from exc
    result = {"article": article, **feed, "source_docx_sha256": digest(word), "images": len(rows)}
    if namespace is not None:
        result["asset_namespace"] = namespace
    result["publication_authorized"] = False
    if cached is not None and previous != result:
        raise CoreBlocked("delivery_feed_conflict")
    return result


class Session:
    def __init__(self, core, article, *, target=None, guard=None, account=None):
        self.core, self.article, self.target = core, article, target
        # Do not keep the session (and up to 96 MB of public media) alive
        # through a reference cycle after the article run ends.
        assets = self._assets = {}

        def read_asset(path):
            if path not in assets:
                assets[path] = core.store.read(path)[0]
            return assets[path]

        self.shared_asset = CinemaAssets(read_asset)
        self._checkpoint_reads = {}
        # Experimental only in an explicitly profiled, scoped production run.
        self._reuse_local_checks = os.getenv("ZEN_CORE_PROFILE") == "true"
        self._verified_media = OrderedDict()
        self._media_bytes = 0
        self._media_lock = Lock()
        self.paid_call_cutoff = None
        self.seedream_private = False
        self.seedream_only = False
        self.legacy_seedream_recovery = False
        self.private_photo_review = False
        self._review_grants = ()
        # RouterAI account lane: None = the shared hold; a channel name = that
        # channel's own hold when channels run in parallel.
        self.account_lane = None
        self.guard = guard
        self.account = account
        self.settled_legends_contact = None

        def initial_state(ledger):
            plan, stage = ledger.article_work(article)
            if stage is not None and stage != "package":
                # Reject incomplete restores before model discovery. reserve_call
                # rechecks the budget on each new transaction, including CAS retries.
                ledger.check_billing_links()
            media = dict(ledger.db.execute("SELECT slot,evidence FROM images WHERE article=?", (article,)))
            if (stage == "qa" and article.split("/")[1] == "legends" and len(media) in (7, 8)
                    and set(media) == set(range(len(media)))):
                operation = article + "/article_visual_review"
                settled = ledger.db.execute(
                    "SELECT actual, main, reserve FROM spend WHERE id=? AND article=? AND stage='qa' "
                    "AND reason='required_check' AND slot IS NULL AND actual IS NOT NULL "
                    "AND NOT EXISTS (SELECT 1 FROM spend WHERE id=?)",
                    (operation, article, operation + ROUTERAI_LENGTH_RETRY_SUFFIX)).fetchone()
                if settled is not None:
                    self.settled_legends_contact = tuple(settled)
            return plan, stage, media
        self.plan, self.next_stage, self.registered_images = core.access(initial_state)
        self.channel = article.split("/")[1]
        self.prefix = "articles/" + digest(article) + "/"
        self.instructions = self.plan["instructions"]
        self.mode = self.plan.get("mode", "manual")
        self.mode_revision = self.plan.get("modeRevision", 0)
        if self.next_stage and self.mode == "manual" and self.target != self.next_stage:
            raise CoreBlocked("manual_next_stage_required")

    def _remember_media(self, name, raw):
        # Only accepted JPEG artifacts (not provider requests, responses, ledger
        # or recovery metadata); confirmed content never crosses a stage boundary.
        if (not self._reuse_local_checks or raw is None or
                not re.fullmatch(r"(?:legends|science|cinema)/images/image-\d{2}\.jpg", name)
                or len(raw) > 4_000_000):
            return
        with self._media_lock:
            previous = self._verified_media.pop(name, None)
            self._media_bytes -= len(previous) if previous is not None else 0
            self._verified_media[name] = raw
            self._media_bytes += len(raw)
            while self._media_bytes > 24_000_000:
                _, removed = self._verified_media.popitem(last=False)
                self._media_bytes -= len(removed)

    def read(self, name):
        if name in self._checkpoint_reads:
            return self._checkpoint_reads[name]
        if self._reuse_local_checks:
            with self._media_lock:
                if name in self._verified_media:
                    self._verified_media.move_to_end(name)
                    with measure("immutable_media_cache_hit"):
                        return self._verified_media[name]
        raw = self.core.store.read(self.prefix + name)[0]
        if raw is not None and name.endswith((".json", ".md")) and len(raw) <= 128_000:
            self._checkpoint_reads[name] = raw
        self._remember_media(name, raw)
        return raw

    def _science_revision_bytes(self, name):
        """Read only known science-lineage artifacts, bypassing normal replay cache."""
        from .editorial_science_package_scope import NAMES
        from .editorial_zen_cloud import blob_sha

        if (self.channel != "science"
                or not (name in {"requests/" + key for key in NAMES}
                        or name == "inputs/editorial-selection.json"
                        or name == "science/qwen-visual-plan.json"
                        or re.fullmatch(r"science/deepseek-(?:edited|audit-correction-[2-5])\.md", name)
                        or re.fullmatch(r"quality/[a-f0-9]{64}\.json", name)
                        or re.fullmatch(r"reports/[a-f0-9]{64}/science/text-qa\.json", name))):
            raise CoreBlocked("science_revision_read_scope_invalid")
        raw, revision = self.core.store.read(self.prefix + name)
        if not isinstance(raw, bytes) or len(raw) > 2_000_000 or blob_sha(raw) != revision:
            raise CoreBlocked("science_revision_read_scope_invalid")
        return raw

    def read_scoped_science_draft(self, *, selection, ledger, snapshot=None):
        """No normal caller. Read the single revised draft; never release or bill."""
        from .editorial_science_draft_revision_review import select_draft
        from .editorial_science_package_scope import NAMES
        from .editorial_zen_cloud import blob_sha

        if (self.channel != "science" or self.next_stage not in {"draft", "edit", "visual_plan", "images", "qa", "package"}
                or type(selection) is not dict or "replies" in selection):
            raise CoreBlocked("science_revision_read_scope_invalid")

        def verified(core):
            if (blob_sha(core.db.serialize()) != ledger
                    or core.article_work(self.article) != (self.plan, self.next_stage)):
                raise CoreBlocked("resume_ledger_changed")
            names = {"requests/" + key for key in NAMES}
            if not names <= self._request_inventory():
                raise CoreBlocked("science_revision_read_scope_invalid")
            replies = {key: self._science_revision_bytes("requests/" + key) for key in NAMES}
            return select_draft(core, self.article, replies=replies, **selection), replies

        # The package receipt transaction supplies its already-pinned Core
        # snapshot. An isolated draft read gets its own equivalent read view.
        return (self.core.access(verified, expected_revision=ledger) if snapshot is None else verified(snapshot))

    def has_request_artifacts(self, names):
        """Check exact names afresh; never cache the absence of a receipt."""
        names = tuple(names)
        if any(name in self._checkpoint_reads for name in names):
            return True
        store = self.core.store
        if isinstance(store, GitHubStore):
            return not self._request_inventory().isdisjoint(names)
        inventory = getattr(store, "request_inventory", None)
        if inventory is None:
            # Do not trust an arbitrary adapter's list() to prove absence.
            return any(self.read(name) is not None for name in names)
        if type(inventory) is not RequestInventory:
            raise CoreBlocked("cloud_request_inventory_scope_invalid")
        return inventory.has_any(store, self.prefix, names)

    def _request_inventory(self):
        # Never infer absence from a truncated listing. This is only
        # presence evidence; each reply still needs its own verification.
        folder = self.prefix + "requests/"
        paths = self.core.store.list(folder, require_complete=True)
        return {path.removeprefix(self.prefix) for path in paths}

    def check_request_history(self, *, has_history):
        if not has_history and self.next_stage != "plan":
            raise CoreBlocked("paid_history_snapshot_missing")
        selection = saved_editorial_selection(self, required_replies=ARTICLE_REPLIES)
        if selection is not None and not has_history:
            raise CoreBlocked("paid_history_snapshot_missing")
        present = self._request_inventory()
        if self.settled_legends_contact is not None:
            contact = "requests/article_visual_review"
            related = present.intersection(request_artifact_names("article_visual_review"))
            if contact + ".json" not in related or not related <= {contact + ".json", contact + ".generation.json"}:
                self.settled_legends_contact = None
        if self.next_stage == "package":
            self.package_requests = frozenset(present)
        if selection is not None and self.next_stage in {"images", "qa", "package"}:
            # Approval follows both durable writes. A worker interrupted just
            # after pinning may still be in visual_plan, without the audit file.
            self.check_selected_outputs(selection, present)
        if has_history and self.channel == "cinema":
            self.check_cinema_corrections(present)
        required = max((count for name in present if (count := _required_replies(name)) is not None), default=-1)
        if required >= 0 and not has_history:
            raise CoreBlocked("paid_history_snapshot_missing")
        if required > 0 and any("requests/" + step + ".json" not in present for step in ARTICLE_REPLIES[:required]):
            raise CoreBlocked("article_parent_reply_missing")

        # A worker can stop between pinning the checker and reserving the edit.
        # A request inventory alone cannot see that pin. Read exact names only,
        # before model discovery, then validate again when constructing the edit.
        inputs = set(self.core.store.list(self.prefix + "inputs/", require_complete=True))
        for attempt in range(2, 6):
            key = f"inputs/audit-correction-{attempt}-fact-checker.json"
            if self.prefix + key in inputs:
                raw = self.read(key)
                if raw is None:
                    raise CoreBlocked("correction_fact_checker_invalid")
                correction_fact_checkers(raw, paid=True)

    def check_selected_outputs(self, selection, present):
        """Check the approved bytes before a model catalogue lookup, not instead of replay."""
        def matches(name, expected):
            raw = self.read(f"{self.channel}/{name}")
            return raw is not None and digest(raw) == expected

        audit = selection["audit_sha256"]
        if (not matches("qwen-visual-plan.json", audit)
                and not matches(f"qwen-visual-plan-{audit}.json", audit)):
            raise CoreBlocked("editorial_selection_checkpoint_invalid")
        attempt = selection["attempt"]
        if attempt:
            names = [f"deepseek-audit-correction-{attempt}.md"]
        else:
            # Attempt zero can already include a structural edit or the
            # original marker cleanup. Nothing is reconstructed or rewritten.
            names = ["deepseek-edited.md", "marker-cleanup-edited.md", "marker-cleanup-recovered.md"]
            for edit in range(2, 6):
                if f"requests/edit-correction-{edit}.json" in present:
                    names.extend((f"deepseek-correction-{edit}.md", f"marker-cleanup-correction-{edit}.md"))
        if not any(matches(name, selection["text_sha256"]) for name in names):
            raise CoreBlocked("editorial_selection_checkpoint_invalid")

    def check_cinema_corrections(self, present=None):
        # A partial restore can leave one of two independent corrections
        # behind. Never build new inputs under an existing dispatch.
        if present is None:
            present = self._request_inventory()
        for operation, key in CINEMA_CORRECTION_INPUTS.items():
            if present.isdisjoint(request_artifact_names(operation)):
                continue
            if self.read(key) is None:
                raise CoreBlocked("cinema_paid_correction_snapshot_missing")
            if self.read("requests/plan.json") is None:
                raise CoreBlocked("cinema_correction_parent_reply_missing")

    def _expected_stage_artifact(self, name):
        if self.next_stage not in {"qa", "package"}:
            return False
        if self.next_stage == "package" and re.fullmatch(r"quality/[a-f0-9]{64}\.json", name):
            return True
        if name in {f"{self.channel}/{file}" for file in (
                "qwen-plan.json", "sources.json", "claude-draft.md", "deepseek-edited.md", "qwen-visual-plan.json")}:
            return True
        report = re.fullmatch(r"reports/[a-f0-9]{64}/([a-z_]+)/([a-z-]+)-qa\.json", name)
        return bool(report and report[1] == self.channel and (
            report[2] in {"claude", "text-structural", "text"} or self.next_stage == "package" and report[2] == "image"))

    def save(self, name, data):
        # Only change operation order for pre-existing stage evidence. Never
        # rely on session caches for this comparison, or on an adapter's read.
        store = self.core.store
        if self._reuse_local_checks and type(store) is GitHubStore and self._expected_stage_artifact(name):
            store.replay_immutable(self.prefix + name, data)
        else:
            store.immutable(self.prefix + name, data)
        if name.endswith((".json", ".md")) and len(data) <= 128_000:
            self._checkpoint_reads[name] = data
        self._remember_media(name, data)

    def closed_review_evidence(self, step):
        """Resolve the exact rejection, never scan report directories or infer approval."""
        reason = "package_required_reply_missing"
        attempt = step.removesuffix("-qas")
        path = f"{self.channel}/attempts/{attempt}"
        legacy = self.read(path + "-qa.json")
        pin = self.read(f"inputs/closed-review-{step}.json")
        if pin is None:
            return checkpoint_record(legacy, reason)
        ref = checkpoint_record(pin, reason)
        sha = ref.get("sha256")
        if (not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{64}", sha)
                or ref != {"schema": "closed-review-v1", "operation": self.article + "/" + step, "sha256": sha}):
            raise CoreBlocked(reason)
        raw = self.read(f"reports/{sha}/{path}-qa.json")
        if (not isinstance(raw, bytes) or digest(raw) != sha
                or legacy is not None and legacy != raw):
            raise CoreBlocked(reason)
        result = checkpoint_record(raw, reason)
        original = checkpoint_record(self.read(path + ".json"), reason)
        slot, number = result.get("slot"), result.get("attempt")
        if (type(slot) is not int or type(number) is not int or not attempt.startswith(f"image-{slot:02d}-")
                or not attempt.endswith(f"-attempt-{number}") or original.get("status") != "pending"
                or type(original.get("slot")) is not int or type(original.get("attempt")) is not int
                or not isinstance(original.get("asset"), dict) or not isinstance(original.get("prompt"), str)
                or any(original.get(field) != result.get(field)
                       for field in ("original_sha256", "attempt", "slot", "asset", "prompt"))):
            raise CoreBlocked(reason)
        extension = {"illustration": "jpeg", "photo": "source", "diagram": "png"}.get(
            str(original["asset"].get("kind")))
        retained = self.read(path + "." + extension) if extension else None
        if not isinstance(retained, bytes) or not retained or digest(retained) != original.get("original_sha256"):
            raise CoreBlocked(reason)
        return result

    def evidence(self, filename, data):
        # Stage artifacts are immutable. Diagnostic records can contain nondeterministic metadata.
        logical = filename
        if filename.endswith("-qa.json"):
            filename = "reports/" + digest(data) + "/" + filename
        self.save(filename, data)
        if (logical.startswith(f"{self.channel}/attempts/image-") and logical.endswith("-qa.json")
                and b"image_qa_reply_lost_charge_closed" in data):
            # A closed charge is not a successful QA. Bind only its rejected
            # attempt to a versioned report so packaging can exclude those bytes.
            row = checkpoint_record(data, "image_attempt_artifact_integrity_failed")
            if row.get("reason") == "image_qa_reply_lost_charge_closed" and row.get("status") == "rejected":
                step = logical.rsplit("/", 1)[1].removesuffix("-qa.json") + "-qas"
                self.save(f"inputs/closed-review-{step}.json", json_bytes({
                    "schema": "closed-review-v1", "operation": self.article + "/" + step, "sha256": digest(data)}))
        if filename.endswith("/image-qa.json"):
            self.contact_sheet = json.loads(data)
        if filename.endswith("/qwen-plan.json") and self.channel in LEGENDS_CHANNELS:
            # The paid plan response is already checkpointed. A malformed body must
            # surface as the pipeline's own validation error, not as an uncaught
            # KeyError/ValueError that writes no stage record and repeats forever.
            try:
                plan = json.loads(json.loads(data)["output"])
            except (KeyError, TypeError, ValueError):
                plan = {}
            title = plan.get("title") if isinstance(plan, dict) else None
            if isinstance(title, str) and 4 <= len(title) <= 240:
                self.core.access(
                    lambda c: c.register_title(self.article, self.channel, title), change=True)

    def editorial_replay_state(self):
        def read_state(core):
            rows = core.db.execute(
                "SELECT id, stage FROM spend WHERE article=? AND stage IN ('visual_plan','images','qa')",
                (self.article,)).fetchall()
            prose_locked = core.db.execute(
                "SELECT 1 FROM prose WHERE article=?", (self.article,)).fetchone() is not None
            attempts = set()
            for request, stage in rows:
                step = request.rsplit("/", 1)[-1].removesuffix(ROUTERAI_LENGTH_RETRY_SUFFIX)
                match = re.fullmatch(r"audit-correction-([2-5])(?:-qa)?", step)
                if match:
                    attempts.add(int(match[1]))
                elif stage != "visual_plan" or step != "editorial_and_image_plan":
                    # The accepted prose or a downstream request pins the article
                    # version even if the worker stopped before recording a pass.
                    prose_locked = True
            return attempts, prose_locked
        return self.core.access(read_state)

    def closed_without_response(self, stage):
        """True only for a reserved paid call with no saved reply whose charge the
        owner already closed as bounded-uncertain. Such an operation is never resent."""
        if self.read(f"requests/{stage}.json") is not None:
            return False
        operation = self.article + "/" + stage
        return self.core.access(lambda c: c.db.execute(
            "SELECT 1 FROM spend s JOIN bounded_uncertain_charges b ON b.request = s.id "
            "WHERE s.id=? AND s.article=? AND s.actual IS NULL", (operation, self.article)).fetchone() is not None)

    def skip_empty_pixel_review(self, stage):
        """A missing picture cannot be reviewed. Never skip a paid replay or orphaned charge."""
        if self.read(f"requests/{stage}.json") is not None:
            return False  # Reconstruct and verify the original request and receipt.
        operation = self.article + "/" + stage
        if has_request_marker(self, stage) or self.core.access(lambda c: c.db.execute(
                "SELECT 1 FROM spend WHERE id IN (?, ?)",
                (operation, operation + ROUTERAI_LENGTH_RETRY_SUFFIX)).fetchone() is not None):
            raise CoreBlocked("image_review_reply_missing_after_dispatch")
        return True

    @staticmethod
    def _frame_review_steps(prefix, attempt, last, *, include_draw=False):
        for number in range(attempt, last + 1):
            stage = f"{prefix}-attempt-{number}"
            if include_draw or number != attempt:
                yield stage
            yield from (f"{stage}-{check}" for check in IMAGE_CHECKS)

    def _has_request_history(self, steps):
        steps = tuple(steps)
        if has_request_marker(self, *steps):
            return True
        operations = tuple(f"{self.article}/{step}{suffix}" for step in steps
                           for suffix in ("", ROUTERAI_LENGTH_RETRY_SUFFIX))
        markers = ",".join("?" for _ in operations)
        return self.core.access(lambda c: c.db.execute(
            f"SELECT 1 FROM spend WHERE id IN ({markers})", operations).fetchone() is not None)

    def stop_repeated_invalid_patch(self, lane, attempt):
        """Preserve older paid edits; never buy a third identical failing patch."""
        following = f"{lane}-correction-{attempt}"
        if _saved_text_reply(self, following):
            return False  # MeteredRouter still verifies the exact input and settlement.
        phase = "edit" if lane == "edit" else "visual_plan"
        pair = [f"{lane}-correction-{n}" for n in (attempt - 2, attempt - 1)]
        remaining = ["editorial_and_image_plan"] if lane == "edit" else [s + "-qa" for s in pair]
        for n in range(attempt, 6):
            remaining.extend((f"edit-correction-{n}", f"audit-correction-{n}", f"audit-correction-{n}-qa"))

        def settled(core):
            if (core.article_work(self.article)[1] != phase or core.unsettled_in(self.channel)
                    or core.db.execute("SELECT 1 FROM prose WHERE article=?", (self.article,)).fetchone()):
                return False
            for step in pair:
                row = core.checked_spend(self.article + "/" + step)
                if (not row or row["stage"] != phase or row["actual"] is None
                        or row["reason"] != "required_correction"):
                    return False
            return True

        # A partial restore, a dispatch without a reply, or accepted prose
        # isn't a local quality failure. Never obscure it with a new blocker.
        if (not all(_saved_text_reply(self, step) for step in pair)
                or saved_editorial_selection(self) is not None
                or self._has_request_history(remaining) or not self.core.access(settled)):
            raise CoreBlocked("editorial_patch_history_incomplete")
        return True

    def skip_repeated_text_review(self, attempt, *, paid, locked):
        """Replay a complete existing review; don't buy one for unchanged prose."""
        stage = f"audit-correction-{attempt}-qa"
        if paid and _saved_text_reply(self, stage):
            return False  # The router must still authenticate the response and its charge.
        # An interrupted or missing recheck is not evidence of a local rejection.
        # Never bypass a hold, a partial length retry or a later operation.
        remaining = [stage]
        for n in range(attempt + 1, 6):
            remaining.extend((f"audit-correction-{n}", f"audit-correction-{n}-qa"))
        if locked or self._has_request_history(remaining):
            raise CoreBlocked("editorial_recheck_history_incomplete")
        return True

    def require_untouched_frame_review(self, prefix, attempt, last):
        # A local duplicate hold is only safe if nothing after this image
        # was sent. Historical content or spend isn't a local quality result.
        if self._has_request_history(self._frame_review_steps(prefix, attempt, last)):
            raise CoreBlocked("image_repeated_frame_request_history")

    def skip_exact_sibling_review(self, prefix, attempt, last, sibling_slot, sibling):
        """Keep an offline v3 duplicate decision stable across an interrupted correction."""
        stage = f"{prefix}-attempt-{attempt}"
        qas = f"{stage}-qas"
        name = f"inputs/legends-exact-sibling-{stage}.json"
        proof = json_bytes({
            "schema": "zen-core/legends-exact-sibling-v1",
            "operation": f"{self.article}/{qas}",
            "siblingSlot": sibling_slot,
            "originalSha256": sibling["original_sha256"],
            "acceptedSha256": sibling["sha256"],
        })
        saved = self.read(name)
        if saved is None:
            if self.read(f"requests/{qas}.json") is not None or self.closed_without_response(qas):
                return False  # Authenticate the old paid reply or use its existing loss handling.
            self.require_untouched_frame_review(prefix, attempt, last)
            self.save(name, proof)
        else:
            conflict = "image_repeated_frame_request_history"
            if saved != proof:
                raise CoreBlocked(conflict)
            # A local rejection never had any visual verdict. A missing
            # correction/compatibility reply cannot be bought to bridge a
            # damaged restore that still has subsequent requests.
            forbidden = [qas, stage + "-features-qas", stage + "-scene-review"]
            no_correction = self.read(f"requests/{stage}-correction.json") is None
            if no_correction:
                forbidden.append(stage + "-retry-check")
            if no_correction or self.read(f"requests/{stage}-retry-check.json") is None:
                forbidden.extend((stage + "-revised-brief", stage + "-revised-brief-check"))
                forbidden.extend(self._frame_review_steps(prefix, attempt + 1, last, include_draw=True))
            if self._has_request_history(forbidden):
                raise CoreBlocked(conflict)
        return True

    def stop_repeated_unreadable(self, stage, prefix, attempt):
        # Historical attempts with a complete downstream chain still replay
        # through their individual fingerprint, eligibility and receipt checks.
        following = (stage + "-correction", stage + "-retry-check", f"{prefix}-attempt-{attempt + 1}")
        if all(self.read(f"requests/{step}.json") is not None for step in reversed(following)):
            return False
        # Never fill a partial historical chain with a new paid correction.
        operations = tuple(f"{self.article}/{step}{suffix}" for step in following
                           for suffix in ("", ROUTERAI_LENGTH_RETRY_SUFFIX))
        if has_request_marker(self, *following) or self.core.access(lambda c: c.db.execute(
                "SELECT 1 FROM spend WHERE id IN (?,?,?,?,?,?)", operations).fetchone() is not None):
            raise CoreBlocked("image_attempt_artifact_integrity_failed")
        return True

    @timed("account_control")
    def account_call(self, action, operation, outcome=None, *, lane=None, batch=None):
        if self.account is not None:
            if batch is not None:
                return self.account(action, self.article.split("/", 1)[0], operation, outcome, lane=lane, batch=batch)
            if lane is None:
                return self.account(action, self.article.split("/", 1)[0], operation, outcome)
            return self.account(action, self.article.split("/", 1)[0], operation, outcome, lane=lane)

    @timed("emergency_control")
    def check_control(self):
        if self.guard is not None:
            revision = self.guard(self.article.split("/", 1)[0], self.mode)
            if revision != self.mode_revision:
                raise CoreBlocked("control_mode_revision_changed")

    @timed("stage_permission")
    def permit(self, stage):
        self.check_control()
        if self.target and STAGES.index(stage) > STAGES.index(self.target):
            raise Pause("requested_stage_boundary")
        # Both providers call permit before reserving a new review (including
        # a length retry), not when authenticating an existing paid reply.
        if stage == "qa" and any(not current_still_grant(*grant) for grant in self._review_grants):
            raise CoreBlocked("film_still_grant_invalid")
        if self.mode == "semi_autonomous" and stage in ("images", "package"):
            self.core.access(lambda c: c.check_approval(self.article, stage))

    def pass_stage(self, stage, checks=None, *, image_rows=None):
        # Replaying the pipeline must not reapprove an already completed step.
        def finish(c):
            rows = c.check_stage(self.article, stage)
            # Derive image checks from the same ledger revision we commit.
            # A competing registration forces another check on the CAS retry.
            verified = self._image_checks(c, image_rows) if stage == "images" else checks
            if json.loads(rows.get(stage, "{}")).get("status") != "passed":
                c.stage_result(self.article, stage, {"status": "passed", "checks": verified or {}})
        self.core.access(finish, change=True)
        if stage == self.target:
            raise Pause("requested_stage_completed")

    def approve_visual_plan(self, text):
        self.core.access(lambda c: c.register_prose(self.article, text), change=True)
        self.pass_stage("visual_plan")

    def _science_catalogue(self):
        # Keep the checked-in fallback for stores without a private catalogue.
        private = self.core.store.read("sources/science.json")[0]
        if private is not None:
            try:
                rows = json.loads(private)
            except ValueError:
                rows = None
            if isinstance(rows, list) and rows:
                return rows
        return json.loads((ROOT / "config/editorial_science_sources.json").read_text())

    @staticmethod
    def _science_topic(row):
        return (isinstance(row, dict)
                and all(isinstance(row.get(k), str) and row[k].strip() for k in ("title", "angle"))
                and isinstance(row.get("sources"), list) and bool(row["sources"])
                and all(isinstance(url, str) and url.strip() for url in row["sources"]))

    def _new_science_topics(self):
        # Preflight the same bounded list the verifier will read, without
        # fetching pages or changing the URLs used for claims and citations.
        domains = science_source_domains()
        candidates = {}
        for row in self._science_catalogue():
            if not self._science_topic(row):
                continue
            title = row["title"]
            if title != title.strip() or not 4 <= len(title) <= 180:
                continue  # The source_topic returned by the model must match exactly.
            pages = set()
            try:
                for url in dict.fromkeys(science_source_urls(row)[:5]):
                    check_url(url, domains)
                    parts = urlsplit(url)
                    # A fragment is never sent to the server. A query can
                    # identify another document even on the same host.
                    pages.add((parts.hostname, parts.path or "/", parts.query))
            except (Blocked, ValueError):
                continue
            if len(pages) < 2:
                continue

            # source_topic is the sole lookup key returned by the planner.
            # Two conflicting entries cannot safely be resolved by list order.
            option = {"title": title, "angle": row["angle"], "sources": row["sources"]}
            if candidates.setdefault(title, option) != option:
                candidates[title] = None
        return [row for row in candidates.values() if row is not None]

    def science_options(self, history, *, fresh):
        schema = "zen-core/science-history-v1"
        if not fresh:
            if {"schema", "scienceOptions", "scienceOptionsSha256"}.isdisjoint(history):
                # Old plans never pinned a catalogue. Keep their existing prompt,
                # response and source verification; never backfill a modern list.
                return self._science_catalogue()
            options = history.get("scienceOptions")
            if (history.get("schema") != schema or not isinstance(options, list) or not options
                    or not all(self._science_topic(row) for row in options)
                    or history.get("scienceOptionsSha256") != digest(json_bytes(options))):
                raise CoreBlocked("science_catalogue_snapshot_invalid")
            return options

        # The plan prompt includes the ordered titles and angles, but not their
        # URLs. Freeze all three together before the first dispatch, and only
        # after an eligible selection exists. Unrelated private fields stay out.
        options = science_plan_options(self.channel, self._new_science_topics(), history["titles"], queued=True)
        from . import editorial_science_source_contract as sci_context
        if self.plan.get("lengthPolicy") == "v3" and sci_context.pinned(self, self.channel, create=True):
            options = [sci_context.bind_sources(row) for row in options]
            history["scienceEvidencePolicy"] = 1
        history.update(schema=schema, scienceOptions=options, scienceOptionsSha256=digest(json_bytes(options)))
        self.save("inputs/history.json", json_bytes(history))
        return options

    def source_records(self, urls, domains):
        key, report = "inputs/sources.json", f"{self.channel}/sources.json"
        expected = list(dict.fromkeys(urls[:5]))

        def checked(rows):
            if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
                    or [row.get("url") for row in rows] != expected
                    or any(row.get("status") not in ("accessible", "unavailable") for row in rows)
                    or any(not isinstance(row.get("text"), str) or not row["text"].strip()
                           for row in rows if row["status"] == "accessible")):
                raise CoreBlocked("source_checkpoint_input_changed")
            return rows

        def saved(raw):
            return checked(checkpoint_record(raw, "source_checkpoint_input_changed", kind=list))

        def ready(rows):
            return len(rows) >= 2 and all(r["status"] == "accessible" for r in rows)

        prior, previous = self.read(key), self.read(report)
        old = saved(previous) if previous is not None else None
        legacy_failure = old is not None and not ready(old)
        if prior is not None:
            records = saved(prior)
            if not ready(records) or (old is not None and not legacy_failure and old != records):
                raise CoreBlocked("source_checkpoint_input_changed")
        else:
            # A paid plan precedes source collection and can safely retry it.
            # Once drafting starts, never replace lost evidence with today's web.
            if (self.next_stage != "plan" or (old is not None and not legacy_failure)
                    or has_request_marker(self, "draft", "edit", "editorial_and_image_plan")):
                raise CoreBlocked("science_source_snapshot_missing")
            records = checked(sources(urls, domains))

        # Keep unsuccessful attempts out of the immutable success path. A
        # historical failure there remains untouched; the verified input above
        # is authoritative, and its new report has a content-addressed name.
        data = json_bytes(records)
        if prior is None and ready(records):
            # Check only fresh pages. A duplicate response may clear on a
            # later run; it must not freeze the successful input or trigger a draft.
            if not distinct_science_bodies(records):
                self.save(f"reports/{digest(data)}/{report}", data)
                raise UnsafeToTest("science_distinct_sources_unconfirmed")
            self.save(key, data)
        if legacy_failure or not ready(records):
            report = f"reports/{digest(data)}/{report}"
        elif previous is not None:
            data = previous  # A verified historical mirror may use different formatting.
        self.save(report, data)
        return records

    def register_topic(self, title):
        original_titles = self.channel in CINEMA_CHANNELS and cinema_source_version(self) >= 3
        self.core.access(lambda c: c.register_title(self.article, self.channel, title,
                                                  original_titles=original_titles), change=True)

    def compact_visual_review(self, stage):
        key = f"requests/{stage}.format.json"
        contact = stage.removesuffix(ROUTERAI_LENGTH_RETRY_SUFFIX) == "article_visual_review"
        expected = json_bytes({"schema": "zen-core/compact-contact-review-v1" if contact
                                else "zen-core/compact-visual-review-v1"})
        saved = self.read(key)
        if saved is not None:
            if saved != expected:
                raise CoreBlocked("invalid_visual_review_format")
            return True
        if has_request_marker(self, stage):
            return False
        self.save(key, expected)
        return True

    @staticmethod
    def _planning_films(raw, reason):
        try:
            records = read_cinema_index(raw)
        except Blocked:
            raise CoreBlocked(reason) from None
        if any(not isinstance(row.get("stills"), list)
               or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("title", "original_title"))
               for row in records.values()):
            raise CoreBlocked(reason)
        return records

    def cinema_registry(self):
        key = "inputs/cinema-sources.json"
        raw = self.read(key)
        refreshed = self.read("inputs/cinema-sources-refreshed.json")
        if refreshed is not None:
            # A refreshed snapshot, once taken, is the list this article plans from.
            key, raw = "inputs/cinema-sources-refreshed.json", refreshed
        elif raw is not None and not has_request_marker(self, "plan"):
            # No paid plan request was made from the frozen list yet: use one refreshed
            # snapshot of the catalogue instead (owner decision 2026-11-29).
            key, raw = "inputs/cinema-sources-refreshed.json", None
        if raw is not None:
            records = self._planning_films(raw, "cinema_source_checkpoint_invalid")
            return {qid: row for qid, row in records.items() if eligible_year(row["year"])}
        if has_request_marker(self, "plan"):
            raise CoreBlocked("cinema_paid_plan_snapshot_missing")
        raw = self.core.store.read("sources/cinema.json")[0]
        if raw is None:
            raw = (ROOT / "config/editorial_cinema.json").read_bytes()
        registry = self._planning_films(raw, "cinema_source_registry_invalid")
        from .editorial_cinema_sources import merge_library, needs_release_day, supplement
        merge_library(registry, self.core.store.read("sources/cinema-library.json")[0])
        pending, awaiting_release = {}, {}
        archive_hosts = {"commons_film": "commons.wikimedia.org", "internet_archive_film": "archive.org"}
        stopped = self.shared_asset.stopped  # shared with bounded discovery, never persisted
        identity_host = "www.wikidata.org"
        for qid, row in list(registry.items()):
            if not eligible_year(row["year"]):
                registry.pop(qid)
                continue
            film = {"qid": qid, "original_title": row["original_title"], "year": row["year"]}
            # Only fresh plans reach here. Never charge for an archive kit
            # that already contradicts the source checked again at drafting.
            page = row.get("source_page")
            checking = identity_host
            try:
                host = urlsplit(page).hostname if isinstance(page, str) and page else None
                if page and (identity_host in stopped or host in stopped):
                    registry.pop(qid)
                    continue
                expected = []
                stills = []
                for still in registered_stills(film, registry):
                    kind = still["source_type"]
                    if kind in archive_hosts:
                        if still["source_page"] != page or host != archive_hosts[kind]:
                            continue
                        expected.append(still)
                    elif kind in {"official_press", "rights_holder"} and not press_scene_candidate(
                            still["asset_url"], still["scene"]):
                        continue
                    stills.append(still)
                if page:
                    identity = archive_film_identity(qid, row)["film"]
                    verify_fresh_release(row["year"], identity)
                    checking = host
                    archive_source_record(page, expected_rights=expected)
            except (Blocked, KeyError, ValueError) as exc:
                if checking and isinstance(exc, ProviderError) and exc.stop:
                    stopped.add(checking)
                registry.pop(qid)
                continue
            row["stills"] = stills
            if not page and needs_release_day(row["year"]):
                # The local press/licensed index only pins a year. Verify the
                # day in the existing discovery batch before fetching images.
                awaiting_release[qid] = registry.pop(qid)
            elif not prepare_fresh_stills(film, registry, private_read=self.shared_asset):
                pending[qid] = registry.pop(qid)
        supplement(self, registry, pending, awaiting_release=awaiting_release)
        if registry:
            self.save(key, json_bytes(registry))
        return registry

    def cinema_plan_titles(self):
        raw = self.read("inputs/cinema-plan-titles.json")
        if raw is None:
            return None
        reason = "cinema_plan_titles_invalid"
        titles = checkpoint_record(raw, reason, kind=list)
        if not _string_list(titles):
            raise CoreBlocked(reason)
        return titles

    def cinema_unused_options(self, options, *, include_archive=False):
        used = self.core.access(lambda c: c.title_history(self.article, "cinema"))
        if include_archive:
            # The planner also excludes the pre-ledger archive and reference index.
            # A complete but already-covered kit must not stop new-film discovery.
            titles = self.cinema_plan_titles()
            if titles is not None:
                used.extend(titles)
        original_titles = cinema_source_version(self) >= 3
        return [row for row in options if not topic_duplicate_reason(
            "cinema", cinema_key(row), used, original_titles=original_titles)]

    def cinema_correction_options(self, film, options):
        key = CINEMA_CORRECTION_INPUTS["film-plan-correction"]
        prior = self.read(key)
        if prior is not None:
            return checkpoint_record(prior, "cinema_correction_options_invalid", kind=list)
        used = self.core.access(lambda c: c.title_history(self.article, "cinema"))
        original_titles = cinema_source_version(self) >= 3
        if not topic_duplicate_reason("cinema", cinema_key(film), used, original_titles=original_titles):
            return None
        available = [row for row in options if not topic_duplicate_reason(
            "cinema", cinema_key(row), used, original_titles=original_titles)]
        if not available:
            raise CoreBlocked("cinema_no_distinct_replacement")
        self.save(key, json_bytes(available))
        return available

    def cinema_evidence(self, plan, registry, verify):
        name = "inputs/cinema-evidence.json"
        raw = saved_cinema_evidence(self)
        if raw is None:
            result = verify(plan, registry)
        else:
            try:
                result = checkpoint_record(raw, "cinema_evidence_checkpoint_invalid")
            except CoreBlocked as exc:
                raise Blocked("cinema_evidence_checkpoint_invalid") from exc
        validate_evidence_binding(plan, result)
        identity = cinema_key(result["film"])
        self.register_topic(identity)
        if raw is None:
            self.save(name, json_bytes(result))
        return result

    @timed("document_assembly")
    def document(self, title, article, checks, rows, image_folder):
        from zipfile import BadZipFile
        from zlib import error as ZlibError
        from .editorial_manifest import SCHEMA
        from .editorial_package import dzen_upload_zip, package, verify_dzen_upload_zip
        from .editorial_review import canonical
        from .editorial_subscription import approved_url, split_cta

        url = approved_url(self.channel)
        if not split_cta(article["sections"][-1]["paragraphs"][-1], self.channel, url):
            raise CoreBlocked("article_subscription_link_missing")
        if not metadata_matches(self.quality_report, rows):
            raise CoreBlocked("docx_quality_version_mismatch")
        existing = self.read("delivery/article.docx")
        old = self.read("delivery/manifest.json")
        if old is not None and existing is None:
            raise CoreBlocked("delivery_manifest_conflict")
        cached = self.read("delivery/rss-article.json")
        if cached is not None and existing is None:
            raise CoreBlocked("delivery_feed_conflict")
        upload = self.read("delivery/dzen-upload.zip")
        if upload is not None and existing is None:
            raise CoreBlocked("delivery_upload_conflict")
        normalized_hash = digest(canonical(article))
        check_blocks = None
        if existing is None:
            report = self.quality_report
            if report.get("text_sha256") != normalized_hash:
                raise CoreBlocked("docx_quality_version_mismatch")
            with tempfile.TemporaryDirectory() as directory:
                folder = Path(directory) / f"{self.channel}-{int(self.article.rsplit('/', 1)[1]):02d}"
                try:
                    result = package(folder, title, [], report, reviewed_layout_rows(rows), image_folder,
                                     {"publication_authorized": False, "status": "review_pending"})
                    if result["cover"] != rows[0]["file"]:
                        raise ValueError("docx_cover_order_invalid")
                    existing = (folder / "Статья.docx").read_bytes()
                except (OSError, ValueError) as exc:
                    raise CoreBlocked("docx_packaging_failed") from exc
            self.save("delivery/article.docx", existing)
        else:
            # An interrupted assembly may have persisted the DOCX before the
            # manifest. Check the same decoded blocks used for RSS, not a second
            # conversion and never a replacement of the saved document.
            from .editorial_rss_preflight import reviewed_layout

            def check_blocks(blocks):
                reviewed_layout(blocks, rows, self.channel, article, self.quality_report["facts"],
                                expected_title=title)

        # A conflicting seal must stop recovery before creating any missing
        # companions. Never replace the original Word file or its pinned review.
        manifest = {
            "article": self.article, "sha256": digest(existing), "images": len(rows),
            "chars_without_spaces": checks["chars_without_spaces"],
            "editorial_attempts": checks["editorial_attempts"], "publication_authorized": False,
        }
        if old is not None:
            # QA may contain timestamps. Never change which successful review
            # a sealed package refers to, or rewrite paid legacy checkpoints.
            previous, source, visible, reviews = _delivery_seal(old, self.read, self.channel)
            if (source != checks["text_sha256"] or visible not in (None, normalized_hash)
                    or previous.get("title_sha256", digest(title)) != digest(title)
                    or any(type(previous.get(k)) is not type(v) or previous[k] != v
                           for k, v in manifest.items())):
                raise CoreBlocked("delivery_manifest_conflict")
            if reviews is not None:
                _check_delivery_reviews(reviews, checks, self.quality_report, rows, normalized_hash)

        feed = delivery_feed(self.article, self.channel, existing, rows, cached, check_blocks=check_blocks)
        if upload is None:
            try:
                upload = dzen_upload_zip(existing, rows, image_folder)
            except (OSError, ValueError) as exc:
                raise CoreBlocked("dzen_upload_packaging_failed") from exc
            self.save("delivery/dzen-upload.zip", upload)
        else:
            try:
                verify_dzen_upload_zip(upload, existing, rows)
            except (BadZipFile, ZlibError, KeyError, OSError, ValueError, TypeError, RuntimeError, EOFError) as exc:
                raise CoreBlocked("delivery_upload_conflict") from exc
        if cached is None:
            self.save("delivery/rss-article.json", json_bytes(feed))
        if old is not None:
            return
        report = self.quality_report
        if (report.get("source_markdown_sha256") != checks["text_sha256"]
                or report.get("text_sha256") != digest(canonical(article))
                or report.get("image_sha256") != [r["sha256"] for r in rows]):
            raise CoreBlocked("docx_quality_version_mismatch")
        # Legacy manifests use text_sha256 for raw Markdown. New deliveries
        # distinguish Markdown from the visible text shared by DOCX and QA.
        manifest.update(schema=SCHEMA, text_sha256=normalized_hash,
                        source_markdown_sha256=checks["text_sha256"],
                        quality_sha256=digest(json_bytes(report)),
                        text_qa_sha256=digest(json_bytes(checks)), title_sha256=digest(title))
        self.save("delivery/manifest.json", json_bytes(manifest))

    def read_attempt_asset(self, filename, metadata_file):
        manifest = self.read(metadata_file)
        if manifest is None:
            return None
        reason = "image_attempt_artifact_integrity_failed"
        record = checkpoint_record(manifest, reason)
        expected = record.get("original_sha256")
        if (not isinstance(record.get("asset"), dict) or not record["asset"]
                or not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected)):
            raise CoreBlocked(reason)
        raw = self.read(filename)
        if not raw or digest(raw) != expected:
            raise CoreBlocked(reason)
        return raw, record["asset"]

    def pin_legacy_legends_images(self):
        key = "inputs/legends-seedream-contract.json"
        saved = self.read(key)
        if saved is not None:
            reason = "invalid_legends_seedream_contract"
            policy = checkpoint_record(saved, reason)
            if set(policy) != {"legacyPhotoPlan"} or type(policy["legacyPhotoPlan"]) is not bool:
                raise CoreBlocked(reason)
            return policy["legacyPhotoPlan"]
        legacy = has_request_marker(self, "plan")
        self.save(key, json_bytes({"legacyPhotoPlan": legacy}))
        return legacy

    def pinned_image_model(self):
        return self.plan.get("editorialSettings", {}).get("models", {}).get("value", {}).get("images", MODELS["image"])

    def require_seedream_artifact(self, row):
        if self.seedream_only and not (row.get("kind") == "illustration"
                                      and row.get("model") == self.pinned_image_model()
                                      and row.get("ai_generated") is True):
            raise CoreBlocked("legends_seedream_illustration_required")

    def _verify_image_row(self, slot, row, evidence):
        try:
            # Only the exact historical five-field format predates the manifest digest.
            saved = image_registration(evidence)
            recorded = json.dumps(saved, sort_keys=True, allow_nan=False)
            legacy = "schema" not in saved
            expected = image_evidence(row, legacy=legacy)
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            raise CoreBlocked("accepted_image_immutable") from None
        if recorded != expected:
            raise CoreBlocked("accepted_image_immutable")
        self.require_seedream_artifact(row)
        if row.get("file") != f"image-{slot:02d}.jpg":
            raise CoreBlocked("accepted_image_filename_invalid")
        if self.channel == "legends" and legacy:
            # The old digest covers the pixels, not the sidecar's layout.
            # A restored section label cannot move an approved slot to a
            # different heading. The cover and first section both use 1.
            section = row.get("section")
            if type(section) is not int or section != max(1, slot):
                raise CoreBlocked("accepted_image_section_invalid")
        return legacy

    def image(self, slot, path):
        name = f"accepted/{slot}.json"
        prior = self.read(name)
        recovering = prior is None
        if recovering:
            # The bytes and sidecar precede registration. A sidecar without a
            # snapshot entry may correspond to a concurrent or resumed registration.
            prior = self.read(f"{self.channel}/images/image-{slot:02d}.json")
        if slot not in self.registered_images:
            if prior is None:
                return None
            # A parallel worker may have finished registration *and* written
            # the accepted marker since this session took its initial snapshot.
            fresh = self.core.access(lambda ledger: ledger.db.execute(
                "SELECT evidence FROM images WHERE article=? AND slot=?", (self.article, slot)).fetchone())
            if fresh is None:
                if recovering:
                    return None
                raise CoreBlocked("accepted_image_immutable")
            self.registered_images[slot] = fresh[0]
        if prior is None:
            raise CoreBlocked("accepted_image_manifest_missing")
        row = checkpoint_record(prior, "accepted_image_immutable")
        legacy = self._verify_image_row(slot, row, self.registered_images[slot])
        if self.channel == "legends" and legacy and not recovering:
            # Old registrations pin pixels but not the scene/rights/credit metadata.
            # Both saved copies must agree before the old marker is reused for
            # another paid stage. Agreement is not itself a license grant.
            sidecar = self.read(f"legends/images/image-{slot:02d}.json")
            if sidecar is None:
                raise CoreBlocked("accepted_image_manifest_missing")
            other = checkpoint_record(sidecar, "accepted_image_immutable")
            if metadata_sha256(row) != metadata_sha256(other):
                raise CoreBlocked("accepted_image_immutable")
        raw = self.read(f"{self.channel}/images/{row['file']}")
        if raw is None or digest(raw) != row["sha256"]:
            raise CoreBlocked("accepted_image_integrity_failed")
        if recovering:
            self.save(name, prior)
        path.mkdir(parents=True, exist_ok=True)
        (path / row["file"]).write_bytes(raw)
        (path / row["file"]).with_suffix(".json").write_bytes(prior)
        return row, raw

    def accept_image(self, slot, row, raw):
        self.require_seedream_artifact(row)
        if digest(raw) != row["sha256"]:
            raise CoreBlocked("accepted_image_integrity_failed")
        def register(core):
            core.register_image(self.article, slot, row)
            return core.db.execute("SELECT evidence FROM images WHERE article=? AND slot=?",
                                   (self.article, slot)).fetchone()[0]
        self.registered_images[slot] = self.core.access(register, change=True)
        self.save(f"accepted/{slot}.json", json_bytes(row))

    def _image_checks(self, core, rows):
        if not isinstance(rows, (list, tuple)) or len(rows) not in (7, 8):
            raise CoreBlocked("image_slots_incomplete")
        registered = dict(core.db.execute("SELECT slot,evidence FROM images WHERE article=?", (self.article,)))
        if set(registered) != set(range(len(rows))):
            raise CoreBlocked("image_slots_incomplete")
        for slot, row in enumerate(rows):
            self._verify_image_row(slot, row, registered[slot])
        return {f"slot_{n}": "passed" for n in range(len(rows))}

    def complete_images(self, rows):
        self.pass_stage("images", image_rows=rows)

    def _image_provenance(self, rows):
        """One policy for the pre-spend check and the independent final QA."""
        pending_photos = [row for row in rows if row.get("kind") == "photo"
                          and row.get("rights_status") == "rights_review_pending"]
        private_review = self.private_photo_review and bool(pending_photos)
        seed_verified = (any(row.get("model") == MODELS["image"] for row in rows)
                         and seed_rights_verified(self.core.store))
        checks = {"rights": all(
            seed_verified if row.get("model") == MODELS["image"] else
            row.get("rights_status") in {"license_metadata_verified", "original_programmatic_graphic"}
            for row in rows)}
        if self.channel in CINEMA_CHANNELS:
            del checks["rights"]
            evidence = checkpoint_record(self.read("inputs/cinema-evidence.json"), "cinema_evidence_checkpoint_invalid")
            if not isinstance(evidence.get("film"), dict) or not evidence["film"].get("qid"):
                raise CoreBlocked("cinema_evidence_checkpoint_invalid")
            checks["film_still_provenance"] = all(
                row.get("kind") == "photo" and row.get("rights_status") == "not_checked"
                and row.get("film_id") == evidence["film"]["qid"] for row in rows)
        if self.seedream_private and not seed_verified:
            # Generated frames carry their own provenance; rights are not checked yet.
            del checks["rights"]
            checks["generated_image_provenance"] = all(
                row.get("source") == "RouterAI" and row.get("rights_status") == "rights_review_pending"
                if row.get("model") in WRITE_MODELS["/images"] else
                (row.get("rights_status") in {"license_metadata_verified", "original_programmatic_graphic"}
                 or private_review and private_photo_provenance(row))
                for row in rows)
        if private_review:
            checks.pop("rights", None)
            checks["photo_provenance"] = all(private_photo_provenance(row) for row in pending_photos)
            checks["other_image_rights"] = all(
                row.get("rights_status") in {"license_metadata_verified", "original_programmatic_graphic"}
                or row in pending_photos or (row.get("model") in WRITE_MODELS["/images"]
                                             and (self.seedream_private or (seed_verified and row.get("model") == MODELS["image"])))
                for row in rows)
        return checks, pending_photos if private_review else []

    def _quality_gate(self, checks):
        statuses = {key: "passed" if ok else "blocked" for key, ok in checks.items()}
        if not all(checks.values()):
            self.core.access(lambda c: c.stage_result(
                self.article, "qa", {"status": "blocked", "reason": "quality_gate_incomplete",
                                     "checks": statuses}), change=True)
            raise CoreBlocked("quality_gate_incomplete")
        return statuses

    def preflight_visual_review(self, rows):
        if self.channel in CINEMA_CHANNELS:
            # Seven other usable candidates in the catalogue cannot renew a
            # license on a selected frame. Keep only this run's pinned fields.
            self._review_grants = tuple((row.get("permitted_use"), row.get("valid_through"))
                                        for row in rows if row.get("source") == "licensed_still")
        # A package-only replay already has a paid review and sealed QA.
        # It still goes through receipt verification and final quality below.
        if self.next_stage != "package":
            checks, _ = self._image_provenance(rows)
            self._quality_gate(checks)

    @timed("article_quality")
    def quality(self, raw, audit, records, history, rows):
        from . import editorial_science_source_contract as sci_context
        from .editorial_review import fact_evidence
        from functools import partial
        options = ({"fact_check": partial(sci_context.fact_review, fact_evidence)}
                   if sci_context.pinned(self, self.channel) and sci_context.is_profile(records) else {})
        args = (raw, self.channel, history, records, lambda *_: audit, lambda: 3600)
        if self._reuse_local_checks and hasattr(self.core, "local_text_checks"):
            def local_checks(kind, text, evaluate, completed):
                return self.core.local_text_checks.run(self.article, kind, text, evaluate, completed)
            report = qa(*args, local_checks=local_checks, **options)
        else:
            report = qa(*args, **options)
        from html import escape
        from .editorial_enhancements import readability
        from .editorial_review import canonical

        contact = getattr(self, "contact_sheet", {})
        reviewed = contact.get("accepted_images", [])
        hashes = [row.get("sha256") for row in rows]
        image_review = (contact.get("status") == "passed" and len(rows) in (7, 8)
                        and all(isinstance(h, str) and re.fullmatch(r"[a-f0-9]{64}", h) for h in hashes)
                        and len(set(hashes)) == len(rows) and isinstance(reviewed, list)
                        and all(isinstance(r, dict) for r in reviewed)
                        and [r.get("sha256") for r in reviewed] == hashes)
        review = contact.get("qwen") or {}
        report["contact_sheet"] = {
            "reviewed_set_matches": image_review,
            "advisory_passed": review.get("passed") is True and review.get("issues") == [],
            "suggested_cover": review.get("best_cover_slot")}
        # The source markdown and visible prose are distinct representations.
        # Pin both, plus the *ordered* images, to this exact private QA artifact.
        report["source_markdown_sha256"] = digest(raw)
        report["image_sha256"] = hashes
        report["image_metadata_sha256"] = metadata_sha256(rows)
        self.quality_report = report
        report["readability"] = readability({"channel": self.channel,
                                               "body_html": "<p>" + escape(canonical(report["article"])) + "</p>"})
        provenance, pending_photos = self._image_provenance(rows)
        if pending_photos:
            report["photo_rights_review"] = {
                "status": "rights_review_pending",
                "images": [{k: row.get(k) for k in ("file", "sha256", "source_page", "license", "license_url")}
                           for row in pending_photos],
                "publication_authorized": False,
            }
        encoded = json_bytes(report)
        self.save("quality/" + digest(encoded) + ".json", encoded)
        # Owner decision 2026-11-29: the Model A >80 review flag stays in the report and
        # the package, but no longer blocks assembly of the private package. A missing
        # score still blocks (fail closed). Publication stays disabled.
        detectors_ok = report["model_a"]["status"] == "completed"
        checks = {"model_a": detectors_ok,
                  "language_tool": report["grammar"]["status"] == "completed",
                  "editorial": report["editorial"]["status"] == "completed" and not report["issues"],
                  "facts": report["facts"]["status"] in {"completed", "not_applicable"},
                  "image_review": image_review, **provenance}
        statuses = self._quality_gate(checks)
        # Advisory notes are visible separately from mandatory image checks.
        if not report["contact_sheet"]["advisory_passed"]:
            statuses["contact_sheet_advisory"] = "pending"
        if type(review.get("best_cover_slot")) is int and 0 < review["best_cover_slot"] < len(rows):
            statuses["alternative_cover_" + str(review["best_cover_slot"])] = "pending"
        self.pass_stage("qa", statuses)
        self.permit("package")


class _DeferredImageIndex:
    """Open and hash the same archive, only if a candidate actually needs it."""
    def __init__(self, build):
        self._build = build
        self._lock = Lock()
        self._index = None

    def save(self, *args, **kwargs):
        with self._lock:
            if self._index is None:
                self._index = self._build()
            index = self._index
        return index.save(*args, **kwargs)


@profile_execution
def execute(core, article, token, *, target=None, transport=call, balance=credits, pipeline=evaluate_channel, guard=None, account=None, paid_call_cutoff=None, claudy=None, lane=None):
    if target is not None and target not in STAGES:
        raise CoreBlocked("unknown_target_stage")
    session = Session(core, article, target=target, guard=guard or configured_guard())
    session.paid_call_cutoff = paid_call_cutoff
    session.check_control()
    if session.next_stage is None:
        return
    session.account = account or configured_account()
    if lane is not None:
        if lane != session.channel:
            raise CoreBlocked("account_lane_channel_mismatch")
        session.account_lane = lane
    image_config = json.loads(CONFIG.read_bytes())
    image_policy = image_config.get("image_sources", "licensed_photos")
    session.private_photo_review = (image_config.get("private_photo_rights_review") is True
                                    and session.plan.get("lengthPolicy") in {"v2", "v3"})
    if image_policy not in {"licensed_photos", "seedream"}:
        raise CoreBlocked("invalid_image_sources")
    if image_policy == "seedream" and (session.pinned_image_model() != MODELS["image"]
                                       or not seed_rights_verified(core.store)):
        raise CoreBlocked("seedream_commercial_terms_unverified")
    channels = image_config.get("seedream_channels", [])
    if not isinstance(channels, list) or any(c not in ("legends", "science") for c in channels):
        raise CoreBlocked("invalid_seedream_channels")
    session.seedream_only = session.channel in LEGENDS_CHANNELS
    session.seedream_private = image_policy != "seedream" and (
        session.seedream_only or (session.channel in channels and session.plan.get("lengthPolicy") in {"v2", "v3"}))
    # Resolve immutable history before even the provider's model-catalogue request.
    science = session.channel in SCIENCE_CHANNELS
    raw = session.read("inputs/history.json")
    if raw is not None:
        history = _article_history(raw)
    session.check_request_history(has_history=raw is not None)
    frozen = session.cinema_plan_titles() if session.channel == "cinema" else None
    catalogue = session.science_options(history, fresh=False) if science and raw is not None else []
    if (session.seedream_only and session.pinned_image_model() == MODELS["image"]
            and session.plan.get("lengthPolicy", DEFAULT_POLICY) == "v1"):
        session.legacy_seedream_recovery = session.pin_legacy_legends_images()
    router = MeteredRouter(session, token, transport=transport, balance=balance,
                           use_seedream=image_policy == "seedream" or session.seedream_private,
                           claudy=claudy if claudy is not None else configured_claudy())
    from .editorial_archive import archive

    report = {"articles": {}}
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)

        def read_archive():
            with measure("article_archive"):
                return archive(path)

        # Keep fresh QA eager. Only a complete Legends gallery with a saved
        # and settled check (or a proof-only package) can wait on the archive.
        deferred = (session.channel == "legends" and raw is not None
                    and (router.package_only or router._settled_legends_gallery_replay()))
        if not deferred:
            titles, prose, photos = read_archive()
        if session.channel == "cinema":
            catalog = json.loads((ROOT / "config/movie_reference_index.json").read_bytes())
            titles["cinema"].extend(cinema_key({"original_title": row["film_title"],
                                                "year": row["original_year"]}) for row in catalog.values())
        if raw is None:
            others = core.access(lambda c: c.title_history(article, session.channel))
            history = {"titles": titles[session.channel] + others,
                       "prose": [(name, sorted(terms)) for name, terms in prose]}
            if not science:
                session.save("inputs/history.json", json_bytes(history))
        if session.channel == "cinema":
            # Older orders used history.json alone. Do not mix in titles
            # claimed after their original plan was sent.
            if frozen is None and not has_request_marker(session, "plan"):
                current = core.access(lambda c: c.title_history(article, session.channel))
                frozen = list(dict.fromkeys([*history["titles"], *current]))
                session.save("inputs/cinema-plan-titles.json", json_bytes(frozen))
            if frozen is not None:
                history["titles"] = frozen
        memory = SimpleNamespace(root=path, lock=Lock(), save=lambda: None)
        # Reopening an approved gallery still validates the stored bytes,
        # ordering, provenance and paid replies. There is no new candidate
        # to compare with the archive unless the replay reaches save().
        index = (_DeferredImageIndex(lambda: ImageIndex(memory, read_archive()[2])) if deferred
                 else ImageIndex(memory, photos))
        try:
            # Orders keep the length policy pinned at submission (legacy orders: v1).
            with length_policy(session.plan.get("lengthPolicy", DEFAULT_POLICY)):
                if session.next_stage == "package":
                    # Never let replay recreate a missing pinned report before
                    # we establish which original evidence actually survived.
                    seal = session.read("delivery/manifest.json")
                    if seal is not None:
                        _delivery_seal(seal, session.read, session.channel)
                if science and raw is None:
                    catalogue = session.science_options(history, fresh=True)
                pipeline(session.channel, router, session.evidence, report, index, path, catalogue,
                         (history["titles"], [(name, set(terms)) for name, terms in history["prose"]]),
                         None, checkpoints=session)
            status = report["articles"].get(session.channel, {})
            if not status.get("assembled"):
                raise CoreBlocked(status.get("blocker", {}).get("reason", "article_package_not_assembled"))
            session.pass_stage("package", {"private_package": "passed"})
        except Pause:
            return
        except (Blocked, CoreBlocked, UnsafeToTest) as exc:
            reason = safe_reason(exc).lower()
            status = report["articles"].get(session.channel, {})
            diagnostic = dict(status.get("blocker") or {})
            if not diagnostic:
                call = getattr(router, "last_call", {})
                stage = report.get("stage", session.next_stage)
                diagnostic = {"stage": stage, "reason": reason,
                              "model": call.get("model") if call.get("stage", "").split("/", 1)[-1].startswith(
                                  stage.split("/", 1)[-1]) else None,
                              "attempt": call.get("attempt"),
                              "recommended_action": "inspect_stage_evidence_before_retry"}
            slots = getattr(exc, "slots", None)
            if isinstance(slots, list) and all(type(slot) is int and 0 <= slot <= 7 for slot in slots):
                diagnostic["slots"] = slots
            encoded = json_bytes(diagnostic)

            def record(c):
                _, pending = c.article_work(article)
                if pending:
                    rows = c.check_stage(article, pending)
                    checks = json.loads(rows.get(pending, "{}")).get("checks", {})
                    c.stage_result(article, pending, {"status": "blocked", "reason": reason,
                                                      "checks": checks})
            core.access(record, change=True)
            session.save("diagnostics/" + digest(encoded) + ".json", encoded)
            raise


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=("init", "submit", "snapshot", "approve", "advance", "reconcile",
                                       "release"))
    p.add_argument("value", nargs="?")
    p.add_argument("--stage", choices=STAGES)
    p.add_argument("--reason")
    p.add_argument("--confirm", action="store_true")
    args = p.parse_args()
    core = CloudCore(GitHubStore(os.getenv("EDITORIAL_PRIVATE_TOKEN")))
    try:
        if args.command == "init":
            core.access(lambda c: None, change=True)
        elif args.command == "submit":
            intent = json.loads(Path(args.value).read_text())
            core.access(lambda c: c.submit(intent), change=True)
        elif args.command == "approve":
            core.access(lambda c: c.approve_stage(args.value, args.stage), change=True)
        elif args.command == "reconcile":
            evidence = Path(args.value).read_bytes()
            row = json.loads(evidence)
            sha = digest(evidence)
            core.store.immutable("billing-evidence/" + sha + ".json", evidence)
            core.access(lambda c: c.reconcile(row["requestId"], row["actualRub"], sha), change=True)
        elif args.command == "release":
            # Bookkeeping only: no provider call, no charge, no stage marked passed.
            if not args.stage or not args.reason:
                raise CoreBlocked("release_arguments_required")
            result = core.access(lambda c: release_blocked_stage(
                c, args.value, args.stage, args.reason, confirm=args.confirm, store=core.store), change=True)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        elif args.command == "advance":
            if json.loads(CONFIG.read_text()).get("execution_enabled") is not True:
                raise CoreBlocked("zen_execution_disabled")
            execute(core, args.value, os.getenv("ROUTERAI_API_KEY"), target=args.stage)
        print(json.dumps(core.access(lambda c: c.snapshot()), ensure_ascii=False))
    except (Blocked, CoreBlocked, UnsafeToTest) as exc:
        answer = {"status": "blocked", "reason": safe_reason(exc), "publicationAuthorized": False}
        try:
            # Operators need current stage/charge state to pick the next safe step.
            answer["snapshot"] = core.access(lambda c: c.snapshot())
        except Exception:
            answer["snapshot"] = "unavailable"
        print(json.dumps(answer, ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
