"""One owner-dispatched intro revision. Does not advance a stage or release anything.

The public source locks an opaque target, not a private order ID or article text.
Only fixed server reads supply the actual order and frozen evidence. No generic
command-line arguments/configurable endpoints, roles, operation IDs, or retries.
"""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from hmac import compare_digest
from zoneinfo import ZoneInfo
import io
import json
import os
import re
from time import monotonic

from . import editorial_cinema_scoped_receipt as cinema
from .editorial_blocked_revision import prepare_basis
from .editorial_memory import digest
from .editorial_routerai import call
from .editorial_routerai_receipts import recorded_cost, reply_proof, decode_evidence, verified_reply
from .editorial_routerai_two_articles import json_bytes
from .editorial_zen_chat_mailbox import read_data
from .editorial_zen_cloud import CloudCore, GitHubStore, STATE, blob_sha
from .editorial_zen_control import configured_account, configured_guard
from .editorial_zen_core import CoreBlocked, amount

MODEL='deepseek/deepseek-v4-pro-0813'
CAP=Decimal('10');STEP='scoped-text-revision-v1';PATH='/chat/completions'
TARGET='2624141cca3b12e6557d168b5ab22c26ec9c31de06fc130a12c02e1275e9f159'
REPORT='25dbd6e09c9429a658b3dc0fbb8f55b4dc19d4bd94e5a02ba31e692f6c382636'
REPO='kaokshi/kaokshi.github.io'; WF='.github/workflows/zen-private-cinema-intro.yml'


def require(ok, code='revision_unconfirmed'):
    if not ok: raise CoreBlocked(code)


def owner(env):
    require(env.get('GITHUB_REPOSITORY')==REPO and env.get('GITHUB_ACTOR')==env.get('GITHUB_TRIGGERING_ACTOR')=='kaokshi'
            and env.get('GITHUB_ACTOR_ID')=='270664787' and env.get('GITHUB_EVENT_NAME')=='workflow_dispatch'
            and env.get('GITHUB_RUN_ATTEMPT')=='1' and env.get('GITHUB_REF')=='refs/heads/main'
            and env.get('GITHUB_WORKFLOW_REF')==REPO+'/'+WF+'@refs/heads/main'
            and re.fullmatch('[a-f0-9]{40}',env.get('GITHUB_SHA','')) and env.get('TRUSTED_WORKFLOW_SHA')==env['GITHUB_SHA']
            and re.fullmatch('[1-9][0-9]{0,20}',env.get('GITHUB_RUN_ID','')) and not env.get('RUNNER_DEBUG')
            and env.get('ACTIONS_STEP_DEBUG','').lower()!='true' and env.get('CONFIRM_ONE')=='true','owner_dispatch_required')


def quote(body, rows):
    require(set(body)=={'messages','model','reasoning','max_tokens'} and body['model']==MODEL
            and type(body['max_tokens']) is int and body['max_tokens']==1200 and body['reasoning']=={'enabled':False}
            and type(body['messages']) is list and [x['role'] for x in body['messages']]==['system','user']
            and all(set(x)=={'role','content'} and type(x['content']) is str and x['content'] for x in body['messages']))
    rows=[r for r in rows if r.get('id')==MODEL];require(len(rows)==1);r=rows[0];prices=r['pricing'];units=r['pricing_units']
    require(all(units.get(k)=='token' and amount(prices[k])>0 for k in ('prompt','completion')), 'tariff_unverified')
    for k in ('input_cache_write','input_cache_write_1h'):
        if k in prices: require(units.get(k)=='token' and amount(prices[k])>=0, 'tariff_unverified')
    # No new priced modalities/requests silently permitted by provider schema.
    fields={'prompt','completion','input_cache_read','input_cache_write','input_cache_write_1h'}
    require(all(k in fields or amount(v)==0 for k,v in prices.items())
            and all(units.get(k)=='token' for k in fields if k in prices), 'tariff_unverified')
    n=256+sum(len(m['content'].encode()) for m in body['messages']);require(n<=80000)
    with localcontext() as ctx:
        ctx.prec=64
        inp=max(amount(prices[k]) for k in fields-{'completion'} if k in prices)
        bound=n*inp+body['max_tokens']*amount(prices['completion'])
    require(0<bound<=CAP,'revision_quote_over_cap');return bound


