"""Review-only contracts. Absent authenticated provider/dispatch evidence => stop."""
from datetime import datetime,timezone,timedelta
from zoneinfo import ZoneInfo
from contextlib import closing
import sqlite3,re
from .editorial_zen_core import CoreBlocked,amount
from .editorial_cinema_one_shot import funding_room
MSK=ZoneInfo('Europe/Moscow')

def must(ok,code):
    if not ok:raise CoreBlocked(code)

def utc(s):
    must(type(s) is str and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ',s),'time_evidence_missing')
    return datetime.strptime(s,'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)

def event_time(env,lookup,path):
    # lookup must read the authenticated provider-generated run, by ID, NOT
    # the dispatch inputs, RUN_STARTED_AT, a PR comment or runner time.
    row=lookup(env['GITHUB_RUN_ID'])
    must(row['id']==int(env['GITHUB_RUN_ID']) and type(row['run_attempt']) is int and row['run_attempt']==1
        and row['event']=='workflow_dispatch' and row['status']=='in_progress'
        and row['repository']['full_name']==env['GITHUB_REPOSITORY'] and row['head_branch']=='main'
        and row['head_sha']==env['GITHUB_SHA'] and row['path']==path
        and row['actor']['id']==int(env['GITHUB_ACTOR_ID'])==row['triggering_actor']['id']
        and row['actor']['login']==env['GITHUB_ACTOR']==row['triggering_actor']['login'],
        'dispatch_origin_unverified')
    # Run creation and job start are not substitutes for owner consent.
    # lookup must independently verify the protected issuer's accepted
    # dispatch receipt, then correlate it to this authenticated GitHub run.
    receipt=row.get('verifiedOwnerDispatch')
    must(isinstance(receipt,dict) and receipt.get('source')=='private_owner_dispatch_authority'
        and receipt.get('scope')=='science_source_one_shot' and receipt.get('confirmed') is True
        and receipt.get('runId')==str(row['id']) and receipt.get('repo')==env['GITHUB_REPOSITORY']
        and receipt.get('actorId')==env['GITHUB_ACTOR_ID'] and receipt.get('sha')==env['GITHUB_SHA']
        and receipt.get('maxRub')==env['SCIENCE_MAX_RUB'] and receipt.get('expiresUtc')==env['SCIENCE_EXPIRES_UTC'],
        'owner_dispatch_evidence_missing')
    accepted,created=utc(receipt['acceptedUtc']),utc(row['created_at'])
    must(accepted<=created<=accepted+timedelta(minutes=30),'owner_science_window_required')
    return accepted

def window(event,expiry,now):
    exp=utc(expiry); t=now()
    must(event<=t<exp<=event+timedelta(minutes=30),'owner_science_window_required')
    return t

def meter_id(anchor,reading,t):
    # A production adapter does not yet exist. The independent private anchor
    # must authenticate the *intended key*, not merely repeat the metering API.
    must(anchor.get('kind')=='trusted_owner_zen_key_binding_v1' and anchor.get('project')=='Zen Project'
        and anchor.get('revoked') is False and utc(anchor['validFromUtc'])<=t<utc(anchor['validUntilUtc']),
        'zen_key_binding_missing')
    k=anchor.get('providerKeyFingerprint')
    must(type(k) is str and re.fullmatch('[a-f0-9]{64}',k) and reading.get('directKeyFingerprint')==
        reading.get('independentKeyFingerprint')==k,'zen_key_identity_changed')
    start,end=utc(reading['providerPeriodStart']),utc(reading['providerPeriodEnd'])
    observed=utc(reading['observedUtc'])
    must(start<=observed<=t<end and (t-observed)<=timedelta(seconds=60) and
        timedelta(hours=23)<=end-start<=timedelta(hours=25),'provider_period_unconfirmed')
    return (k,start,end),funding_room(reading)

def scope_rows(ledger,job,article,op):
    with closing(sqlite3.connect(':memory:')) as db:
        db.deserialize(ledger);db.execute('pragma trusted_schema=off');db.execute('pragma query_only=on')
        # Entire order, including sibling channels. Unrelated jobs may move. A
        # row with a mismatched ID/article ownership is included on either side.
        prefix=job+'/*'; prior={}
        for table,pred,args in [
            ('jobs','id=?',(job,)),('job_modes','job=?',(job,)),
            ('stage_intents','job=? OR id GLOB ?',(job,prefix)),
            *[(name,'article GLOB ?',(prefix,)) for name in
                ('recovery_attempts','stages','approvals','titles','prose','images')],
            ('spend','(article GLOB ? OR id GLOB ?) AND id<>?',(prefix,prefix,op)),
            ('reconciliations','request GLOB ? OR request IN (SELECT id FROM spend WHERE article GLOB ?)',(prefix,prefix)),
            ('bounded_uncertain_charges','request GLOB ? OR request IN (SELECT id FROM spend WHERE article GLOB ?)',(prefix,prefix))]:
            prior[table]=sorted(tuple(r) for r in db.execute('SELECT * FROM '+table+' WHERE '+pred,args))
        return prior
