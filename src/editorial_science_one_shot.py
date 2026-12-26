"""One separately owner-dispatched science correction, not an extra general retry. Does not advance a stage or release anything.

The public source locks an opaque target, not a private order ID or article text.
Only fixed server reads supply the actual order and frozen evidence. No generic
command-line arguments/configurable endpoints, roles, operation IDs, or retries.
"""
from decimal import Decimal, localcontext
import json
import re
from time import monotonic

from datetime import datetime, timezone
from . import editorial_science_scoped_candidate as science
from .editorial_cinema_one_shot import funding_room,other_risk
from .editorial_blocked_revision import prepare_basis
from . import editorial_science_repair_guards as guard
from .editorial_memory import digest
from .editorial_routerai_receipts import recorded_cost, reply_proof, decode_evidence, verified_reply
from .editorial_routerai_two_articles import json_bytes
from .editorial_zen_cloud import CloudCore, STATE, blob_sha
from .editorial_zen_core import CoreBlocked, amount

MODEL='deepseek/deepseek-v4-pro-0813'
CAP=Decimal('10');STEP='scoped-text-revision-v1';PATH='/chat/completions'
TARGET=science.TARGET
REPO='kaokshi/kaokshi.github.io'; WF='.github/workflows/zen-private-science-facts.yml'


def require(ok, code='revision_unconfirmed'):
    if not ok: raise CoreBlocked(code)


def owner(env):
    require(env.get('GITHUB_REPOSITORY')==REPO and env.get('GITHUB_ACTOR')==env.get('GITHUB_TRIGGERING_ACTOR')=='kaokshi'
            and env.get('GITHUB_ACTOR_ID')=='270664787' and env.get('GITHUB_EVENT_NAME')=='workflow_dispatch'
            and env.get('GITHUB_RUN_ATTEMPT')=='1' and env.get('GITHUB_REF')=='refs/heads/main'
            and env.get('GITHUB_WORKFLOW_REF')==REPO+'/'+WF+'@refs/heads/main'
            and re.fullmatch('[a-f0-9]{40}',env.get('GITHUB_SHA','')) and env.get('TRUSTED_WORKFLOW_SHA')==env['GITHUB_SHA']
            and re.fullmatch('[1-9][0-9]{0,20}',env.get('GITHUB_RUN_ID','')) and not env.get('RUNNER_DEBUG')
            and env.get('ACTIONS_STEP_DEBUG','').lower()!='true' and env.get('CONFIRM_SCIENCE_ONE')=='true','owner_dispatch_required')