def funding_room(meter):
    # The independent project day cap is NOT evidence about provider usage.
    # Reject missing usage_daily even if both provider surfaces return the same
    # key remainder and the lifetime total is explicitly documented.
    require(meter['mirrorMatches'] is True and meter['schemaDeclaresTotal'] is True
            and meter['status']=='daily_readings_agree' and meter['dailyFieldPresent'] is True
            and amount(meter['usageDailyRub'])+amount(meter['reportedRemainingRub'])==amount(meter['declaredDayLimitRub'])
            and amount(meter['verifiedPeriodRemainderRub'])==amount(meter['reportedRemainingRub']),
            'provider_period_unconfirmed')
    left=amount(meter['reportedRemainingRub']);require(left<=amount(meter['declaredDayLimitRub']))
    return min(amount(meter['creditsRub']),left)


def _fresh(start, end):
    # Same period boundaries as the independent read-only observation.
    require(0 <= (end - start).total_seconds() < 120 and all(
        start.astimezone(tz).date() == end.astimezone(tz).date()
        for tz in (timezone.utc, ZoneInfo("Europe/Moscow"))), 'provider_observation_stale')


def _checked_room(reading, pin):
    observed = reading.get('keyFingerprint') if type(reading) is dict else None
    require(type(observed) is str and re.fullmatch('[0-9a-f]{64}', observed)
            and compare_digest(observed, pin), 'project_key_unconfirmed')
    return funding_room(reading)


def other_risk(c, operation):
    c.check_billing_links(); held=Decimal(0)
    for r in c.db.execute('SELECT s.id,s.main,s.reserve,b.maximum,b.evidence_sha FROM spend s LEFT JOIN '
                          'bounded_uncertain_charges b ON s.id=b.request WHERE s.actual IS NULL AND s.id<>?',(operation,)):
        risk=amount(r[1])+amount(r[2]);require(r[3] is not None and 0<amount(r[3])<=risk
            and re.fullmatch('[a-f0-9]{64}',r[4] or ''),'unbounded_charge');held+=risk
    return held


