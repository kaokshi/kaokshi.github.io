"""One private host. Only a separate, authenticated private owner push can admit a pair."""
from decimal import Decimal, localcontext
import os
import re
from .editorial_memory import digest, json_bytes
from .editorial_routerai import call, SUNBURST
from .editorial_zen_cloud import GitHubStore
from .editorial_zen_core import amount
from .editorial_zen_pair_guard import CHANNELS, FIELDS, manifest_path, run_pair_once
from .editorial_zen_pair_host import CONTROL, PREFIX, inspect, rate_pin, record
from .editorial_zen_pair_provider import observe
from .editorial_zen_parallel import require


def consent(ctx, head):
    return digest(json_bytes({"head": head, "review": ctx, "scope": "one private pair for owner review",
                              "dispatch": "explicit owner delegation via authenticated private push"}))


def authorize(store, ctx, head):
    manifest = record(store, manifest_path(head))
    require(set(manifest) == FIELDS and manifest["head"] == head and manifest["ownerConfirmed"] is True
            and manifest["consentSha256"] == consent(ctx, head)
            and all(manifest[k] == ctx[k] for k in FIELDS - {
                "schema", "head", "ownerConfirmed", "issuedAt", "expiresAt", "consentSha256"}))


def settled(c, ctx, known):
    require(c.day() == ctx["day"] and c.main == amount(ctx["daily"]))
    total = Decimal(0)
    for row in c.db.execute("SELECT id,article,day,actual FROM spend WHERE article GLOB ?",
                            (ctx["job"] + "/*",)):
        require(row["day"] == ctx["day"] and row["article"] in {ctx["job"] + "/" + ch + "/1" for ch in CHANNELS}
                and row["id"].startswith(row["article"] + "/")
                and row["id"].split("/")[-1] in ctx["steps"])
        if row["actual"] is not None:
            total += amount(row["actual"])
    require(total <= Decimal(ctx["capKop"]) / 100)
    return known + total


def execute(store, ctx, head, token, status):
    authorize(store, ctx, head)
    cloud, guard, account, exposure, known, models, prices = inspect(store, ctx, token, status)
    from settings_client import owner_budget
    os.environ["ZEN_CORE_PRODUCTION_ENABLED"] = "true"

    def funds(key):
        require(key == token)
        with localcontext() as dc:
            dc.prec = 64
            today = cloud.access(lambda c: settled(c, ctx, known))
            return observe(key, day=ctx["day"], daily_limit=ctx["daily"], prior_room=ctx["priorRoom"],
                           known_other_today=today, exposure=exposure)

    def transport(path, key, payload=None, **options):
        require(key == token)
        if payload is None:
            require(path == "/models")
            data = call(path, key, **options)
            require(rate_pin(data, models) == prices)
            return data
        require(path == "/chat/completions" and payload["model"] in set(models.values()) - {SUNBURST})
        require(owner_budget(CONTROL + "intake", os.environ["ZEN_CORE_INTAKE_SECRET"]) == ctx["daily"])
        return call(path, key, payload, **options)

    status["step"] = "admission"
    return run_pair_once(cloud, token, head, guard=guard, account=account, observe=funds, transport=transport)


def main():
    env = os.environ
    head = env["GITHUB_SHA"]
    base = env["PAIR_BASE"]
    require(env["GITHUB_REPOSITORY"] == "kaokshi/kaokshi.github.io"
            and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == "kaokshi"
            and env["GITHUB_EVENT_NAME"] == "push" and env["GITHUB_RUN_ATTEMPT"] == "1"
            and env["GITHUB_REF"] == "refs/heads/dot/zen-pair-once-v1"
            and re.fullmatch("[0-9a-f]{40}", head) and re.fullmatch("[0-9a-f]{40}", base)
            and not any(env.get(k) for k in ("ZEN_CORE_PRODUCTION_ENABLED", "ZEN_CORE_TELEGRAM_DOCX_JOB",
                "TELEGRAM_BOT_TOKEN", "CLAUDY_EDITORIAL_API_KEY", "ZEN_CORE_OWNER_MAIN_DAILY_RUB",
                "ZEN_CORE_RELEASE", "ZEN_CORE_PILOT_JOB", "ZEN_CORE_WAIVE_LANE")))
    store = GitHubStore(env["EDITORIAL_PRIVATE_TOKEN"])
    ctx = record(store, PREFIX + base + ".json")
    require(ctx["base"] == base)
    status = {"step": "authorization"}
    try:
        with localcontext() as dc:
            dc.prec = 64
            result = execute(store, ctx, head, env["ROUTERAI_API_KEY"], status)
    except Exception as exc:
        # Private diagnostic locations only. Never copy exception messages,
        # input, HTTP headers, private documents or provider responses.
        import traceback
        frames = [[os.path.basename(f.filename), f.lineno] for f in traceback.extract_tb(exc.__traceback__)
                  if re.fullmatch("editorial_[a-z_]+[.]py", os.path.basename(f.filename))]
        store.write(PREFIX + "checks/" + env["GITHUB_RUN_ID"] + ".json",
                    json_bytes({"step": status["step"], "positions": frames}), None)
        raise
    require(len(result) == 2 and all(v == "sealed" for v in result.values()))


if __name__ == "__main__":
    main()
