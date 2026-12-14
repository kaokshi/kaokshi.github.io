"""Read-only admission checks for a pinned, private pair. No publication transport."""
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import os
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo
from .editorial_memory import json_bytes
from .editorial_plan_contract import checkpoint_record
from .editorial_zen_cloud import CloudCore, GitHubStore, blob_sha
from .editorial_zen_control import configured_account, configured_guard
from .editorial_zen_core import amount
from .editorial_zen_pair_funding import benchmark_exposure, _balance, _record, verified_observation
from .editorial_zen_pair_guard import CHANNELS, STEPS, _origin, budget_pin, funding_pin
from .editorial_zen_parallel import _Batch, _fresh, plan_hash, require
from .editorial_zen_pair_provider import _request, balance_record
from .editorial_routerai import call, SUNBURST

PREFIX = "private-batches/preflight/"
CONTROL = "https://zen-editorial-control.kvasrapr.workers.dev/internal/zen-core/"


def record(store, name):
    raw, sha = store.read(name)
    require(raw and blob_sha(raw) == sha)
    return checkpoint_record(raw, "batch_scope_changed")


def rate_pin(data, models):
    price = {}
    for model in set(models.values()):
        rows = [r for r in data["data"] if r.get("id") == model]
        require(len(rows) == 1)
        row = rows[0]
        fields = ["prompt", "image_output" if model == SUNBURST else "completion"]
        if model != SUNBURST:
            fields += [k for k in ("input_cache_write", "input_cache_write_1h") if k in row["pricing"]]
        price[model] = {}
        for k in fields:
            value = amount(row["pricing"][k])
            require(row["pricing_units"][k] == "token" and (value > 0 or k.startswith("input_cache_")))
            price[model][k] = str(value)
    return plan_hash(price)


def inventory(store, ctx):
    folder = ctx["folder"]
    require(re.fullmatch(r"private-image-benchmarks/[a-zA-Z0-9_-]+/", folder))
    claim = record(store, folder + "claim.json")
    require(claim["day"] == ctx["day"])
    rows = {}
    for path in store.list(folder, require_complete=True):
        name = path.removeprefix(folder)
        if name in ("claim.json", "continuation-claim.json", "reference.jpg"):
            continue
        if re.fullmatch(r"[a-z][1-3]-[A-Z](?:-result\.json|\.jpg)", name):
            continue
        raw, rev = store.read(path)
        require(rev == blob_sha(raw))
        rows[name] = raw
    return benchmark_exposure(rows, ctx["evidence"], claim["maxRub"])


def ledger(c, ctx, original, claim):
    plan, stage = c.article_work(ctx["job"] + "/cinema/1")
    require((plan, stage) == c.article_work(ctx["job"] + "/science/1") and stage == "plan"
            and plan_hash(plan) == ctx["planSha256"] and plan["modeRevision"] == ctx["modeRevision"]
            and plan["mode"] == "autonomous" and plan["releaseAt"] is None and plan["day"] is None
            and plan["items"] == [{"channel": ch, "count": 1} for ch in CHANNELS]
            and budget_pin(c) == ctx["budgetSha256"] and c.day() == ctx["day"] == original[3]
            and str(c.main) == ctx["daily"] and not c.policy["rss_enabled"] and not c.policy["publication_enabled"])
    require(plan_hash(plan["editorialSettings"]) == original[1]
            and plan_hash({k: plan[k] for k in ("day", "instructions", "items")}) == original[0])
    rows = list(c.db.execute("SELECT article,actual FROM spend WHERE day=?", (c.day(),)))
    require(rows and all(a == original[2] + "/legends/1" and v is not None for a, v in rows))
    paid = sum(amount(v) for _,v in rows)
    require(original[4] - paid == amount(ctx["priorRoom"]))
    chat = Decimal(0)
    for r in claim["requests"].values():
        stamp = datetime.fromisoformat(r["at"].replace("Z", "+00:00"))
        require(stamp.tzinfo and stamp <= datetime.now(timezone.utc)
                and stamp.astimezone(timezone.utc).date().isoformat() == c.day()
                and stamp.astimezone(ZoneInfo("Europe/Moscow")).date().isoformat() == c.day())
        chat += amount(r["chatRub"])
    require(chat == amount(claim["chatToday"]))
    uncertain = Decimal(0)
    for s in c.db.execute("SELECT s.main,s.reserve,b.maximum FROM spend s LEFT JOIN "
                          "bounded_uncertain_charges b ON s.id=b.request WHERE s.actual IS NULL"):
        require(s[2] is not None)
        uncertain += amount(s[0]) + amount(s[1])
    require(uncertain == amount(claim["uncertain"]))
    return plan["editorialSettings"]["models"]["value"], paid + chat, uncertain


