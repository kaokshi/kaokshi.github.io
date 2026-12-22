"""Bounded integration cycle. Intake can run without inference permissions."""
from functools import partial
import json
import os
from pathlib import Path
import re
import sys
from time import monotonic
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from document_delivery import deliver_documents
from dzen_transfer_delivery import deliver_single_articles
from intake_client import accept, build_receipt, drain, pull, push_receipt
from settings_client import owner_budget, synchronize, publish_catalogue
from intake_runner import CHECKPOINT, CURSOR, validate_checkpoint
from src.editorial_memory import digest
from src.editorial_zen_cloud import CloudCore, Conflict, GitHubStore, STATE
from src.editorial_zen_control import account_flags, configured_account, configured_guard
from src.editorial_zen_core import (CoreBlocked, MAX_ARTICLES_PER_ORDER, amount,
                               SCOPED_PILOT_MAIN_CEILING)
from src.editorial_zen_dispatch import dispatch_one
from src.editorial_zen_executor import execute
from src.editorial_zen_recovery import (AUTO_RETRY, release_blocked_stage, cinema_scoped_release_reason,
                                     SCIENCE_VISUAL_REVIEW_REASONS)
from src.editorial_plan_contract import (LEGENDS_PLAN_REASON, LEGENDS_VISUAL_REASON,
                                         release_paid_legends_plan, release_paid_legends_visual)
from src.editorial_routerai import UnsafeToTest
from src.editorial_routerai_receipts import decode_evidence, recorded_cost, verified_reply
from src.editorial_seedream_billing import reconcile_saved_image, REASON as SEEDREAM_OVERRUN
from src.editorial_http import Blocked

DISPATCH_CURSOR = "dispatch-cursor.json"
ENDPOINT = "https://zen-editorial-control.kvasrapr.workers.dev/internal/zen-core/intake"


def accept_cycle(core, endpoint, secret, production, *, consume=partial(drain, enforce_future_models=True)):
    raw, previous = core.store.read(CHECKPOINT)
    cursor = validate_checkpoint(raw)
    result = consume(core, endpoint, secret, max_pages=10, cursor=cursor, production=production)
    nxt = result["nextCursor"]
    if nxt is not None and (not isinstance(nxt, str) or not CURSOR.fullmatch(nxt)
                            or cursor is not None and nxt <= cursor):
        raise CoreBlocked("intake_checkpoint_invalid")
    if nxt != cursor:
        core.store.write(CHECKPOINT, json.dumps({"schema": "zen-core/intake-runner-v1",
                                                "cursor": nxt}).encode(), previous)
    return result


def recover_recorded_response(core, account, lane=None, *, job_scope=None, article_scope=None):
    state = account("status")
    hold = state.get("production") if lane is None else (state.get("productionLanes") or {}).get(lane)
    if not hold:
        return
    if not isinstance(hold, dict):
        raise CoreBlocked("account_hold_invalid")
    op = hold.get("operation")
    if not isinstance(op, str) or not re.fullmatch(r"[-a-zA-Z0-9:_/]{1,180}", op):
        raise CoreBlocked("account_hold_invalid")
    if "/" not in op:
        raise CoreBlocked("account_hold_invalid")
    article, stage = op.rsplit("/", 1)
    if article.split("/")[0] != hold.get("id"):
        raise CoreBlocked("account_hold_invalid")
    if (job_scope is not None and hold.get("id") != job_scope
            or article_scope is not None and article not in article_scope):
        raise CoreBlocked("account_hold_outside_pilot_scope")
    prefix = "articles/" + digest(article) + "/requests/" + stage
    raw, _ = core.store.read(prefix + ".json")
    if raw is None:
        # A provider charge might have occurred. Only an owner reconciliation can clear it.
        raise CoreBlocked("financial_reconciliation_required")
    if lane is not None and article.split("/")[1:2] != [lane]:
        raise CoreBlocked("account_hold_invalid")
    receipt, _ = core.store.read(prefix + ".generation.json")
    try:
        response = decode_evidence(raw)
        if not verified_reply(response, receipt, op, None, response["fingerprint"]):
            raise ValueError()
        actual = amount(recorded_cost(raw, response["answer"]["usage"]))
    except (ValueError, KeyError, TypeError, RecursionError):
        raise CoreBlocked("financial_reconciliation_required") from None
    core.access(lambda c: c.settle(op, actual), change=True)
    if lane is None:
        account("close", hold["id"], op, "settled")
    else:
        account("close", hold["id"], op, "settled", lane=lane)


