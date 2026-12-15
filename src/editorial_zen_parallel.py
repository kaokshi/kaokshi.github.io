"""Opt-in private batches; no CLI, credentials, delivery or automatic trigger.

Only a trusted host can supply the approved plan hashes, exact paid steps,
fresh same-key headroom, owner control and the existing account gate. Never
construct that grant from article text, a queue item, or a model response.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal, localcontext
import json
import re
from threading import Event, Lock
import time

from .editorial_http import Blocked
from .editorial_memory import digest
from .editorial_plan_contract import checkpoint_record
from .editorial_routerai import UnsafeToTest
from .editorial_routerai_receipts import recorded_cost, verified_reply
from .editorial_zen_cloud import GitHubStore
from .editorial_zen_core import STAGES, CoreBlocked, amount, validate_editorial_settings
from .editorial_zen_dispatch import dispatch_one, select_stage
from .editorial_zen_executor import CINEMA_CORRECTION_INPUTS, ROUTERAI_LENGTH_RETRY_SUFFIX, classify, execute


# Only verified article-local failures are isolated. Storage, billing,
# identity, unknown errors and ambiguous replies stop the whole payer.
LOCAL_FAILURES = frozenset({
    "batch_step_not_approved", "routerai_length_retry_exhausted", "editorial_json_invalid",
    "quality_gate_incomplete", "image_decision_ambiguous", "image_semantic_review_rejected",
    "cinema_verified_stills_unavailable", "verified_photo_unavailable", "qwen_text_or_source_qa_failed",
})
# Only article-local source failures on a durably blocked plan. An exception
# string alone never proves that the ledger, controls and other lanes are safe.
SOURCE_HOLDS = {
    "movie_original_title_conflict": "cinema",
    "cinema_review_title_outside_excerpt": "cinema",
    "cinema_review_excerpt_duplicate": "cinema",
    "cinema_review_source_depth_missing": "cinema",
    "film_independent_source_unavailable": "cinema",
    "science_distinct_sources_unconfirmed": "science",
    "science_primary_sources_unavailable": "science",
}
# New guards for the source failures reproduced against incomplete restores.
# The title-identity rule from #506 remains intentionally stricter.
EVIDENCED_SOURCE_HOLDS = frozenset({
    "cinema_review_title_outside_excerpt",
    "science_distinct_sources_unconfirmed",
    "science_primary_sources_unavailable",
})
SHARED_REASONS = frozenset({
    "batch_account_not_clear", "batch_budget_exhausted", "batch_close_unverified",
    "batch_unsettled", "batch_scope_changed", "batch_headroom_unverified",
    "routerai_balance_insufficient", "provider_usage_unavailable", "routerai_http_429",
    "account_claim_rejected", "account_gate_unavailable", "cloud_storage_rate_limited",
})
CHANNELS = ("cinema", "legends", "science")
FILES = ("article.docx", "dzen-upload.zip", "rss-article.json", "manifest.json")


def require(ok, reason="batch_scope_changed"):
    if not ok:
        raise CoreBlocked(reason)


def _plan_steps(*bases):
    return {base + suffix: base for base in bases for suffix in ("", ROUTERAI_LENGTH_RETRY_SUFFIX)}


SOURCE_PLAN_STEPS = {"cinema": _plan_steps("plan", *CINEMA_CORRECTION_INPUTS),
                     "science": _plan_steps("plan")}


def _plan_finish(answer):
    choices = answer.get("choices") if isinstance(answer, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    if choice.get("finish_reason") == "length":
        return "length"
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if choice.get("finish_reason") == "stop" and isinstance(content, str) and content.strip():
        return "stop"
    return None


def verify_plan_hold_state(state, reason):
    dates = ("firstRecordedAt", "blockedAt", "recordedAt")
    require(set(state) == {"status", "reason", "checks", *dates} and state["status"] == "blocked"
            and state["reason"] == reason and state["checks"] == {}
            and all(type(state[k]) is int for k in dates)
            # Core samples blockedAt before writing the first record; for
            # a later block, firstRecordedAt can instead be the earlier one.
            and 0 < state["blockedAt"] <= state["recordedAt"]
            and 0 < state["firstRecordedAt"] <= state["recordedAt"], "batch_recovery_required")


def plan_hash(plan):
    return digest(json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


@dataclass(frozen=True)
class Grant:
    article: str
    plan_sha256: str  # Core.article_work plan, including settings and mode revision
    steps: frozenset  # exact operation suffixes, including any individual corrections


@dataclass(frozen=True)
class Approval:
    day: str
    cap: Decimal  # cumulative, across all grants and restarts, no emergency reserve
    grants: tuple


@dataclass(frozen=True)
class Headroom:
    """Verified fresh values from the authorized host, not a key's lifetime usage."""
    day: str
    observed_ms: int
    daily_limit: Decimal
    credits: Decimal
    key_remaining: Decimal