def quote(body, rows):
    require(set(body)=={'messages','model','reasoning','max_tokens'} and body['model']==MODEL
            and type(body['max_tokens']) is int and body['max_tokens']==4096 and body['reasoning']=={'enabled':False}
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


def approved_cap(env, now, event):
    value=env.get('SCIENCE_MAX_RUB','')
    require(type(value) is str and re.fullmatch(r'(?:[0-9]|10)(?:[.][0-9]{1,2})?',value)
        and 0<amount(value)<=CAP,'owner_science_cap_required')
    expiry=env.get('SCIENCE_EXPIRES_UTC','')
    require(type(expiry) is str and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z',expiry),
            'owner_science_window_required')
    guard.window(event,expiry,now)
    return amount(value)

def reconcile_not_sent(live,cloud,prefix,op,expected_day,bound):
    """Finish only a definite pre-transport denial with two durable witnesses.
    Does not call the account service/transport. Unknown close or missing proof
    intentionally leaves the pending hold and sealed claim for reconciliation.
    """
    terminal=prefix+'inputs/'+STEP+'-not-sent.json'
    def stable(n):
        data,rev=live.read(n)
        require(type(data) is bytes and blob_sha(data)==rev,'not_sent_evidence_missing')
        return data
    claim=stable(prefix+'inputs/'+STEP+'-claim.json');cl=decode_evidence(claim)
    proof=stable(terminal); p=decode_evidence(proof);ack=decode_evidence(stable(terminal+'.account-ack.json'))
    require(cl['operation']==op and cl['budgetDay']==expected_day and amount(cl['boundRub'])==bound
        and p=={'outcome':'not_sent','operation':op,'run':cl['run'],'claimSha256':digest(claim)}
        and ack['operation']==op and ack['notSentSha256']==digest(proof)
        and ack['account'] in ('closed_not_sent','definitely_denied')
        and live.read(prefix+'requests/'+STEP+'.json')==(None,None)
        and live.read(prefix+'requests/'+STEP+'.generation.json')==(None,None))
    def finish(c):
        row=c.checked_spend(op);require(row and row['article']+'/'+STEP==op and row['day']==expected_day
            and row['stage']=='visual_plan' and row['slot'] is None and row['reason']=='required_correction')
        if row['actual'] is not None:
            r=c.db.execute('SELECT evidence_sha FROM reconciliations WHERE request=?',(op,)).fetchone()
            require(amount(row['actual'])==0 and r and r[0]==digest(proof))
        else:
            require(amount(row['main'])+amount(row['reserve'])==bound)
            c.reconcile(op,0,digest(proof))
    cloud.access(finish,change=True)
    live.immutable(terminal+'.account.json',json_bytes({'notSentSha256':digest(proof),'account':ack['account'],'ledger':'zero_reconciled'}))

def run(env, *, live, frozen, meter, control, account, budget, token, router, capture,
        anchor,dispatch,report_selector,now=lambda:datetime.now(timezone.utc)):
    require(callable(router) and callable(capture),'review_adapter_required')
    env=dict(env);owner(env);event=guard.event_time(env,dispatch,WF);cap=approved_cap(env,now,event);cloud=CloudCore(live);tip=live.api('/git/ref/heads/main');ref=tip['object']['sha']
    require(tip['ref']=='refs/heads/main' and tip['object']['type']=='commit' and re.fullmatch('[a-f0-9]{40}',ref))
    archive=frozen(ref); require(archive.branch==ref and live.branch=='main');cache={}
    def read_at(commit,name):
        require(commit==ref)
        if name not in cache:cache[name]=archive.read(name)
        return cache[name]
    _,ledger_sha=read_at(ref,STATE)
    def target(c):
        rows=[r[0] for r in c.db.execute("SELECT article FROM stages WHERE stage='visual_plan'") if digest(r[0])==TARGET]
        require(len(rows)==1 and rows[0].endswith('/science/1'));return rows[0]
    art=cloud.access(target,expected_revision=ledger_sha); prefix='articles/'+TARGET+'/'; op=art+'/'+STEP
    report=report_selector(archive,art);require(type(report) is str and re.fullmatch('[a-f0-9]{64}',report))
    b=prepare_basis(art,source_commit=ref,read_at=read_at,report_sha256=report,private_ledger_blob=ledger_sha)
    require(b.article==art and b.operation==op and b.variant=='science-source-facts' and b.original_editor_model!=MODEL and b.original_author_model!=MODEL)
    packet,body=science.preview(read_at,b,capture); fp=digest(json_bytes({'path':PATH,'body':body}))
    def current_price():return quote(body,router('/models',token,limit=8000000,exact_numbers=True)['data'])
    bound=current_price();require(bound<=cap,'revision_quote_over_cap');job=art.split('/')[0]
    def clear():require(control(job,'autonomous')==b.mode_revision,'control_mode_changed')
    def funds():
        trusted=anchor()
        reading=meter(token)
        return (*guard.meter_id(trusted,reading,now()),trusted,reading)
    day=now().astimezone(guard.MSK).date().isoformat()
    def policy(c, rev):
        snap=budget(); bb=snap['budget']; require(snap['source']=='private_ledger_and_live_owner_policy' and snap['ledgerRevision']==rev
            and bb['day']==c.day()==day and bb['timezone']=='Europe/Moscow' and bb['overrun'] is False and bb['rollingOverrun'] is False)
        c.main=amount(bb['mainDailyRub']); c.rolling_cap=amount(bb['rollingCapRub']);require(1<=c.main<=10000 and c.rolling_cap==30*c.main)
        require(c.budget(c.day())['mainRemainingRub']==bb['mainRemainingRub'] and c.budget(c.day())['rollingRemainingRub']==bb['rollingRemainingRub'] and min(amount(bb['rollingRemainingRub']),amount(bb['mainRemainingRub']))>=bound,'insufficient_day_room')
    clear();identity,room,_,_=funds()
    def preflight(c):
        require(c.article_work(art)[1]=='visual_plan' and not c.checked_spend(op)); policy(c,ledger_sha)
        require(other_risk(c,op)+bound<=room,'insufficient_provider_room')
    cloud.access(preflight,expected_revision=ledger_sha)
    claim_name=prefix+'inputs/'+STEP+'-claim.json'; claim=json_bytes({'schema':'zen-core/private-science-fact-claim-v1',
        'run':env['GITHUB_RUN_ID'],'workflow':env['GITHUB_SHA'],'basis':b.evidence_sha256,'source':ref,'ledger':ledger_sha,
        'reportSha256':report,'dispatchedUtc':event.strftime('%Y-%m-%dT%H:%M:%SZ'),'budgetDay':day,
        'keyId':identity[0],'fingerprint':fp,'operation':op,'boundRub':str(bound),'capRub':str(cap),'sourcePacketSha256':packet.fingerprint,'expiresUtc':env['SCIENCE_EXPIRES_UTC'],'publicationAuthorized':False})
    require(live.read(claim_name)==(None,None) and live.read(prefix+'requests/'+STEP+'.json')==(None,None)
            and live.read(prefix+'requests/'+STEP+'.generation.json')==(None,None)
            and live.read(prefix+'inputs/'+STEP+'-evidence.json')==(None,None)
            and live.read(prefix+'revisions/'+STEP+'/candidate.md')==(None,None)
            and live.read(prefix+'revisions/'+STEP+'/review.json')==(None,None)
            and all(live.read(prefix+'inputs/'+STEP+'-not-sent.json'+suffix)==(None,None)
                    for suffix in ('','.account.json','.account-ack.json')),'revision_already_claimed')
    # Atomic create, not immutable(): a collision, including identical content,
    # or an ambiguous write NEVER grants permission to call the model.
    require(live.write(claim_name,claim,None)==blob_sha(claim));require(live.read(claim_name)==(claim,blob_sha(claim)))
    def reserve(c):
        preflight(c);c.reserve_call(op,art,'visual_plan','required_correction',bound)
    # Once the claim exists never recreate it. Unknown CAS/ack outcomes are
    # reconciliation cases; absence of a response is not proof of a charge.
    reserved=False;account_known=None
    name=prefix+'requests/'+STEP;terminal=prefix+'inputs/'+STEP+'-not-sent.json'
    try:
        cloud.access(reserve,change=True,expected_revision=ledger_sha);reserved=True
        try:
            ack=account('claim',job,op,None)
            require(isinstance(ack,dict) and ack.get('claimed') is True,'account_claim_unknown')
            account_known=True
        except CoreBlocked as exc:
            if str(exc)=='account_claim_rejected':account_known=False
            raise
        live.immutable(prefix+'inputs/'+STEP+'-evidence.json',packet.data)
        require(live.read(prefix+'inputs/'+STEP+'-evidence.json')==(packet.data,blob_sha(packet.data)))
        # Ensure the full historical evidence can still be reopened under this
        # new candidate before purchasing anything. Absent original selection /
        # delivery are also part of the contract. Only our just-created claim
        # and live ledger may differ from the frozen snapshot before transport.
        for key,pair in cache.items():
            if key not in (STATE,claim_name):require(live.read(key)==pair,'private_lineage_changed')
        hist_raw,_=read_at(ref,STATE)
        current_raw,current_rev=live.read(STATE);require(type(current_raw) is bytes and blob_sha(current_raw)==current_rev)
        require(guard.scope_rows(hist_raw,job,art,op)==guard.scope_rows(current_raw,job,art,op),'private_lineage_changed')
        clear(); require(current_price()<=bound,'tariff_changed'); ident2,room,last_anchor,last_reading=funds()
        require(ident2==identity,'zen_key_identity_changed')
        require(live.read(claim_name)==(claim,blob_sha(claim)));clear()
        fresh=budget(); rev=fresh['ledgerRevision'];bb=fresh['budget']
        require(fresh['source']=='private_ledger_and_live_owner_policy' and rev==current_rev and bb['timezone']=='Europe/Moscow'
            and bb['day']==day and bb['overrun'] is False and bb['rollingOverrun'] is False)
        def last(c):
            row=c.checked_spend(op)
            c.main=amount(bb['mainDailyRub']); c.rolling_cap=amount(bb['rollingCapRub'])
            require(1<=c.main<=10000 and c.rolling_cap==30*c.main)
            local=c.budget(c.day())
            require(row and row['day']==c.day()==bb['day']==day and row['actual'] is None
                and row['article']==art and row['stage']=='visual_plan' and row['reason']=='required_correction'
                and row['slot'] is None and amount(row['main'])+amount(row['reserve'])==bound
                and c.article_work(art)[1]=='visual_plan' and other_risk(c,op)+bound<=room
                and all(local[k]==bb[k] for k in ('mainRemainingRub','rollingRemainingRub','overrun','rollingOverrun')),
                'funding_or_scope_changed')
        cloud.access(last,expected_revision=rev)
        require(live.read(STATE)[1]==rev,'resume_ledger_changed')
        t=guard.window(event,env['SCIENCE_EXPIRES_UTC'],now)
        require(guard.meter_id(last_anchor,last_reading,t)==(identity,room) and identity[1]<=t<identity[2] and t.astimezone(guard.MSK).date().isoformat()==day,'funding_or_scope_changed')
    except Exception:
        # This handler encloses pre-transport code ONLY. A provider exception,
        # lost generation id or any failure after entering router can never
        # acquire the following not-sent witness or release the reservation.
        proof=json_bytes({'outcome':'not_sent','operation':op,'run':env['GITHUB_RUN_ID'],'claimSha256':digest(claim)})
        require(live.read(claim_name)==(claim,blob_sha(claim)) and live.read(name+'.json')==(None,None)
                and live.read(name+'.generation.json')==(None,None))
        live.immutable(terminal,proof);require(live.read(terminal)==(proof,blob_sha(proof)))
        if reserved and account_known is not None:
            if account_known:
                acknowledged=account('close',job,op,'not_sent')
                require(isinstance(acknowledged,dict) and acknowledged.get('closed') is True,'account_close_unconfirmed')
            # Only after the account outcome is known, record immutable zero in
            # Core, linked to this definite pre-transmission refusal. An
            # ambiguous close/write keeps the pending hold (never tries POST).
            live.immutable(terminal+'.account-ack.json',json_bytes({'operation':op,'notSentSha256':digest(proof),
                'account':'closed_not_sent' if account_known else 'definitely_denied'}))
            reconcile_not_sent(live,cloud,prefix,op,day,bound)
        raise
    name=prefix+'requests/'+STEP;generation=None
    def observed(g):
        nonlocal generation
        require(generation is None and re.fullmatch(r'rai-[a-zA-Z0-9_-]{1,180}',g));generation=g
        live.immutable(name+'.generation.json',json_bytes({'schema':'zen-core/provider-generation-v1','operation':op,
                   'model':MODEL,'fingerprint':fp,'generationId':g}))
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
    candidate=science.candidate(read_at,b,packet,body,real,gen,settled,bound)
    dest=prefix+'revisions/'+STEP+'/';live.immutable(dest+'candidate.md',candidate.source)
    live.immutable(dest+'review.json',json_bytes({'schema':'zen-core/unapproved-revision-v1','operation':op,
        'inputSha256':packet.fingerprint,'fullFactQA':'pending','parentSha256':b.parent_text_sha256,'candidateSha256':candidate.output_sha256,'receiptSha256':digest(real),
        'generationSha256':digest(gen),'sourceCommit':ref,'claimSha256':digest(claim),'freshStructuralQA':True,
        'fullEditorialQA':'pending','publicationAuthorized':False,'rssEnabled':False}))


# Intentionally no registered CLI and no default live inference transport.
# Only the synthetic test suite currently calls run(). Future activation is
# a separate owner-reviewed change; applying this patch cannot activate it.
if __name__=='__main__':
    raise SystemExit('review_only: no live adapter installed')