# Owner decision 2026-11-29: a confirmed pilot runs to completion in one workflow run.
# Every article may advance one stage per pass; paid calls stop after PILOT_MINUTES
# so the workflow (timeout 200 min) always ends cleanly. Scheduled runs keep 2 per pass.
PILOT_PER_CYCLE = 6
PILOT_MINUTES = 150
PILOT_AUTO_PASSES = 40


def _dispatch_position(raw, revision, channel):
    """Only a genuinely absent cursor starts a new rotation."""
    if raw is None and revision is None:
        return ""
    try:
        # All writers emit a single field. Do not silently use the last of
        # two conflicting positions or adopt a cursor from another channel.
        record = json.loads(raw, object_pairs_hook=lambda pairs: dict(pairs) if len(pairs) == 1 else None)
    except (TypeError, ValueError, RecursionError):
        raise CoreBlocked("dispatch_cursor_invalid") from None
    last = record.get("after") if isinstance(record, dict) else None
    match = isinstance(last, str) and re.fullmatch(r"[-a-zA-Z0-9:]{1,120}/(cinema|legends|science)/[1-9]", last)
    if revision is None or not match or (channel is not None and match[1] != channel):
        raise CoreBlocked("dispatch_cursor_invalid")
    return last


def _save_dispatch_position(store, key, article, revision):
    """Continue only from our own confirmed cursor, never another worker's revision."""
    raw = json.dumps({"after": article}).encode()
    acknowledged = store.write(key, raw, revision)
    observed, current = store.read(key)
    if observed != raw or current is None or (acknowledged is not None and current != acknowledged):
        raise Conflict("dispatch_cursor_conflict")
    return current