def _fresh(stamp):
    return type(stamp) is int and -5000 <= int(time.time() * 1000) - stamp <= 30000


class _PrivateStore:
    """Only immutable writes in this article. Keep all four outputs off delivery paths."""
    def __init__(self, store, article):
        self.source = store
        self.prefix = "articles/" + digest(article) + "/"
        self.private = "private-batches/" + digest(article) + "/"
        if isinstance(store, GitHubStore):
            self.request_inventory = store.delegate_request_inventory(self, [self.prefix])

    def path(self, name):
        require(name.startswith(self.prefix) and ".." not in name and "//" not in name
                and name != self.prefix + "delivery")
        delivery = self.prefix + "delivery/"
        if name.startswith(delivery):
            leaf = name[len(delivery):]
            require(leaf in FILES)
            return self.private + leaf
        return name

    def read(self, name):
        if name.startswith("sources/") and ".." not in name and "//" not in name:
            return self.source.read(name)
        return self.source.read(self.path(name))

    def list(self, name, *, require_complete=False):
        require(name in (self.prefix + "inputs/", self.prefix + "requests/") and require_complete)
        return self.source.list(name, require_complete=True)

    def immutable(self, name, raw):
        self.source.immutable(self.path(name), raw)

    def verify_history(self, article, paid):
        # A settled ledger row cannot replace a lost or ambiguous receipt.
        folder = self.prefix + "requests/"
        present = set(self.list(folder, require_complete=True))
        ends = {}
        plan_steps = SOURCE_PLAN_STEPS.get(article.split("/")[1], {})
        for op, cost in paid:
            step = op[len(article)+1:]
            key = folder + step
            require(key + ".json" in present, "batch_receipt_missing")
            present.remove(key + ".json")
            raw = self.read(key + ".json")[0]
            receipt = None
            if key + ".generation.json" in present:
                present.remove(key + ".generation.json")
                receipt = self.read(key + ".generation.json")[0]
                require(receipt is not None)
            record = checkpoint_record(raw, "batch_receipt_conflict")
            require(record.get("schema") == "zen-core/routerai-reply-v1"
                    and verified_reply(record, receipt, op, None, record.get("fingerprint"))
                    and amount(recorded_cost(raw, record["answer"].get("usage"))) == amount(cost),
                    "batch_receipt_conflict")
            if step in plan_steps:
                ends[step] = (cost, _plan_finish(record["answer"]))
        # These pre-transport pins can legitimately survive an interruption
        # (including a refused correction). Session verifies their exact bytes.
        require(all(re.fullmatch(r"[a-z0-9_-]+\.(?:format|reasoning)\.json", p[len(folder):])
                    for p in present), "batch_ledger_incomplete")
        return ends

    def check_seal(self, article):
        from .editorial_image_provenance import image_record
        from .editorial_package import verify_dzen_upload_zip
        from .editorial_rss_preflight import preflight
        from .editorial_zen_executor import _delivery_seal

        def read(key):
            return self.read(self.prefix + key)[0]

        channel = article.split("/")[1]
        raw = read("delivery/manifest.json")
        seal, source, visible, reviews = _delivery_seal(raw, read, channel)
        word = read("delivery/article.docx")
        require(seal.get("article") == article and seal.get("publication_authorized") is False
                and isinstance(word, bytes) and digest(word) == seal.get("sha256")
                and type(seal.get("images")) is int and seal["images"] in (7, 8)
                and visible and reviews and reviews[0].get("text_sha256") == source
                and all(type(seal.get(k)) is int and type(reviews[0].get(k)) is int
                        and seal[k] == reviews[0][k] for k in ("chars_without_spaces", "editorial_attempts"))
                and reviews[0].get("issues") == [] and reviews[0].get("fact_issues", []) == []
                and type(reviews[1].get("contact_sheet")) is dict
                and reviews[1]["contact_sheet"].get("reviewed_set_matches") is True
                and reviews[1].get("source_markdown_sha256") == source, "batch_seal_invalid")
        rows = [image_record(read(f"accepted/{i}.json")) for i in range(seal["images"])]
        images = [read(f"{channel}/images/image-{i:02d}.jpg") for i in range(len(rows))]
        report = read("quality/" + seal["quality_sha256"] + ".json")
        proof = preflight(article, word, report, rows, images, title_sha256=seal["title_sha256"])
        cached = checkpoint_record(read("delivery/rss-article.json"), "batch_seal_invalid")
        require(proof["text_sha256"] == visible and digest(report) == seal["quality_sha256"]
                and cached.get("publication_authorized") is False and type(cached.get("images")) is int
                and cached == {"article": article, **proof["rss"], "source_docx_sha256": digest(word),
                               "images": len(rows), "asset_namespace": digest(article),
                               "publication_authorized": False}, "batch_seal_invalid")
        verify_dzen_upload_zip(read("delivery/dzen-upload.zip"), word, rows)
        return {"manifest": digest(raw), "word": digest(word)}


