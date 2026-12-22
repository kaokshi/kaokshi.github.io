"""One owner-dispatched read-only funding screen. Does not authorize a purchase."""
import io
import json
import os
import re
import sys
import urllib.request
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from decimal import Decimal, localcontext
from pathlib import Path
from time import time

BASE = "0002e7ef2bc15ff69e2b45f75107ddac02ef0faf"
REPOSITORY = "kaokshi/kaokshi.github.io"
PRIVATE_REPO = "kaokshi/zen-editorial-review"
ROOT = "zen-core/v1"
PROOF = "private-finance/rss-launch-30-20261222/observed.json"
CHANNELS = {"cinema", "legends", "science"}

class Blocked(Exception):
    pass


# Only these developer-owned, categorical names may cross the public log boundary.
STAGES = frozenset({"owner_gate", "pinned_setup", "private_destination", "budget_read", "status_read",
                    "budget_contract", "status_contract", "held_totals", "provider_access", "provider_key", "provider_credits",
                    "snapshot_consistency", "observation_window", "private_write", "private_verify"})

class StageFailure(Blocked):
    def __init__(self, label):
        self.label = label

@contextmanager
def stage(label):
    if type(label) is not str or label not in STAGES:
        raise Blocked
    try:
        yield
    except StageFailure:
        raise
    except Exception:
        # Do not log exception type, message, URL, provider body or credentials.
        raise StageFailure(label) from None


def require(ok):
    if not ok:
        raise Blocked


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def provider_amount(value):
    # Both endpoints specify JSON numbers in RUB. Reject booleans, coercions,
    # NaN, infinity or precision beyond our validated decimal context.
    require(type(value) is Decimal and value.is_finite() and
            -28 <= value.as_tuple().exponent <= 16 and value.adjusted() <= 16)
    return value


def available(key, opener):
    with stage("provider_key"):
        require(isinstance(key, str) and not key.startswith("rmcp_")
                and re.fullmatch("[!-~]{8,512}", key))

    def read(path):
        require(path in ("key", "credits"))
        request = urllib.request.Request(
            "https://routerai.ru/api/v1/" + path,
            headers={"Authorization": "Bearer " + key, "Accept": "application/json",
                     "Cache-Control": "no-store"}, method="GET")
        with opener.open(request, timeout=15) as response:
            require(response.status == 200 and
                    response.headers.get("Content-Type", "").split(";")[0].strip().lower() == "application/json")
            raw = response.read(65537)
        require(len(raw) <= 65536)
        doc = json.loads(raw, parse_float=Decimal, parse_int=Decimal, object_pairs_hook=unique,
                         parse_constant=lambda _: require(False))
        require(isinstance(doc, dict) and "error" not in doc and isinstance(doc.get("data"), dict))
        return doc["data"]

    # router-ai/bb-plugin-routerai src/routerai/api.ts, RouterAiKeyInfo.
    # null for BOTH members (not a missing field) denotes a key with no limit.
    with stage("provider_key"):
        info = read("key")
        require(info.get("disabled") is False)
        usage = provider_amount(info["usage"])
        require(usage >= 0 and info["limit_reset"] in (None, "daily", "weekly", "monthly"))
        limit, remaining = info["limit"], info["limit_remaining"]
        if limit is None and remaining is None:
            mode, ceiling = "no_key_limit", None
        else:
            limit, remaining = provider_amount(limit), provider_amount(remaining)
            require(limit >= 0 and 0 <= remaining <= limit)
            with localcontext() as ctx:
                ctx.prec = 64
                calculated = max(Decimal(0), limit - usage)
                # The provider may return a larger remainder than its current-period
                # limit less its usage. A discrepancy can only lower our spend ceiling.
                # Explicitly valid, finite, nonnegative values above are still mandatory.
                ceiling = min(calculated, remaining)
            mode = "limited"
    with stage("provider_credits"):
        credits = provider_amount(read("credits")["credits"])
    return {"credits":credits, "keyMode":mode, "keyLimit":limit, "keyReportedRemaining":remaining,
            "keyUsage":usage,"keyCalculatedRemaining":None if limit is None else calculated,
            "keyConservative":ceiling,"limitReset":info["limit_reset"]}

def exact(value):
    require(type(value) is str)
    # Core.reserve stores str(bound - quoted_main), preserving paid precision.
    # Decimal renders exact zero as 0E-7 ... 0E-64 for allowed fractional scales.
    # Only that zero form needs the exception; do not broaden nonzero inputs.
    if re.fullmatch(r"0E-(?:[7-9]|[1-5][0-9]|6[0-4])", value):
        return Decimal(0)
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",value))
    d=Decimal(value)
    require(d.is_finite() and d>=0)
    return d

def authorized(env):
    require(env.get("GITHUB_REPOSITORY")==REPOSITORY and env.get("GITHUB_REF")=="refs/heads/main"
            and env.get("GITHUB_EVENT_NAME")=="workflow_dispatch" and env.get("GITHUB_RUN_ATTEMPT")=="1"
            and env.get("GITHUB_ACTOR")==env.get("GITHUB_TRIGGERING_ACTOR")=="kaokshi"
            and env.get("RUNNER_DEBUG")!="1" and env.get("ACTIONS_STEP_DEBUG","").lower()!="true"
            and re.fullmatch(r"[0-9a-f]{40}",env.get("GITHUB_SHA","")))

def aggregate_holds(core):
    rows = core.db.execute("SELECT id,main,reserve FROM spend WHERE actual IS NULL")
    known={r[0] for r in core.db.execute("SELECT request FROM bounded_uncertain_charges")}
    count=0; bounded=0; held=Decimal(0)
    for op,m,r in rows:
        count+=1; bounded+=int(op in known); held+=exact(m)+exact(r)
    return count,bounded,held