def dispatch_cycle(core, endpoint, secret, token, *, guard, account, job_scope=None,
                   advance=dispatch_one, deliver=push_receipt, executor=execute, per_cycle=2, channel=None, article_scope=None):
    recover_recorded_response(core, account, channel, job_scope=job_scope, article_scope=article_scope)
    jobs = core.access(lambda c: c.snapshot())["jobs"]
    candidates = sorted(a["id"] for j in jobs if not job_scope or j["id"] == job_scope for a in j["articles"]
                        if any(s["status"] != "passed" for s in a["stages"])
                        and (channel is None or a["id"].split("/")[1] == channel)
                        and (article_scope is None or a["id"] in article_scope))
    if not candidates:
        return {"attempted": 0, "receipts": 0}
    cursor = DISPATCH_CURSOR if channel is None else f"dispatch-cursor-{channel}.json"
    raw, rev = core.store.read(cursor)
    last = _dispatch_position(raw, rev, channel)
    ordered = [a for a in candidates if a > last] + [a for a in candidates if a <= last]
    attempted = receipts = 0
    last_future = None
    for article in ordered[:18]:
        job_id = article.split("/", 1)[0]
        started = monotonic()
        try:
            result = advance(core, article, token, guard=guard, execute=executor)
            reason = result.get("reason")
            worked = result.get("status") == "attempt_finished"
            attempted += worked
        except (CoreBlocked, UnsafeToTest, Blocked) as exc:
            if str(exc) == "scheduled_job_not_due":
                # No work, billing or receipt occurred. A later real checkpoint
                # covers this skipped prefix; otherwise save its last position once.
                last_future = article
                continue
            reason = str(exc)
            if reason in AUTO_RETRY:
                def mark(c):
                    _, stage = c.article_work(article)
                    if not stage:
                        return
                    previous = json.loads(c.check_stage(article, stage).get(stage, "{}"))
                    if previous.get("status") not in ("blocked", "failed") or previous.get("reason") in AUTO_RETRY:
                        c.stage_result(article, stage, {"status": "blocked", "reason": reason,
                                                       "checks": previous.get("checks", {})})
                core.access(mark, change=True)
            attempted += 1
            worked = True
            result = {}
        if job_scope and worked:
            _, channel, ordinal = article.split("/")
            print(json.dumps({"channel": channel, "ordinal": int(ordinal),
                              "stage": result.get("stage"),
                              "reason": reason if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,120}", reason) else None,
                              "elapsedSeconds": round(monotonic() - started, 1)}),
                  flush=True)
        elif job_scope:
            # Operators need to see why a pilot article was not started (codes only, no content).
            _, channel, ordinal = article.split("/")
            recovery = result.get("recovery") if isinstance(result.get("recovery"), dict) else {}
            print(json.dumps({"channel": channel, "ordinal": int(ordinal), "skipped": result.get("status"),
                              "reason": reason if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,120}", reason) else None,
                              "recovery": {k: v for k, v in recovery.items()
                                           if k in ("status", "reason", "stage") and isinstance(v, str)
                                           and re.fullmatch(r"[a-z0-9_]{1,120}", v)}}), flush=True)
        receipt = core.access(lambda c: build_receipt(c, job_id, production=True))
        if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,120}", reason):
            receipt["dispatchReason"] = reason
        try:
            deliver(endpoint, secret, receipt)
            receipts += 1
        except HTTPError as exc:
            if exc.code not in (404, 409):
                raise
        except (URLError, TimeoutError):
            # The next receipt carries the persisted progress for the whole order.
            print(json.dumps({"progressReceipt": "unconfirmed"}), flush=True)
        rev = _save_dispatch_position(core.store, cursor, article, rev)
        last, last_future = article, None
        if attempted >= per_cycle:
            break
    if last_future is not None and last_future != last:
        _save_dispatch_position(core.store, cursor, last_future, rev)
    return {"attempted": attempted, "receipts": receipts}


def pilot_scope(job, raw):
    if not raw:
        return None
    if not job:
        raise CoreBlocked("article_scope_requires_pilot_job")
    names = raw.split(",")
    # A confirmed order holds up to nine articles, so the scope must accept
    # every one of them; a narrower limit would strand confirmed work.
    if len(names) > MAX_ARTICLES_PER_ORDER or len(set(names)) != len(names) or any(
            not re.fullmatch(r"(cinema|legends|science)/[1-9]", item) for item in names):
        raise CoreBlocked("invalid_pilot_article_scope")
    ids = {f"{job['id']}/{name}" for name in names}
    if not ids <= {article["id"] for article in job["articles"]}:
        raise CoreBlocked("pilot_article_not_confirmed")
    return ids