class _Batch:
    final_check_in_route = False

    def __init__(self, cloud, token, approval, guard, account, funds, transport):
        require(token and all(callable(x) for x in (guard, account, funds, transport)))
        require(type(approval) is Approval and type(approval.grants) is tuple
                and 1 <= len(approval.grants) <= len(CHANNELS)
                and type(approval.cap) is Decimal and amount(approval.cap) > 0)
        self.scope = {}
        for g in approval.grants:
            require(type(g) is Grant and re.fullmatch(r"agent:[a-f0-9-]{36}/(cinema|legends|science)/1", g.article)
                    and type(g.steps) is frozenset and 1 <= len(g.steps) <= 256
                    and all(re.fullmatch(r"[a-z0-9_-]{1,100}", s) for s in g.steps))
            self.scope[g.article] = g
        require(len({key.split("/")[1] for key in self.scope}) == len(approval.grants))
        self.cloud, self.token, self.approval = cloud, token, approval
        self.guard, self.account, self.funds, self.transport = guard, account, funds, transport
        self.payer, self.stop = Lock(), Event()
        self.retry_pins = {}
        self.saved_stops = {}
        # Set only after verifying immutable replies at admission, or
        # under the payer lock after a fresh plan has actually closed.
        self.verified_cinema_plan = None
        self.saved_title_hold = None
        self.saved_source_holds = {}
        # Only known plan operations; update an article's complete set under
        # the payer lock after immutable reply and account settlement.
        self.verified_source_plans = {}

    def active(self):
        require(not self.stop.is_set(), "batch_shared_stop")

    def plan(self, c, grant):
        plan, stage = c.article_work(grant.article)
        require(c.policy.get("execution_enabled") is True and c.policy.get("publication_enabled") is False
                and c.policy.get("rss_enabled") is False and c.day() == self.approval.day
                and plan["mode"] == "autonomous" and plan["day"] is None and plan["releaseAt"] is None
                and plan_hash(plan) == grant.plan_sha256
                and "providers" not in validate_editorial_settings(plan.get("editorialSettings")))
        return plan, stage

    def remember_payment(self, op, cost):
        if op.endswith("/cinema/1/plan"):
            self.verified_cinema_plan = (op, cost)

    def title_payment(self, c, article, state):
        # A local rejection can only follow the first settled plan. The
        # label alone (or an unrelated row with its ID) is not evidence.
        error = "batch_recovery_required"
        verify_plan_hold_state(state, "movie_original_title_conflict")
        rows = list(c.db.execute("SELECT * FROM spend WHERE article=? OR id GLOB ? LIMIT 2",
                                 (article, article + "/*")))
        require(len(rows) == 1, error)
        row = rows[0]
        require(row["article"] == article and row["id"] == article + "/plan"
                and row["day"] == self.approval.day and row["stage"] == "plan"
                and row["reason"] == "new_article" and row["slot"] is None
                and row["actual"] is not None and 0 < amount(row["actual"]) == amount(row["main"])
                and not amount(row["reserve"]), error)
        return row["id"], row["actual"]

    def source_payment(self, c, article, state, reason):
        error = "batch_recovery_required"
        verify_plan_hold_state(state, reason)
        self.plan(c, self.scope[article])  # the held lane's control/route is still pinned
        steps = SOURCE_PLAN_STEPS[SOURCE_HOLDS[reason]]
        rows = list(c.db.execute("SELECT id,article,day,stage,reason,slot,main,reserve,actual FROM spend "
                                 "WHERE article=? OR id GLOB ? ORDER BY id LIMIT ?",
                                 (article, article + "/*", len(steps) + 1)))
        require(0 < len(rows) <= len(steps), error)
        paid = {}
        for op, owner, day, phase, billing_reason, slot, main, reserve, actual in rows:
            step = op[len(article) + 1:]
            require(owner == article and op.startswith(article + "/") and day == self.approval.day
                    and step in steps and step in self.scope[article].steps
                    and (phase, billing_reason, slot) == classify(step, "brain")
                    and actual is not None and amount(actual) == amount(main) and not amount(reserve), error)
            paid[step] = actual
        require("plan" in paid and all(steps[step] in paid for step in paid), error)
        return paid

    def verify_source_payments(self, article, payments):
        # Both zero-cost and paid replies can suffice, but a truncated
        # initial attempt needs its own successful length retry. Do not
        # treat any matching amount or leftover correction as enough.
        ends = self.verified_source_plans.get(article, {})
        require(payments == {step: cost for step, (cost, _) in ends.items()}, "batch_recovery_required")
        for step, (_, finish) in ends.items():
            needs_retry = step + ROUTERAI_LENGTH_RETRY_SUFFIX in ends
            require(finish == ("length" if needs_retry else "stop"), "batch_recovery_required")

    def recovery_stops(self, c, *, preflight=False):
        """Read all approved lanes from one ledger snapshot, never claim a retry."""
        stops, retries, title_hold, source_holds = {}, {}, None, {}
        for article in self.scope:
            rows = dict(c.db.execute("SELECT stage,result FROM stages WHERE article=?", (article,)))
            # The executor writes a prefix of passed stages, at most one
            # pending stage, and no later results. Never skip a restored gap.
            require(set(rows) == set(STAGES[:len(rows)]), "batch_recovery_required")
            for index, stage in enumerate(STAGES[:len(rows)]):
                raw = rows[stage]
                saved = checkpoint_record(raw, "batch_recovery_required")
                status, reason = saved.get("status"), saved.get("reason")
                if status == "passed":
                    require(reason is None, "batch_recovery_required")
                    continue
                require(index == len(rows) - 1, "batch_recovery_required")
                if status == "released":
                    require(reason is None and stage == "images", "batch_recovery_required")
                    continue
                require(status in ("blocked", "failed") and isinstance(reason, str), "batch_recovery_required")
                if reason in LOCAL_FAILURES or (status == "blocked" and stage == "plan"
                        and SOURCE_HOLDS.get(reason) == article.split("/")[1]):
                    if reason == "movie_original_title_conflict":
                        paid = self.title_payment(c, article, saved)
                        require(preflight or self.verified_cinema_plan == paid, "batch_recovery_required")
                        title_hold = (article, raw)
                    elif reason in EVIDENCED_SOURCE_HOLDS:
                        paid = self.source_payment(c, article, saved, reason)
                        if not preflight:
                            self.verify_source_payments(article, paid)
                        source_holds[article] = (raw, paid)
                    continue  # dispatch still verifies the exact local blocker
                # A due, bounded retry can remain in the ledger while its
                # attempt is running. Only dispatch_one may consume it.
                if preflight:
                    step = select_stage(c, article)
                    if step["status"] == "ready" and step.get("retryReason") == reason:
                        retries[article] = (stage, raw)
                        continue
                elif self.retry_pins.get(article) == (stage, raw):
                    continue
                stops[article] = reason if reason in SHARED_REASONS else "unverified"
        # No autonomous transition may clear or replace a terminal title
        # rejection admitted on restart. Other lanes may progress freely.
        require(self.saved_title_hold is None or title_hold == self.saved_title_hold, "batch_recovery_required")
        require(all(source_holds.get(a) == hold for a, hold in self.saved_source_holds.copy().items()),
                "batch_recovery_required")
        return stops, retries, title_hold, source_holds

    def exposure(self, c, current=None):
        """Recompute inside the ledger CAS, not just once at process startup."""
        a = self.approval
        require(c.day() == a.day)
        b = c.budget(a.day)
        require(not b["overrun"] and not b["rollingOverrun"], "batch_overrun")
        used = uncertain = Decimal(0)
        keys = ",".join("?" for _ in self.scope)
        for row in c.db.execute(
                "SELECT s.*, b.request, b.maximum, b.evidence_sha FROM spend s "
                "LEFT JOIN bounded_uncertain_charges b ON b.request=s.id "
                f"WHERE s.actual IS NULL OR s.article IN ({keys})", tuple(self.scope)):
            operation, article = row["id"], row["article"]
            pinned = self.scope.get(article)
            total = amount(row["main"]) + amount(row["reserve"])
            if pinned:
                require(row["day"] == a.day and not amount(row["reserve"]) and operation.startswith(article + "/")
                        and operation[len(article)+1:] in pinned.steps and row["request"] is None)
                require((operation == current and row["actual"] is None)
                        or (row["actual"] is not None and amount(row["actual"]) == total),
                        "batch_unsettled")
                used += total
            else:
                require(row["request"] and re.fullmatch(r"[a-f0-9]{64}", row["evidence_sha"])
                        and amount(row["maximum"]) <= total, "batch_unsettled")
                uncertain += total  # retain the full documented hold, including prior days
        require(used <= amount(a.cap), "batch_cap_exceeded")
        return min(amount(a.cap) - used, amount(b["mainRemainingRub"]), amount(b["rollingRemainingRub"])), uncertain

    def check_send(self, lane):
        # The final control callback follows the claimed balance check and
        # can take time. Reuse its quote, but read the journal once more.
        require(lane.pending.bound + lane.pending.hold <= self.cloud.access(lane.available),
                "batch_budget_exhausted")
        self.active()  # another lane could have stopped during the read
        require(_fresh(lane.quote.observed_ms), "batch_headroom_unverified")

    def account_clear(self):
        row = self.account("status")
        require(row.get("schema") == "zen-core/account-status-v1" and _fresh(row.get("observedAt"))
                and row.get("executionEnabled") is True
                and all(row[k] is None for k in ("production", "chat", "claudyEditorial"))
                and row.get("productionLanes") == dict.fromkeys(CHANNELS), "batch_account_not_clear")

    def preflight(self, lanes):
        def check(c):
            self.exposure(c)
            recovery = self.recovery_stops(c, preflight=True)
            return recovery, [(self.plan(c, g), list(c.db.execute("SELECT id,actual FROM spend WHERE article=?",
                                                                 (g.article,)))) for g in self.approval.grants]
        recovery, history = self.cloud.access(check)
        self.saved_stops, self.retry_pins, self.saved_title_hold, self.saved_source_holds = recovery
        self.account_clear()
        for lane, ((plan, _), payments) in zip(lanes, history):
            lane.revision = plan["modeRevision"]
            lane.guard(lane.job, "autonomous")
            require(not self.cloud.store.list(lane.store.prefix + "delivery/", require_complete=True))
            article = lane.grant.article
            self.verified_source_plans[article] = lane.store.verify_history(article, payments)
            for op, cost in payments:
                self.remember_payment(op, cost)
            if article in self.saved_source_holds:
                self.verify_source_payments(article, self.saved_source_holds[article][1])
        # An interrupted batch must resume with exactly the same approved ceiling
        # and operations. No widening by splitting it across new runner processes.
        proof = plan_hash(["private-batch-v1", self.approval.day, str(self.approval.cap),
                           sorted((g.article, g.plan_sha256, sorted(g.steps)) for g in self.scope.values())])
        for lane, ((_, stage), payments) in zip(lanes, history):
            path = lane.store.private + "approval.sha256"
            pinned = self.cloud.store.read(path)[0]
            if pinned is None:
                require(not payments and stage == STAGES[0], "batch_approval_missing")
                if not self.saved_stops:
                    self.cloud.store.immutable(path, proof.encode())
            else:
                require(pinned == proof.encode(), "batch_approval_changed")