def run(env, *, live, frozen, meter, control, account, budget, token, router=call):
    owner(env)
    # Never learn the expected identity from this request, its bearer or a
    # dispatch parameter. A missing independent project pin is a free stop.
    pin = env.get('ZEN_PROJECT_KEY_FINGERPRINT')
    require(type(pin) is str and re.fullmatch('[0-9a-f]{64}', pin), 'project_key_unconfirmed')
    cloud=CloudCore(live);tip=live.api('/git/ref/heads/main');ref=tip['object']['sha']
    require(tip['ref']=='refs/heads/main' and tip['object']['type']=='commit' and re.fullmatch('[a-f0-9]{40}',ref))
    archive=frozen(ref); require(archive.branch==ref and live.branch=='main');cache={}
    def read_at(commit,name):
        require(commit==ref)
        if name not in cache:cache[name]=archive.read(name)
        return cache[name]
    _,ledger_sha=read_at(ref,STATE)
    def target(c):
        rows=[r[0] for r in c.db.execute("SELECT article FROM stages WHERE stage='edit'") if digest(r[0])==TARGET]
        require(len(rows)==1 and rows[0].endswith('/cinema/1'));return rows[0]
    art=cloud.access(target,expected_revision=ledger_sha); prefix='articles/'+TARGET+'/'; op=art+'/'+STEP
    b=prepare_basis(art,source_commit=ref,read_at=read_at,report_sha256=REPORT,private_ledger_blob=ledger_sha)
    require(b.article==art and b.operation==op and b.variant=='cinema-intro' and b.original_editor_model!=MODEL and b.original_author_model!=MODEL)
    body=cinema.request_preview(read_at,b,MODEL); fp=digest(json_bytes({'path':PATH,'body':body}))
    def current_price():return quote(body,router('/models',token,limit=8000000,exact_numbers=True)['data'])
    bound=current_price(); job=art.split('/')[0]
    def clear():require(control(job,'autonomous')==b.mode_revision,'control_mode_changed')
    def funds():
        started_at = datetime.now(timezone.utc)
        room = _checked_room(meter(token), pin)
        _fresh(started_at, datetime.now(timezone.utc))
        return room, started_at
    def policy(c, rev):
        snap=budget(); bb=snap['budget']; require(snap['source']=='private_ledger_and_live_owner_policy' and snap['ledgerRevision']==rev
            and bb['day']==c.day() and bb['timezone']=='Europe/Moscow' and bb['overrun'] is False and bb['rollingOverrun'] is False)
        c.main=amount(bb['mainDailyRub']); c.rolling_cap=amount(bb['rollingCapRub']);require(1<=c.main<=10000 and c.rolling_cap==30*c.main)
        require(c.budget(c.day())['mainRemainingRub']==bb['mainRemainingRub'] and amount(bb['mainRemainingRub'])>=bound,'insufficient_day_room')
    clear();room,first_read=funds()
    def preflight(c):
        require(c.article_work(art)[1]=='edit' and not c.checked_spend(op)); policy(c,ledger_sha)
        require(other_risk(c,op)+bound<=room,'insufficient_provider_room')
    cloud.access(preflight,expected_revision=ledger_sha)
    claim_name=prefix+'inputs/'+STEP+'-claim.json'; claim=json_bytes({'schema':'zen-core/private-intro-claim-v1',
        'run':env['GITHUB_RUN_ID'],'workflow':env['GITHUB_SHA'],'basis':b.evidence_sha256,'source':ref,'ledger':ledger_sha,
        'fingerprint':fp,'operation':op,'boundRub':str(bound),'capRub':str(CAP),'publicationAuthorized':False})
    require(live.read(claim_name)==(None,None) and live.read(prefix+'requests/'+STEP+'.json')==(None,None)
            and live.read(prefix+'requests/'+STEP+'.generation.json')==(None,None),'revision_already_claimed')
    # Atomic create, not immutable(): a collision, including identical content,
    # or an ambiguous write NEVER grants permission to call the model.
    _fresh(first_read, datetime.now(timezone.utc))
    require(live.write(claim_name,claim,None)==blob_sha(claim));require(live.read(claim_name)==(claim,blob_sha(claim)))
    def reserve(c):
        preflight(c);c.reserve_call(op,art,'edit','required_correction',bound)
    cloud.access(reserve,change=True,expected_revision=ledger_sha);account('claim',job,op,None)
    # Use the shared exclusive account lock, not a channel-only lock: no new
    # partner spend between the final rate/headroom check and dispatch.
    clear(); require(current_price()<=bound,'tariff_changed');room,final_read=funds()
    def last(c):
        row=c.checked_spend(op);require(row and row['actual'] is None and amount(row['main'])+amount(row['reserve'])==bound
            and c.article_work(art)[1]=='edit' and other_risk(c,op)+bound<=room,'funding_or_scope_changed')
    cloud.access(last)
    fresh=budget(); bb=fresh['budget']
    require(fresh['source']=='private_ledger_and_live_owner_policy' and fresh['ledgerRevision']==live.read(STATE)[1]
            and bb['overrun'] is False and bb['rollingOverrun'] is False and amount(bb['mainRemainingRub'])>=0
            and amount(bb['rollingRemainingRub'])>=0,'funding_or_scope_changed')
    require(live.read(claim_name)==(claim,blob_sha(claim)));clear()
    name=prefix+'requests/'+STEP;generation=None
    def observed(g):
        nonlocal generation
        require(generation is None and re.fullmatch(r'rai-[a-zA-Z0-9_-]{1,180}',g));generation=g
        live.immutable(name+'.generation.json',json_bytes({'schema':'zen-core/provider-generation-v1','operation':op,
                   'model':MODEL,'fingerprint':fp,'generationId':g}))
    _fresh(final_read, datetime.now(timezone.utc))
    _fresh(first_read, datetime.now(timezone.utc))
    started=monotonic(); answer=router(PATH,token,body,limit=350000,timeout=180,exact_numbers=True,on_generation_id=observed)
    proof=reply_proof(op,MODEL,fp,answer,generation)
    response=json.dumps({'fingerprint':fp,'answer':answer,'transport_seconds':round(monotonic()-started,3),**proof},
                        ensure_ascii=False,default=str).encode();live.immutable(name+'.json',response)
    # No confirmed generation header or no authenticated matching saved receipt:
    # never convert the pending charge to an actual amount or close the account.
    # Preserve the returned body for reconciliation; never make another POST.
    real, gen=live.read(name+'.json')[0],live.read(name+'.generation.json')[0]
    require(generation is not None and real==response and type(gen) is bytes
            and verified_reply(decode_evidence(real),gen,op,MODEL,fp)
            and decode_evidence(gen)['generationId']==generation,'revision_receipt_unverified')
    paid=amount(recorded_cost(real,answer['usage'])); cloud.access(lambda c:c.settle(op,paid),change=True)
    account('close',job,op,'settled');require(0<paid<=bound<=CAP,'provider_overrun')
    settled=cloud.access(lambda c:dict(c.checked_spend(op)))
    candidate=cinema.verify_candidate(read_at,b,MODEL,reply=real,generation=gen,charge=settled,max_rub=bound)
    original=read_at(ref,prefix+'cinema/deepseek-edited.md')[0]
    require(cinema.recheck_for_original_runner(candidate,original,expected_output=candidate.output_sha256).encode()==candidate.source)
    dest=prefix+'revisions/'+STEP+'/';live.immutable(dest+'candidate.md',candidate.source)
    live.immutable(dest+'review.json',json_bytes({'schema':'zen-core/unapproved-revision-v1','operation':op,
        'parentSha256':b.parent_text_sha256,'candidateSha256':candidate.output_sha256,'receiptSha256':digest(real),
        'generationSha256':digest(gen),'sourceCommit':ref,'claimSha256':digest(claim),'freshStructuralQA':True,
        'fullEditorialQA':'pending','publicationAuthorized':False,'rssEnabled':False}))