def owner_releases(core, raw, job_scope, channel=None, article_scope=None):
    """Owner-requested release of blocked stages of the pilot before dispatch.

    Bookkeeping only (release_blocked_stage): no provider call, no charge, nothing
    marked passed. Format: "<channel>/<n>:<stage>:<reason>", comma separated.
    """
    if not raw:
        return []
    if not job_scope:
        raise CoreBlocked("release_requires_pilot_job")
    # An ambiguous account ACK is not permission to clear the stage. Validate the
    # whole selector before any ledger mutation; never mix a guarded and a generic release.
    account_replay = "legends/1:visual_plan:account_gate_unavailable"
    items = [item.strip() for item in raw.split(",")]
    if account_replay in items:
        article = f"{job_scope}/legends/1"
        if items != [account_replay] or channel != "legends" or article_scope != {article}:
            raise CoreBlocked("account_release_requires_exact_scope")
        guard, account = configured_guard(), configured_account()

        def guarded(c):
            plan, stage = c.article_work(article)
            if stage != "visual_plan" or plan["mode"] != "autonomous":
                raise CoreBlocked("recovery_state_changed")
            if guard(job_scope, plan["mode"]) != plan["modeRevision"]:
                raise CoreBlocked("control_mode_revision_changed")
            flags = account_flags(account("status"))
            if (not flags["privateExecutionConfigured"] or flags["productionHold"] or flags["chatHold"]
                    or flags["laneHolds"]["legends"]):
                raise CoreBlocked("resume_control_or_hold")
            # Standard release rechecks the exact stored reason and ledger/billing gates.
            return release_blocked_stage(c, article, stage, "account_gate_unavailable", confirm=True, store=core.store)

        # A conflicting CAS repeats both authenticated reads before the next write.
        result = core.access(guarded, change=True)
        return [{"article": "legends/1", "stage": result["stage"], "releasedReason": result["releasedReason"]}]
    done = []
    for item in raw.split(",")[:9]:
        match = re.fullmatch(r"(cinema|legends|science)/([1-9]):([a-z_]{2,20}):([a-z0-9_]{1,80})", item.strip())
        if not match:
            raise CoreBlocked("invalid_release_request")
        if channel is not None and match[1] != channel:
            continue
        article = f"{job_scope}/{match[1]}/{match[2]}"
        if article_scope is not None and article not in article_scope:
            raise CoreBlocked("release_outside_pilot_scope")
        result = core.access(lambda c: release_blocked_stage(c, article, match[3], match[4], confirm=True, store=core.store), change=True)
        done.append({"article": article.split("/", 1)[1], "stage": result["stage"],
                     "releasedReason": result["releasedReason"]})
    return done