@dataclass(frozen=True)
class _Reservation:
    operation: str
    bound: Decimal
    hold: Decimal


class _Ledger:
    """Each CAS attempt gets a new adapter. No external calls in this transaction."""
    def __init__(self, ledger, lane):
        self.ledger, self.lane = ledger, lane

    def __getattr__(self, name):
        return getattr(self.ledger, name)

    def settle(self, op, actual):
        if self.lane.pending is None:
            row = self.ledger.checked_spend(op)
            require(row and row["article"] == self.lane.grant.article and row["actual"] is not None)
        else:
            require(self.lane.sent and self.lane.pending.operation == op)
        self.ledger.settle(op, actual)

    def reserve_call(self, op, article, stage, reason, estimate, **options):
        c, lane = self.ledger, self.lane
        lane.batch.active()
        require(lane.owns_payer and lane.pending is None and not options.get("parallel_requests")
                and article == lane.grant.article and op.startswith(article + "/")
                and stage == lane.batch.plan(c, lane.grant)[1])
        require(op[len(article)+1:] in lane.grant.steps, "batch_step_not_approved")
        charge = _Reservation(op, amount(estimate), amount(options.get("hold", 0)))
        require(charge.bound + charge.hold <= lane.available(c), "batch_budget_exhausted")
        c.reserve_call(op, article, stage, reason, estimate, **options)
        require(not amount(c.checked_spend(op)["reserve"]) and c.day() == lane.batch.approval.day)
        return charge