def inspect(store, ctx, token, status):
    sys.path.insert(0, str(Path.cwd() / "telegram-control"))
    from settings_client import owner_budget
    require(ctx["schema"] == "zen-core/private-pair-review-v1" and ctx["execution"] is False
            and type(ctx["capKop"]) is int and 0 < ctx["capKop"] <= 10000 and ctx["steps"] == sorted(STEPS)
            and all(ctx[k] is False for k in ("publication", "telegram", "rss"))
            and re.fullmatch(r"agent:[a-f0-9-]{36}", ctx["job"]))
    status["step"] = "policy"
    secret = os.environ["ZEN_CORE_INTAKE_SECRET"]
    os.environ["ZEN_CORE_CONTROL_ENDPOINT"] = CONTROL + "control"
    main = owner_budget(CONTROL + "intake", secret)
    require(main == ctx["daily"])
    os.environ["ZEN_CORE_OWNER_MAIN_DAILY_RUB"] = main
    status["step"] = "account"
    account, guard = configured_account(), configured_guard()
    _Batch.account_clear(type("Reader", (), {"account": staticmethod(account)})())
    status["step"] = "mode"
    require(guard(ctx["job"], "autonomous") == ctx["modeRevision"])
    status["step"] = "origin"
    original = _origin(store, ctx)
    claim = record(store, "private-test-runs/" + ctx["job"][6:] + "/apply-claim.json")
    status["step"] = "ledger"
    cloud = CloudCore(store)
    models, known, held = cloud.access(lambda c: ledger(c, ctx, original, claim), expected_revision=ctx["ledgerBlob"])
    status["step"] = "inventory"
    exposure = inventory(store, ctx)
    status["step"] = "prices"
    require(rate_pin(call("/models", token, limit=8000000, exact_numbers=True), models) == claim["ratesSha"])
    status["step"] = "direct"
    started = time.time_ns() // 1000000
    key, _ = _request(token, "key")
    credits, _ = _request(token, "credits")
    status["step"] = "mirror"
    mirror = balance_record(token)
    status["step"] = "reconcile"
    data = _record(key)["data"]
    result = _record(mirror)
    status["structured"] = type(result.get("structuredContent")).__name__
    status["text_count"] = len(result.get("content", []))
    def indicators(row):
        found = {}
        allowed = {"balance_rub", "limit_rub","limit_remaining_rub","usage_rub","usage_monthly_rub"}
        def walk(v, prefix):
            if type(v) is dict:
                for k, item in v.items():
                    if k in {"key_limit_rub","key_limit","key","data","result","account","api_key","usage","limit"}:
                        walk(item, prefix + k + ".")
                    elif k in allowed and re.fullmatch(r"[0-9.]{1,48}", str(item)):
                        found[prefix + k] = str(item)
        walk(row, "")
        return found
    status["direct"] = [str(amount(x)) for x in (_record(credits)["data"]["credits"],data["limit"],
                        data["limit_remaining"],data["usage"],data["usage_monthly"])]
    status["mirror"] = indicators(result.get("structuredContent"))
    for item in result.get("content", [])[:1]:
        if item.get("type") == "text":
            status["text"] = indicators(_record(item["text"].encode()))
    money, limit, left, total, month = _balance(result)
    status["equal"] = [money == _record(credits)["data"]["credits"], limit == data["limit"],
                       left == data["limit_remaining"], total == data["usage"], month == data["usage_monthly"]]
    status["spent"] = str(Decimal(data["limit"]) - Decimal(data["limit_remaining"]))
    status["settled"] = str(known + exposure.settled)
    status["hold"] = str(exposure.held)
    status["room"] = str(min(money, left) - held - exposure.held)
    q = verified_observation(key, credits, mirror, day=ctx["day"], observed_ms=started, daily_limit=main,
                             prior_room=ctx["priorRoom"], known_other_today=known, exposure=exposure)
    require(_fresh(started) and funding_pin(q) == ctx["fundingSha256"])
    status["step"] = "capacity"
    require(amount(status["room"]) >= Decimal(ctx["capKop"]) / 100)
    status["step"] = "ready"
    return cloud, guard, account, exposure, known, models, claim["ratesSha"]


def main():
    status = {"step": "context", "inference": False}
    base = os.environ["PAIR_BASE"]
    run = os.environ["GITHUB_RUN_ID"]
    require(re.fullmatch("[a-f0-9]{40}", base) and run.isdecimal())
    store = GitHubStore(os.environ["EDITORIAL_PRIVATE_TOKEN"])
    try:
        ctx = record(store, PREFIX + base + ".json")
        require(ctx["base"] == base)
        with localcontext() as dc:
            dc.prec = 64
            inspect(store, ctx, os.environ["ROUTERAI_API_KEY"], status)
    except Exception as exc:
        status["blocked"] = True
        status["category"] = type(exc).__name__ if type(exc).__name__ in {
            "CoreBlocked", "KeyError", "ValueError", "TypeError", "UnsafeToTest", "TimeoutError",
            "HTTPError", "StorageUnavailable", "ModuleNotFoundError", "AttributeError"} else "unverified"
        if str(exc) in ("control_mode_changed", "control_blocked", "control_execution_disabled",
                        "control_unavailable", "control_observation_invalid", "batch_account_not_clear",
                        "batch_headroom_unverified", "account_gate_unavailable", "cloud_http_403"):
            status["reason"] = str(exc)
    store.write(PREFIX + "checks/" + run + ".json", json_bytes(status), None)


if __name__ == "__main__":
    main()