def chat_cinema_releases(core, raw, revision, job_scope, channel, article_scope, *, guard, account):
    """Atomically reopen explicit cinema image checks or settled legends plans.

    A changed ledger, mode, account hold or different reason aborts the whole
    request. No paid calls, finance changes or passed QA are created here.
    """
    if (not re.fullmatch(r"[a-f0-9]{40}", revision) or channel not in ("cinema", "legends", "science")
            or not job_scope or not article_scope or not 1 <= len(article_scope) <= (3 if channel == "cinema" else 2)):
        raise CoreBlocked("invalid_chat_cinema_release")
    if channel == "legends" and raw == "seedream:reconcile_saved_image":
        return chat_seedream_recovery(core, revision, job_scope, article_scope, guard=guard, account=account)
    from src.editorial_marker_cleanup import RECOVERY_ARTICLE, RECOVERY_REASON, release_recovery
    marker_replay = (channel == "legends" and article_scope == {RECOVERY_ARTICLE}
                     and raw == "legends/1:edit:" + RECOVERY_REASON)
    visual_replay = False
    if marker_replay:
        expected = {"legends/1:edit:" + RECOVERY_REASON}
    elif channel == "legends":
        visual_expected = {a.split("/", 1)[1] + ":visual_plan:" + LEGENDS_VISUAL_REASON for a in article_scope}
        visual_replay = bool(raw) and set(raw.split(",")) == visual_expected
        expected = visual_expected if visual_replay else {a.split("/", 1)[1] + ":plan:" + LEGENDS_PLAN_REASON for a in article_scope}
    elif channel == "science":
        # The whole-set review can refuse in two ways; both leave every accepted
        # image in place, so the release request names the exact stored reason.
        def stored_reason(article):
            row = core.access(lambda c: c.db.execute(
                "SELECT result FROM stages WHERE article=? AND stage='qa'", (article,)).fetchone())
            state = json.loads(row[0] or "{}") if row else {}
            if state.get("reason") not in SCIENCE_VISUAL_REVIEW_REASONS:
                raise CoreBlocked("invalid_chat_cinema_release")
            return state["reason"]
        expected = {a.split("/", 1)[1] + ":qa:" + stored_reason(a) for a in article_scope}
    else:
        expected = set()
        cinema_reasons = {}
        for item in raw.split(",") if raw else []:
            match = re.fullmatch(r"(cinema/[1-9]):images:([a-z0-9_]+)", item)
            if not match:
                raise CoreBlocked("invalid_chat_cinema_release")
            article = f"{job_scope}/{match[1]}"
            reason = match[2]
            if (article not in article_scope or article in cinema_reasons
                    or not cinema_scoped_release_reason(article, "images", reason)):
                raise CoreBlocked("invalid_chat_cinema_release")
            cinema_reasons[article] = reason
            expected.add(item)
        if set(cinema_reasons) != article_scope:
            raise CoreBlocked("invalid_chat_cinema_release")
    if not raw or len(raw.split(",")) != len(expected) or set(raw.split(",")) != expected:
        raise CoreBlocked("invalid_chat_cinema_release")
    state = account("status")
    if (state.get("executionEnabled") is not True or state.get("production")
            or state.get("claudyEditorial") or state.get("chat")
            or (state.get("productionLanes") or {}).get(channel)):
        raise CoreBlocked("resume_control_or_hold")

    def release(c):
        snap = c.snapshot()
        budget = snap["budget"]
        if (budget["unsettledRequest"] or budget["overrun"] or budget["rollingOverrun"]
                or amount(budget["mainRemainingRub"]) <= 0 or amount(budget["rollingRemainingRub"]) <= 0):
            raise CoreBlocked("resume_budget_blocked")
        job = next((j for j in snap["jobs"] if j["id"] == job_scope), None)
        if (job is None or job["mode"] != "autonomous"
                or guard(job_scope, job["mode"]) != job["modeRevision"]):
            raise CoreBlocked("resume_mode_changed")
        done = []
        for article in sorted(article_scope):
            if not article.startswith(job_scope + "/" + channel + "/"):
                raise CoreBlocked("invalid_chat_cinema_release")
            if marker_replay:
                result = release_recovery(core.store, c, article)
            elif channel == "science":
                from src.editorial_zen_recovery import release_archived_science_visual
                result = release_archived_science_visual(c, article, store=core.store)
            else:
                result = (release_paid_legends_visual(core.store, c, article) if visual_replay else
                          release_paid_legends_plan(core.store, c, article) if channel == "legends" else
                          release_blocked_stage(c, article, "images", cinema_reasons[article], confirm=True))
            done.append({"article": article.split("/", 1)[1], "stage": result["stage"],
                         "releasedReason": result["releasedReason"]})
        return done

    return core.access(release, change=True, expected_revision=revision)


def chat_seedream_recovery(core, revision, job_scope, scope, *, guard, account):
    # The worker must still hold the exact already-paid operation. No new
    # production, chat or editorial hold is admitted through this recovery.
    state = account("status")
    if (state.get("executionEnabled") is not True or state.get("production")
            or state.get("claudyEditorial") or state.get("chat")
            or not scope or any(not a.startswith(job_scope + "/legends/") for a in scope)):
        raise CoreBlocked("resume_control_or_hold")
    hold = (state.get("productionLanes") or {}).get("legends")

    def commit(c):
        job = next((j for j in c.snapshot()["jobs"] if j["id"] == job_scope), None)
        if (job is None or job["mode"] != "autonomous"
                or guard(job_scope, job["mode"]) != job["modeRevision"]):
            raise CoreBlocked("resume_mode_changed")
        result = reconcile_saved_image(core.store, c, scope, hold)
        budget = c.budget(c.day())
        if (budget["unsettledRequest"] or budget["overrun"] or budget["rollingOverrun"]
                or amount(budget["mainRemainingRub"]) <= 0 or amount(budget["rollingRemainingRub"]) <= 0):
            raise CoreBlocked("resume_budget_blocked")
        return result

    result = core.access(commit, change=True, expected_revision=revision)
    account("close", job_scope, result["operation"], "settled", lane="legends")
    return [{"article": result["article"].split("/", 1)[1], "stage": "images",
             "releasedReason": SEEDREAM_OVERRUN, "reconciledRub": result["actualRub"],
             "reservedRub": result["reservedRub"]}]