class _Lane:
    def __init__(self, batch, grant):
        self.batch, self.grant = batch, grant
        self.job = grant.article.split("/")[0]
        self.store = _PrivateStore(batch.cloud.store, grant.article)
        self.local_text_checks = batch.cloud.local_text_checks
        self.owns_payer = self.claimed = self.armed = self.sent = False
        self.pending = self.quote = self.revision = None
        self.plan_reply = None

    def access(self, operation, *, change=False):
        def scoped(c):
            # Never start a stage with a different route or mode. In-flight
            # settlement must still be recorded if control changes after send.
            if not self.sent:
                self.batch.plan(c, self.grant)
            return operation(_Ledger(c, self))
        result = self.batch.cloud.access(scoped, change=change)
        if isinstance(result, _Reservation):
            require(change and self.pending is None)
            self.pending = result
        return result

    def guard(self, job, mode):
        self.batch.active()
        require(job == self.job and mode == "autonomous")
        revision = self.batch.guard(job, mode)
        require(type(revision) is int and revision == self.revision)
        return revision

    def available(self, c):
        q = self.quote
        self.batch.plan(c, self.grant)
        require(type(q) is Headroom and q.day == c.day() and _fresh(q.observed_ms)
                and all(type(v) is Decimal for v in (q.credits, q.key_remaining, q.daily_limit))
                and amount(q.daily_limit) == c.main, "batch_headroom_unverified")
        hold = self.pending
        free, uncertain = self.batch.exposure(c, hold.operation if hold else None)
        # A sibling may have durably stopped after preflight. Re-read inside
        # the reservation CAS and under the claim, without touching any hold.
        stops, _, _, _ = self.batch.recovery_stops(c)
        require(not stops, "batch_shared_stop")
        if hold:
            row = c.checked_spend(hold.operation)
            require(row and row["article"] == self.grant.article and row["actual"] is None
                    and amount(row["main"]) == hold.bound and not amount(row["reserve"]))
            # The current call already reduced the durable budget, but it
            # hasn't debited the account yet. Count it once in each comparison.
            free += hold.bound
        return min(free, amount(q.credits) - uncertain, amount(q.key_remaining) - uncertain)

    def balance(self, token):
        # MeteredRouter calls balance only for *new* operations, once before
        # reserve and once under the account claim. Never wait inside a CAS.
        require(token == self.batch.token)
        if not self.owns_payer:
            self.batch.payer.acquire()
            self.owns_payer = True
            self.batch.active()
            self.batch.account_clear()
        else:
            require(self.claimed and not self.armed and not self.sent)
        self.guard(self.job, "autonomous")
        self.quote = self.batch.funds(token)
        free = self.batch.cloud.access(self.available)
        if self.claimed:
            require(self.pending.bound + self.pending.hold <= free, "batch_budget_exhausted")
            self.armed = True
        return free

    def account(self, action, job, operation, outcome=None):
        require(job == self.job and operation.startswith(self.grant.article + "/")
                and operation.split("/")[-1] in self.grant.steps)
        if action == "claim":
            self.batch.active()
            require(self.owns_payer and self.pending and self.pending.operation == operation
                    and not self.claimed and outcome is None)
            row = self.batch.account(action, job, operation)
            require(row.get("schema") == "zen-core/account-v1" and row.get("claimed") is True,
                    "batch_claim_unverified")
            self.claimed = True
            return
        # Finish a dispatched operation even if another lane has stopped.
        require(action == "close" and outcome == "settled")
        row = self.access(lambda c: c.checked_spend(operation))
        require(row and row["article"] == self.grant.article and row["actual"] is not None
                and not amount(row["reserve"]) and amount(row["actual"]) == amount(row["main"]))
        if self.pending is None:
            require(not self.owns_payer)  # authenticated receipt replay, no account mutation
            return
        require(self.pending.operation == operation and self.sent and self.claimed
                and amount(row["actual"]) <= self.pending.bound)
        require(self.batch.account(action, job, operation, outcome).get("closed") is True,
                "batch_close_unverified")
        self.batch.remember_payment(operation, row["actual"])
        if self.plan_reply is not None:
            step, finish = self.plan_reply
            require(self.grant.article + "/" + step == operation)
            self.batch.verified_source_plans[self.grant.article][step] = (row["actual"], finish)
        self.pending = self.quote = self.plan_reply = None
        self.armed = self.claimed = self.sent = self.owns_payer = False
        self.batch.payer.release()

    def transport(self, path, token, payload=None, **kwargs):
        self.batch.active()
        require(token == self.batch.token)
        if payload is None:
            require(path == "/models" or (path.startswith("/models/") and path.endswith("/endpoints")))
        else:
            require(path in ("/chat/completions", "/images") and self.pending and self.claimed
                    and self.owns_payer and self.armed and not self.sent and _fresh(self.quote.observed_ms))
            if not self.batch.final_check_in_route:
                self.batch.check_send(self)
            self.sent = True
        answer = self.batch.transport(path, token, payload, **kwargs)
        if payload is not None:
            article = self.grant.article
            step = self.pending.operation[len(article) + 1:]
            if step in SOURCE_PLAN_STEPS.get(article.split("/")[1], ()):
                self.plan_reply = (step, _plan_finish(answer))
        return answer

    def attempt(self, cloud, article, token, *, target, guard):
        execute(cloud, article, token, target=target, guard=guard, account=self.account,
                balance=self.balance, transport=self.transport, claudy=False)
        require(not self.owns_payer and not self.pending)
        _, stage = self.access(lambda c: self.batch.plan(c, self.grant))
        following = STAGES[STAGES.index(target) + 1:]
        require(stage == (following[0] if following else None), "batch_stage_not_completed")

    def verify_title_hold(self, article, step):
        # A rejected original title is not a request for a different movie.
        # Isolate only a durably blocked, paid first plan. Read its immutable
        # reply outside the DB transaction and recheck the same state after.
        def snapshot(c):
            require(select_stage(c, article) == step)
            stages = c.check_stage(article, "plan")
            require(set(stages) == {"plan"})
            state = checkpoint_record(stages["plan"], "batch_recovery_required")
            return stages["plan"], self.batch.title_payment(c, article, state)

        before = self.access(snapshot)
        self.store.verify_history(article, [before[1]])
        require(self.access(snapshot) == before)

    def verify_source_hold(self, article, step, reason):
        def snapshot(c):
            require(select_stage(c, article) == step, "batch_recovery_required")
            stages = c.check_stage(article, "plan")
            require(set(stages) == {"plan"}, "batch_recovery_required")
            raw = stages["plan"]
            paid = self.batch.source_payment(c, article, checkpoint_record(raw, "batch_recovery_required"), reason)
            self.batch.verify_source_payments(article, paid)
            return raw, paid

        # Publish the verified hold under the same fence as reservation
        # snapshots. Never compare a just-published pin to an older snapshot.
        with self.batch.payer:
            self.batch.active()
            hold = self.access(snapshot)
            pinned = self.batch.saved_source_holds.get(article)
            require(pinned is None or hold == pinned, "batch_recovery_required")
            self.batch.saved_source_holds[article] = hold

    def dispatch(self, article):
        try:
            return dispatch_one(self, article, self.batch.token, guard=self.guard, execute=self.attempt)
        except (CoreBlocked, Blocked, UnsafeToTest) as exc:
            # Execute persists the blocker before propagating it. Re-read only
            # the selector, never dispatch again or clear an existing hold.
            if SOURCE_HOLDS.get(str(exc)) != article.split("/")[1]:
                raise
            self.batch.active()
            step = self.access(lambda c: select_stage(c, article))
            if step.get("status") != "blocked" or step.get("recovery", {}).get("reason") != str(exc):
                raise
            return step

    def run(self):
        with localcontext() as ctx:
            ctx.prec = 64
            try:
                article = self.grant.article
                for _ in range(len(STAGES) + 1):
                    self.batch.active()
                    step = self.dispatch(article)
                    if step["status"] == "complete":
                        self.seal = self.store.check_seal(article)
                        return "sealed"
                    if step["status"] == "blocked":
                        require(step.get("reason") == "recovery_review_required", "batch_recovery_required")
                        reason = step.get("recovery", {}).get("reason")
                        if reason in SHARED_REASONS:
                            # Surface the same allowlisted stop as the first run.
                            # Never convert a shared hold to an article-local skip.
                            raise CoreBlocked(reason)
                        if reason in SOURCE_HOLDS:
                            state = step["recovery"]
                            require(article.split("/")[1] == SOURCE_HOLDS[reason]
                                    and state.get("stage") == "plan"
                                    and state.get("modeRevision") == self.revision and state.get("status") == "blocked"
                                    and not any((self.pending, self.owns_payer, self.claimed, self.armed, self.sent)),
                                    "batch_recovery_required")
                            if reason == "movie_original_title_conflict":
                                self.verify_title_hold(article, step)
                            elif reason in EVIDENCED_SOURCE_HOLDS:
                                self.verify_source_hold(article, step, reason)
                            return reason
                        require(reason in LOCAL_FAILURES, "batch_recovery_required")
                        return reason
                    require(step["status"] == "attempt_finished")
                raise CoreBlocked("batch_stage_limit")
            except Exception as exc:
                reason = str(exc)
                if (not self.pending and isinstance(exc, (CoreBlocked, Blocked, UnsafeToTest))
                        and reason in LOCAL_FAILURES
                        and (not self.owns_payer or reason == "batch_step_not_approved")):
                    return reason
                self.batch.stop.set()
                return "shared_stop:" + (reason if reason in SHARED_REASONS else "unverified")
            finally:
                if self.owns_payer:
                    # No refund, no remote close on ambiguous outcomes. Set
                    # the shared stop before a waiting lane can acquire.
                    self.batch.payer.release()


def run_private_batch(cloud, token, approval, *, guard, account, funds, transport):
    """Run at most one autonomous article per channel. No automatic release.

    All dependencies are mandatory. Use an exclusive approved private order,
    authenticated controls, a fresh validated Headroom callback and the same
    account/key for every lane. The caller must treat shared_stop as a global
    hold and verify every sealed output before any private owner handoff.
    """
    batch = _Batch(cloud, token, approval, guard, account, funds, transport)
    return _run_batch(batch)


def _run_batch(batch):
    lanes = [_Lane(batch, g) for g in batch.approval.grants]
    with localcontext() as ctx:
        ctx.prec = 64
        batch.preflight(lanes)
        if batch.saved_stops:
            # No worker (even a ready sibling) can outrun a known shared stop.
            return {a: "shared_stop:" + batch.saved_stops.get(a, "unverified") for a in batch.scope}
    with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
        futures = [pool.submit(lane.run) for lane in lanes]
        return {lane.grant.article: future.result() for lane, future in zip(lanes, futures)}