def receipt(store, control, holds, funds, digest, *, source, now=time):
    with stage("private_destination"):
        require(re.fullmatch(r"[0-9a-f]{40}",source) and store.branch=="main"
                and store.verified_path(PROOF)==ROOT+"/"+PROOF and store.read(PROOF)==(None,None))
    started=int(now())
    with stage("budget_read"):
        snap=control("get_budget")
    with stage("status_read"):
        status=control("get_status")
    with stage("budget_contract"):
        require(snap.get("source")=="private_ledger_and_live_owner_policy"
                and re.fullmatch(r"[0-9a-f]{40}",snap.get("ledgerRevision","")))
        rev=snap["ledgerRevision"]; b=snap["budget"]
    with stage("status_contract"):
        require(status.get("source")=="live_control" and status.get("publicationAuthorized") is False
                and status.get("rssEnabled") is False and set(status.get("laneHolds",{}))==CHANNELS)
        flags={k:status[k] for k in ("stopped","privateExecutionConfigured","productionHold","chatHold","claudyHold")}
        require(all(type(v) is bool for v in [*flags.values(), *status["laneHolds"].values()]))
    with stage("budget_contract"):
        require(b.get("timezone")=="Europe/Moscow" and re.fullmatch(r"\d{4}-\d{2}-\d{2}",b["day"]))
        budget={k:str(exact(b[k])) for k in ("mainDailyRub","mainRemainingRub","reserveRemainingRub","rollingCapRub","rollingRemainingRub")}
        blocks={k:b[k] for k in ("overrun","rollingOverrun","unsettledRequest")}
        require(all(type(v) is bool for v in blocks.values()))
    with stage("held_totals"):
        count,bounded,held=holds(rev)
        require(type(count) is int and type(bounded) is int and 0<=bounded<=count and type(held) is Decimal and held>=0)
    with stage("provider_access"):
        f=funds(); credits=f["credits"]; key=f["keyConservative"]
        require(credits.is_finite() and credits>=0 and (key is None or key.is_finite() and key>=0))
        provider = credits if key is None else min(credits,key)
    with stage("snapshot_consistency"):
        require(control("get_budget")==snap and control("get_status")==status and store.read("ledger.sqlite")[1]==rev)
    with stage("observation_window"):
        end=int(now()); require(0<=end-started<120)
    data={"schema":"rss-private-finance-observation-v1","repoSource":BASE,"workflowRevision":source,"ledgerRevision":rev,
          "observedStart":started,"observedEnd":end,"currency":"RUB","inference":False,"approval":False,
          "day":b["day"],"timezone":b["timezone"],**budget,**blocks,**flags,"laneHolds":status["laneHolds"],
          "holdCount":count,"boundedCount":bounded,"totalPendingUpperBoundRub":str(held),
          "credits":str(credits),"keyMode":f["keyMode"],"limitReset":f["limitReset"],
          "keyLimit":None if f["keyLimit"] is None else str(f["keyLimit"]),"keyUsage":str(f["keyUsage"]),
          "keyReportedRemaining":None if f["keyReportedRemaining"] is None else str(f["keyReportedRemaining"]),
          "keyCalculatedRemaining":None if f["keyCalculatedRemaining"] is None else str(f["keyCalculatedRemaining"]),
          "keyConservative":None if key is None else str(key),"availableAfterHoldsRub":str(max(Decimal(0),provider-held))}
    raw=json.dumps(data,ensure_ascii=True,sort_keys=True,allow_nan=False,separators=(",",":")).encode()
    with stage("private_destination"):
        require(len(raw)<4096 and store.verified_path(PROOF)==ROOT+"/"+PROOF and store.read(PROOF)==(None,None))
    with stage("private_write"):
        require(store.write(PROOF,raw,None)==digest(raw))
    with stage("private_verify"):
        require(store.read(PROOF)==(raw,digest(raw)))

def live(env):
    with stage("owner_gate"):
        authorized(env)
    with stage("pinned_setup"):
        cwd=Path.cwd()
        baseline=cwd/"baseline"
        require((baseline/"src/editorial_zen_core.py").is_file())
        sys.path.insert(0,str(baseline))
        from src.editorial_zen_cloud import GitHubStore,CloudCore,REPO,ROOT as STORE_ROOT,STATE,blob_sha
        from src.editorial_zen_chat_mailbox import read_data
        require(REPO==PRIVATE_REPO and STORE_ROOT==ROOT and STATE=="ledger.sqlite")
        store=GitHubStore(env["EDITORIAL_PRIVATE_TOKEN"]); sec=env["ZEN_CORE_INTAKE_SECRET"]
    receipt(store,lambda cmd:read_data(store,cmd,sec),
            lambda rev:CloudCore(store).access(aggregate_holds,change=False,expected_revision=rev),
            lambda:available(env["ROUTERAI_API_KEY"],urllib.request.build_opener(NoRedirect)),
            blob_sha,source=env["GITHUB_SHA"])

def cli():
    try:
        # Never log provider bodies, private IDs, balances, debug output or an exception traceback.
        with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
            with localcontext() as ctx:
                ctx.prec=64
                live(os.environ)
    except StageFailure as exc:
        print("private_funding_receipt=not_confirmed")
        if type(exc.label) is str and exc.label in STAGES:
            print("private_funding_stage="+exc.label)
        return 1
    except Exception:
        print("private_funding_receipt=not_confirmed")
        return 1
    print("private_funding_receipt=verified")
    return 0
if __name__=="__main__":
    raise SystemExit(cli())