def cli():
    try:
        # Never expose private inputs, errors from provider bodies or financial data in Action logs.
        with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
            owner(os.environ);pt=os.environ['EDITORIAL_PRIVATE_TOKEN'];live=GitHubStore(pt)
            from tools.rss_funding_screen.period import collect_observation
            run(os.environ,live=live,frozen=lambda r:GitHubStore(pt,r),meter=collect_observation,control=configured_guard(),
                account=configured_account(),budget=lambda:read_data(live,'get_budget',os.environ['ZEN_CORE_INTAKE_SECRET']),
                token=os.environ['ROUTERAI_API_KEY'])
    except Exception as exc:
        known={'project_key_unconfirmed','provider_observation_stale','provider_period_unconfirmed','revision_quote_over_cap','tariff_unverified','tariff_changed',
               'unbounded_charge','insufficient_provider_room','insufficient_day_room','resume_ledger_changed',
               'revision_already_claimed','owner_dispatch_required','blocked_revision_basis_unverified',
               'control_blocked','control_mode_changed','account_claim_rejected','account_gate_unavailable',
               'provider_overrun','revision_receipt_unverified','actual_exceeds_reservation','cinema_scoped_revision_receipt_or_reply_invalid',
               'cinema_scoped_revision_candidate_blocked'}
        reason=str(exc) if type(exc) is CoreBlocked and str(exc) in known else 'revision_unconfirmed'
        print('Private intro revision stopped: '+reason+'. No automatic retry.');return 1
    print('Private candidate saved for fresh review. No release.');return 0

if __name__=='__main__':raise SystemExit(cli())