def dispatch_passes(core, endpoint, secret, token, *, guard, account, job_scope, count, deliver,
                    per_cycle=2, minutes=25, channel=None, article_scope=None):
    """Run bounded passes for one explicit pilot, with the same per-stage controls."""
    totals = {"attempted": 0, "receipts": 0}
    cutoff = monotonic() + minutes * 60
    executor = partial(execute, paid_call_cutoff=cutoff) if count > 1 else execute
    if channel is not None:
        executor = partial(executor, lane=channel)
    for number in range(count):
        started = monotonic()
        result = dispatch_cycle(core, endpoint, secret, token, guard=guard,
                                account=account, job_scope=job_scope, executor=executor, per_cycle=per_cycle,
                                channel=channel, article_scope=article_scope)
        for field in totals:
            totals[field] += result[field]
        if count > 1:
            print(json.dumps({"pass": number + 1, "elapsedSeconds": round(monotonic() - started, 1),
                              **result}), flush=True)
        snapshot = core.access(lambda c: c.snapshot())
        deliver(snapshot)
        if count == 1 or not result["attempted"] or monotonic() >= cutoff:
            break
        budget = snapshot["budget"]
        unsettled = (budget["unsettledRequest"] if channel is None
                     else core.access(lambda c: c.unsettled_in(channel)))
        if unsettled or budget["overrun"] or budget["rollingOverrun"]:
            break
        job = next(job for job in snapshot["jobs"] if job["id"] == job_scope)
        if job["mode"] != "autonomous" or not any(
                next((stage["status"] for stage in article["stages"] if stage["status"] != "passed"), None)
                in ("not_started", "released") for article in job["articles"]
                if (channel is None or article["id"].split("/")[1] == channel)
                and (article_scope is None or article["id"] in article_scope)):
            break
    return totals


