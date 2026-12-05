"""Submit a bounded owner-approved private order through existing ZEN CONTROL APIs."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
from time import time
from urllib.parse import urlencode
from urllib.request import Request
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from intake_client import accept, build_receipt, pull, push_receipt
from src.editorial_zen_chat_mailbox import read_data, model_readiness
from src.editorial_zen_chat_resume import dispatch
from src.editorial_zen_cloud import CloudCore, GitHubStore, STATE
from src.editorial_channels import CHANNEL_KEYS, channel_title, genre
from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_control import control_guard
from src.editorial_zen_transport import bridge_opener
from src.editorial_memory import digest, json_bytes
from src.editorial_routerai import credits

REQUEST = "chat-order/request.json"
ROOT = "https://zen-editorial-control.kvasrapr.workers.dev"
ENDPOINT = ROOT + "/internal/zen-core/intake"
CONTROL = ROOT + "/internal/zen-core/control"
ROUTES = {"/api/core/jobs", "/api/core/models", "/api/core/agent", "/api/core/agent/chat", "/api/core/agent/apply"}
# The order question follows the channel registry, so a new channel gets its
# own prompt without a second list. The cinema genre keeps its film-specific
# requirements; every other genre asks for original articles.
QUESTIONS = {
    key: (("Предложи отдельный приватный заказ на {reviews} для «%s». "
           "Только job с items [{{channel: %s, count: {count}}}], day: null. "
           "В instructions сохрани требования: разные ранее не использованные фильмы от 1999 года, "
           "приоритет новинкам, 3000–6000 знаков без пробелов, живой голос кинокритика, "
           "конкретный разбор и аргументированная оценка без служебного фактчека. "
           "Семь подлинных кадров по разделам, проверки и активная подписка. "
           "При слабых источниках найди дополнительные или замени фильм. "
           "Не выбирай фильмы в этом предложении. Не меняй расписание, модели и бюджет. "
           "Публикация и RSS запрещены.")
          % (channel_title(key), key)
          if genre(key) == "cinema" else
          ("Подготовь предложение отдельного приватного заказа: {articles} "
           "для канала «%s» (%s), без повторов прошлых тем. "
           "Только job с items [{{channel: %s, count: {count}}}], day: null. "
           "Только оригинальные новые статьи. "
           "Не меняй расписание, лимиты и модели. Публикация запрещена.")
           % (channel_title(key), key, key))
    for key in CHANNEL_KEYS
}


def validate(raw, now):
    row = json.loads(raw or b"null")
    if (not isinstance(row, dict) or set(row) != {"schema", "id", "confirm", "issuedAt", "expiresAt",
                                                  "channel", "count", "modelRevision", "modelHash"}
            or row["schema"] != "zen-core/chat-order-v1" or row["confirm"] is not True
            or not isinstance(row["id"], str) or not re.fullmatch(r"[a-f0-9-]{36}", row["id"])
            or not isinstance(row["channel"], str) or row["channel"] not in QUESTIONS
            or type(row["count"]) is not int or not (
                row["count"] in (1, 2))
            or type(row["modelRevision"]) is not int or row["modelRevision"] < 1
            or not isinstance(row["modelHash"], str) or not re.fullmatch(r"[a-f0-9]{64}", row["modelHash"])
            or type(row["issuedAt"]) is not int or type(row["expiresAt"]) is not int
            or not 0 < row["expiresAt"] - row["issuedAt"] <= 3600000
            or not row["issuedAt"] - 30000 <= now <= row["expiresAt"]):
        raise CoreBlocked("chat_order_request_invalid")
    return row


def owner_request(token, owner, *, model_write=False):
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token or "") or not re.fullmatch(r"[1-9][0-9]{0,15}", owner or ""):
        raise CoreBlocked("chat_order_owner_transport_unavailable")
    def call(path, body):
        if path not in ROUTES and not (model_write and path == "/api/core/models/settings"):
            raise CoreBlocked("chat_order_route_forbidden")
        params = {"auth_date": str(int(time())), "user": json.dumps({"id": int(owner), "is_bot": False},
                  separators=(",", ":")), "query_id": "approved-order"}
        key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        data = "\n".join(k + "=" + params[k] for k in sorted(params))
        params["hash"] = hmac.new(key, data.encode(), hashlib.sha256).hexdigest()
        req = Request(ROOT + path, data=json_bytes({**body, "initData": urlencode(params)}),
                      headers={"Content-Type": "application/json"}, method="POST")
        with bridge_opener().open(req, timeout=160 if path.endswith("/chat") else 30) as resp:
            raw = resp.read(2_000_001)
            if len(raw) > 2_000_000:
                raise CoreBlocked("chat_order_response_too_large")
            return json.loads(raw)
    return call


def exact_plan(plan, row):
    return (isinstance(plan, dict) and plan.get("items") == [{"channel": row["channel"], "count": row["count"]}]
            and plan.get("day") is None and isinstance(plan.get("instructions"), str)
            and len(plan["instructions"]) <= 1000)


def read_attempt(call, row):
    """Project the exact saved chat attempt without returning its private text."""
    agent = call("/api/core/agent", {})
    message = next((m for m in agent.get("messages", []) if m.get("id") == row["id"]), None)
    if message is None:
        return {"status": "not_found"}
    status = message.get("status")
    cost = message.get("cost")
    plan = message.get("job")
    return {"status": status if status in {"complete", "failed", "pending"} else "unknown",
            "costVerified": message.get("costVerified") is True,
            "costRub": cost if message.get("costVerified") is True and type(cost) in (int, float) else None,
            "jobPresent": isinstance(plan, dict), "exactPlan": exact_plan(plan, row),
            "scheduleProposalPresent": message.get("proposal") is not None,
            "applied": message.get("applicationState") == "saved"}


def propose(call, row):
    jobs = call("/api/core/jobs", {})
    if jobs.get("requestedMode") != "autonomous" or jobs.get("stopped") is not False:
        raise CoreBlocked("chat_order_autonomous_mode_required")
    models = call("/api/core/models", {})
    for key in ("requested", "effective"):
        m = models.get(key, {})
        if m.get("revision") != row["modelRevision"] or m.get("hash") != row["modelHash"]:
            raise CoreBlocked("chat_order_models_not_synchronized")
    if models.get("pendingSync") is not False or models.get("publicationAuthorized") is not False or models.get("rssEnabled") is not False:
        raise CoreBlocked("chat_order_models_not_synchronized")
    job_id = "agent:" + row["id"]
    existing = next((j for j in jobs.get("jobs", []) if j.get("id") == job_id), None)
    if existing is not None:
        if not exact_plan(existing.get("plan"), row) or existing.get("publicationAuthorized") is not False:
            raise CoreBlocked("chat_order_existing_job_mismatch")
        return job_id, None
    agent = call("/api/core/agent", {})
    if agent.get("enabled") is not True or agent.get("chargeHold") or agent.get("productionHold"):
        raise CoreBlocked("chat_order_agent_not_ready")
    if agent.get("model") != "anthropic/claude-sonnet-5.5":
        raise CoreBlocked("chat_order_agent_model_mismatch")
    # Owner's existing verified per-call ceiling is 15 RUB, not the original
    # default of 5. Never raise settings or allow a larger reservation here.
    if type(agent.get("perCall")) not in (int, float) or not 0 < agent["perCall"] <= 15:
        raise CoreBlocked("chat_order_agent_limit_mismatch")
    message = next((m for m in agent.get("messages", []) if m.get("id") == row["id"]), None)
    if message is None:
        question = QUESTIONS[row["channel"]]
        if row["channel"] == "cinema":
            reviews = "два новых обзора" if row["count"] == 2 else "один новый обзор"
            question = question.format(count=row["count"], reviews=reviews)
        else:
            articles = "одну новую оригинальную статью" if row["count"] == 1 else "две новые оригинальные статьи"
            question = question.format(count=row["count"], articles=articles)
        message = call("/api/core/agent/chat", {"id": row["id"], "text": question,
                                                "consent": True}).get("message")
    if (not isinstance(message, dict) or message.get("id") != row["id"] or message.get("status") != "complete"
            or message.get("costVerified") is not True or type(message.get("cost")) not in (int, float)
            or not 0 <= message["cost"] <= agent["perCall"] or message.get("proposal") is not None
            or not exact_plan(message.get("job"), row)):
        raise CoreBlocked("chat_order_proposal_not_confirmed")
    job = call("/api/core/agent/apply", {"id": row["id"], "confirm": True}).get("job")
    if (not isinstance(job, dict) or job.get("id") != job_id or not exact_plan(job.get("plan"), row)
            or job.get("publicationAuthorized") is not False):
        raise CoreBlocked("chat_order_job_not_confirmed")
    return job_id, message.get("cost")


def process(store, secret, token, call, *, clock=lambda: int(time()*1000), submit=dispatch, request_path=REQUEST, image_workers=None, profile_performance=False):
    raw, _ = store.read(request_path)
    if raw is None:
        return {"status": "idle"}
    row = validate(raw, clock())
    if profile_performance and (row["channel"] != "legends" or row["count"] != 1 or image_workers != "3"):
        raise CoreBlocked("profile_order_scope_invalid")
    prefix = "chat-order/" + row["id"] + "/"
    saved, _ = store.read(prefix + "receipt.json")
    if saved is not None:
        receipt = json.loads(saved)
        if receipt.get("requestSha256") != digest(raw):
            raise CoreBlocked("chat_order_id_conflict")
        return receipt
    claim, _ = store.read(prefix + "dispatch-claim.json")
    if claim is not None:
        raise CoreBlocked("chat_order_dispatch_requires_reconciliation")
    state = read_data(store, "get_status", secret)
    if (not state["privateExecutionConfigured"] or state["stopped"] or state["productionHold"]
            or state["claudyHold"] or state["chatHold"] or any(state["laneHolds"].values())):
        raise CoreBlocked("chat_order_account_not_idle")
    core = CloudCore(store)
    if not core.store.read(STATE)[0]:
        raise CoreBlocked("chat_order_ledger_missing")
    budget = read_data(store, "get_budget", secret)["budget"]
    if budget["unsettledRequest"] or budget["overrun"] or budget["rollingOverrun"]:
        raise CoreBlocked("chat_order_budget_blocked")
    from decimal import Decimal
    main = Decimal(budget["mainDailyRub"])
    rolling = Decimal(budget["rollingCapRub"])
    if (Decimal(budget["mainRemainingRub"]) <= max(Decimal(0), main - 300)
            or Decimal(budget["rollingRemainingRub"]) <= max(Decimal(0), rolling - 9000)):
        raise CoreBlocked("chat_order_budget_blocked")
    if credits(os.environ.get("ROUTERAI_API_KEY")) <= 0:
        raise CoreBlocked("chat_order_routerai_balance_unavailable")
    target = core.access(lambda c: c.policy["future_order_models"])
    view = model_readiness(store, secret, target)
    if (not view["policyMatches"] or not view["catalogueVerified"]
            or view["requested"]["models"]["revision"] != row["modelRevision"]
            or view["requested"]["models"]["hash"] != row["modelHash"]):
        raise CoreBlocked("chat_order_models_not_synchronized")
    job_id, charge = propose(call, row)
    envelope = pull(ENDPOINT, secret, job_id)
    if (envelope.get("intent", {}).get("mode") != "autonomous"
            or not exact_plan(envelope.get("intent", {}).get("plan"), row)
            or envelope.get("intent", {}).get("releaseAt") is not None
            or envelope.get("editorialSettings") != view["requested"] or envelope.get("stageIntent")):
        raise CoreBlocked("chat_order_intent_mismatch")
    core.access(lambda c: accept(c, envelope, job_id, enforce_future_models=True), change=True)
    receipt = core.access(lambda c: build_receipt(c, job_id))
    push_receipt(ENDPOINT, secret, receipt)
    if control_guard(CONTROL, secret)(job_id, "autonomous") != receipt["modeRevision"]:
        raise CoreBlocked("chat_order_mode_changed")
    if clock() > row["expiresAt"]:
        raise CoreBlocked("chat_order_request_expired")
    if not token:
        raise CoreBlocked("chat_order_dispatch_disabled")
    store.write(prefix + "dispatch-claim.json", json_bytes({"requestSha256": digest(raw), "jobId": job_id}), None)
    channel = row["channel"]
    scope = ",".join(f"{channel}/{i}" for i in range(1, row["count"] + 1))
    inputs = {"pilot_job": job_id, "pilot_articles": scope, "pilot_channel": channel, "pilot_passes": "auto"}
    if image_workers in ("2", "3"):
        inputs["image_workers"] = image_workers
    if profile_performance:
        inputs["profile_performance"] = "true"
    submit({"ref": "main", "inputs": inputs}, token)
    result = {"status": "dispatch_accepted", "jobId": job_id, "requestSha256": digest(raw),
              "channel": channel, "count": row["count"], "modelRevision": row["modelRevision"],
              "chatChargeRub": charge, "publicationAuthorized": False, "rssEnabled": False}
    store.immutable(prefix + "receipt.json", json_bytes(result))
    return result


def main():
    try:
        store = GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN"))
        call = owner_request(os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_OWNER_ID"))
        if os.environ.get("ZEN_CHAT_ORDER_INSPECT_ONLY") == "true":
            raw, _ = store.read(REQUEST)
            row = validate(raw, int(time() * 1000))
            result = read_attempt(call, row)
            if result["status"] in {"complete", "failed"} and result["costVerified"]:
                store.immutable(f'chat-order/{row["id"]}/attempt.json', json_bytes(result))
        else:
            result = process(store, os.environ.get("ZEN_CORE_INTAKE_SECRET"),
                             os.environ.get("ZEN_CHAT_DISPATCH_TOKEN"), call)
        print(json.dumps(result), flush=True)
        return 0
    except Exception as exc:
        reason = str(exc)
        safe = reason if isinstance(exc, CoreBlocked) and re.fullmatch(r"[a-z0-9_]{1,100}", reason) else "unavailable"
        print("CHAT_ORDER_BLOCKED_" + safe, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