def main():
    endpoint = os.getenv("ZEN_CORE_INTAKE_ENDPOINT")
    secret = os.getenv("ZEN_CORE_INTAKE_SECRET", "")
    if endpoint != ENDPOINT or not re.fullmatch(r"[a-fA-F0-9]{64}", secret):
        raise CoreBlocked("invalid_production_runner_configuration")
    core = CloudCore(GitHubStore(os.environ["EDITORIAL_PRIVATE_TOKEN"]))
    if core.store.read(STATE)[0] is None:
        raise CoreBlocked("existing_cloud_ledger_required")
    snapshot = core.access(lambda c: c.snapshot())
    production = os.getenv("ZEN_CORE_PRODUCTION_ENABLED") == "true"
    if (snapshot["publicationAuthorized"] is not False or snapshot["rssEnabled"] is not False
            or snapshot["executionEnabled"] is not production):
        raise CoreBlocked("execution_gate_mismatch")
    settings_only = os.getenv("ZEN_CORE_SETTINGS_ONLY") == "true"
    pack_only = os.getenv("ZEN_CORE_PACK_ONLY", "false")
    if (pack_only not in ("true", "false")
            or pack_only == "true" and (not production or settings_only
                or not os.getenv("ZEN_CORE_PILOT_ARTICLES")
                or not re.fullmatch(r"agent:[a-f0-9-]{36}", os.getenv("ZEN_CORE_PILOT_JOB", "")))):
        raise CoreBlocked("pack_only_requires_scoped_pilot")
    if settings_only and (production or os.getenv("ZEN_CORE_PILOT_JOB")
                          or os.getenv("ZEN_CORE_PILOT_PASSES", "1") not in ("1", "auto")):
        raise CoreBlocked("settings_only_requires_execution_disabled")
    if settings_only or (os.getenv("ZEN_CORE_SETTINGS_SYNC_ENABLED") == "true"
                         and os.getenv("ZEN_CORE_CHANNEL", "") in ("", "cinema")):
        token = os.getenv("ROUTERAI_API_KEY")
        if not token:
            raise CoreBlocked("routerai_api_key_missing")
        publish_catalogue(endpoint, secret, token)
        synchronize(core, endpoint, secret)
        if settings_only:
            print(json.dumps({"settings": "acknowledged", "paidRequests": 0}))
            return
    if production:
        # Owner daily budget from ZEN CONTROL, applied to every ledger access in this run.
        os.environ["ZEN_CORE_OWNER_MAIN_DAILY_RUB"] = owner_budget(endpoint, secret)
    # A named pilot must never collect or ACK unrelated orders. Import the
    # exact owner-confirmed intent and obtain its Worker ACK on every launch:
    # committing the local ledger is not proof the previous receipt arrived.
    channel = os.getenv("ZEN_CORE_CHANNEL", "") or None
    if channel not in (None, "cinema", "legends", "science"):
        raise CoreBlocked("invalid_runner_channel")
    pilot = os.getenv("ZEN_CORE_PILOT_JOB", "")
    if channel is not None and not pilot:
        raise CoreBlocked("channel_requires_pilot_job")
    job = None
    if pilot:
        if not production or not re.fullmatch(r"agent:[a-f0-9-]{36}", pilot):
            raise CoreBlocked("invalid_production_pilot_job")
        # A concurrent lane can submit a newer report first. Re-read only the
        # named intent after a conflict; this loop never calls a model or resets
        # a stage, reservation, queue cursor or receipt. Stop if not confirmed.
        for attempt in range(2):
            envelope = pull(endpoint, secret, pilot)
            core.access(lambda c: accept(c, envelope, pilot, production=True,
                                         enforce_future_models=True), change=True)
            command = (envelope.get("stageIntent") or {}).get("id")
            receipt = core.access(lambda c: build_receipt(c, pilot, production=True, command_id=command))
            try:
                push_receipt(endpoint, secret, receipt)
                break
            except HTTPError as exc:
                if exc.code != 409 or attempt:
                    raise
        intake = {"delivered": 1}
        jobs = core.access(lambda c: c.snapshot())["jobs"]
        job = next((job for job in jobs if job["id"] == pilot), None)
        # The confirmed order can hold the three-channel pilot or the nine-article follow-up.
        counts = {row["channel"]: row["count"] for row in job["items"]} if job else {}
        if (job is None or not counts or set(counts) - {"cinema", "legends", "science"}
                or any(type(n) is not int or not 1 <= n <= MAX_ARTICLES_PER_ORDER for n in counts.values())
                or sum(counts.values()) > MAX_ARTICLES_PER_ORDER):
            raise CoreBlocked("confirmed_pilot_order_required")
    else:
        if os.getenv("ZEN_CORE_PILOT_ARTICLES", ""):
            raise CoreBlocked("article_scope_requires_pilot_job")
        intake = accept_cycle(core, endpoint, secret, production)
    scope = pilot_scope(job, os.getenv("ZEN_CORE_PILOT_ARTICLES", ""))
    if scope is not None:
        # A scoped pilot must respect both the current owner setting and its approval ceiling.
        approved_main = min(amount(os.environ["ZEN_CORE_OWNER_MAIN_DAILY_RUB"]), SCOPED_PILOT_MAIN_CEILING)
        os.environ["ZEN_CORE_OWNER_MAIN_DAILY_RUB"] = str(approved_main)
        print(json.dumps({"pilotMainDailyRub": str(approved_main), "pilotReserveDailyRub": "50"}), flush=True)
    waive = os.getenv("ZEN_CORE_WAIVE_LANE", "")
    if production and channel is not None and waive == channel:
        # Owner-confirmed write-off of this lane's single unsettled charge whose reply
        # was lost: the full reservation stays in the budget as a risk buffer and is
        # never booked as a confirmed charge. Nothing is resent.
        from src.editorial_zen_finance_recovery import inspect as audit_lane, recover_owner_waived
        report = audit_lane(core, configured_account(), lane=channel, allow_execution=True)
        if report["productionHold"] is not None:
            print(json.dumps({"ownerWaiver": recover_owner_waived(
                core, configured_account(), confirm=True, expected_reserve=report.get("reservedRub"), lane=channel,
                allow_execution=True)}),
                flush=True)
    resume_revision = os.getenv("ZEN_CORE_RESUME_LEDGER_REVISION", "")
    if resume_revision:
        if not production or waive:
            raise CoreBlocked("invalid_chat_cinema_release")
        releases = chat_cinema_releases(core, os.getenv("ZEN_CORE_RELEASE", ""), resume_revision,
                                        pilot, channel, scope, guard=configured_guard(), account=configured_account())
    else:
        releases = owner_releases(core, os.getenv("ZEN_CORE_RELEASE", ""), pilot, channel, scope) if production else []
    if releases:
        print(json.dumps({"ownerReleases": releases}, ensure_ascii=False), flush=True)
    count = os.getenv("ZEN_CORE_PILOT_PASSES", "1")
    if count == "auto":
        count = str(PILOT_AUTO_PASSES) if pilot else "1"
    if not re.fullmatch(r"[1-9]|[1-3][0-9]|40", count) or (count != "1" and not pilot):
        raise CoreBlocked("invalid_production_pilot_passes")
    # Default owner delivery is unchanged. Never suppress a scheduled or unscoped job.
    delivery_job = "" if pack_only == "true" else (pilot or os.getenv("ZEN_CORE_TELEGRAM_DOCX_JOB", ""))
    documents = {"sent": 0, "unconfirmed": 0}
    # A pilot can revisit the same immutable output on every pass. Remember
    # only IDs within this invocation, never files, credentials or proof.
    # A new invocation must check both receipts and the actual bytes again.
    checked = set()

    def deliver(snapshot):
        job = next((job for job in snapshot["jobs"] if job["id"] == delivery_job), None)
        if not job:
            return
        for article in job["articles"]:
            aid = article["id"]
            if (aid in checked or (channel is not None and aid.split("/")[1] != channel)
                    or (scope is not None and aid not in scope)):
                continue
            result = deliver_single_articles(core.store, [article], delivery_job,
                                             os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_OWNER_ID"))
            # A skipped (not yet ready) article stays eligible on later passes.
            # An ambiguous send stays on hold and is counted once, not retried.
            if result["sent"] or result["alreadySent"] or result["unconfirmed"]:
                checked.add(aid)
                documents["sent"] += result["sent"]
                documents["unconfirmed"] += result["unconfirmed"]

    steps = dispatch_passes(core, endpoint, secret, os.environ["ROUTERAI_API_KEY"],
                            guard=configured_guard(), account=configured_account(), job_scope=pilot,
                            count=int(count), deliver=deliver,
                            per_cycle=PILOT_PER_CYCLE if pilot else 2,
                            minutes=PILOT_MINUTES if pilot else 25, channel=channel, article_scope=scope) if production else {}
    if production and delivery_job:
        steps["telegramDocuments"] = documents
        steps["telegramDocumentFormat"] = "article-v4-html"
    print(json.dumps({"intakeDelivered": intake["delivered"], **steps,
                      "executionEnabled": production, "publicationAuthorized": False, "rssEnabled": False}))


if __name__ == "__main__":
    try:
        main()
    except (CoreBlocked, UnsafeToTest, Blocked, HTTPError, OSError, KeyError, ValueError) as exc:
        code = str(exc)
        print("ZEN_CYCLE_BLOCKED_" + (code if re.fullmatch(r"[a-z0-9_]{1,120}", code)
                                     else type(exc).__name__))
        sys.exit(1)
