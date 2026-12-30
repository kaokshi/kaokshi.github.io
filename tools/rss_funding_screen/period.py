"""One read-only daily-key observation. Never grants spending authority."""
import hashlib
from hmac import compare_digest
import io
import json
import os
import re
import sys
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal as D, localcontext
from http.client import HTTPSConnection
from pathlib import Path
from zoneinfo import ZoneInfo

# screen.py is imported only from the same reviewed checkout; -I excludes HOME/PYTHONPATH.
sys.path.insert(0,str(Path(__file__).resolve().parent))
import screen as base

WORKFLOW='.github/workflows/zen-private-key-period.yml'
FRESH_ROOT='private-finance/key-period/by-run'
NOTE='private-finance/rss-launch-30-20261222/key-period-v1.json'
VERSIONS={'2025-03-26','2025-06-18','2025-11-25'}
TOTAL_WORDS=re.compile(r'lifetime|all[ -]time|total usage|total spend|за вс[её] время|суммарн.*расход|израсходовано всего',re.I)
PERIOD_WORDS=re.compile(r'daily|today|per day|weekly|monthly|period|сегодн|сутк|день|дневн|недел|месяц|период',re.I)


def require(value):
    if not value: raise ValueError('unverified')


STAGES=frozenset({'owner_context','trusted_setup','private_destination','rest_key','rest_credits',
    'mcp_handshake','mcp_catalog','mcp_balance','key_identity_format','key_month_value','key_metadata_changed',
    'project_pin_missing','project_key_mismatch','key_identity_changed','key_monthly_changed','key_identity_and_monthly_changed',
    'meter_contract','observation_window','private_encode','private_write','private_verify'})


class StageFailure(ValueError):
    def __init__(self,code):
        self.code=code


@contextmanager
def stage(code):
    require(type(code) is str and code in STAGES)
    try:
        yield
    except StageFailure:
        raise
    except Exception:
        raise StageFailure(code) from None


def parse(raw):
    require(isinstance(raw,(str,bytes)) and 0<len(raw)<=524288)
    # Reject duplicate fields anywhere and any NaN/Infinity, even in unrelated metadata.
    return json.loads(raw,parse_float=D,object_pairs_hook=base.unique,parse_constant=lambda _:require(False))


def rub(value, *, string=False):
    if type(value) is str and string:
        require(len(value)<=64 and re.fullmatch(r'[0-9]+(?:\.[0-9]+)?',value));value=D(value)
    require(type(value) in (D,int));n=D(value)
    require(n.is_finite() and 0<=n<=D('1e15') and -36<=n.as_tuple().exponent<=16 and len(n.as_tuple().digits)<=55)
    return n


def wire(key,op,version='2025-03-26',sid=None,*,connection=HTTPSConnection):
    # No arbitrary route, RPC method, tool name, arguments, or URL can reach the wire.
    require(type(key) is str and re.fullmatch(r'[!-~]{8,512}',key) and not key.startswith('rmcp_'))
    require(version in VERSIONS and (sid is None or re.fullmatch(r'[!-~]{1,180}',sid)))
    fixed={'key':None,'credits':None,
           'start':('initialize',1,{'protocolVersion':version,'capabilities':{},'clientInfo':{'name':'editorial-read-only','version':'1'}}),
           'ack':('notifications/initialized',None,{}),'list':('tools/list',2,{}),
           'balance':('tools/call',3,{'name':'get_balance','arguments':{}})}
    require(op in fixed);spec=fixed[op];headers={'Authorization':'Bearer '+key,'Accept':'application/json','Cache-Control':'no-store'}
    path='/api/v1/'+(op if spec is None else 'mcp');body=None
    if spec:
        headers.update({'Content-Type':'application/json','Accept':'application/json, text/event-stream','MCP-Protocol-Version':version})
        if sid:headers['Mcp-Session-Id']=sid
        rpc={'jsonrpc':'2.0','method':spec[0],'params':spec[2]}
        if spec[1] is not None:rpc['id']=spec[1]
        body=json.dumps(rpc).encode()
    conn=connection('routerai.ru',timeout=12)
    try:
        conn.request('GET' if spec is None else 'POST',path,body=body,headers=headers)
        resp=conn.getresponse();ns=resp.getheader('Mcp-Session-Id') or sid
        require(ns is None or (re.fullmatch(r'[!-~]{1,180}',ns) and sid in (None,ns)))
        if op=='ack':require(resp.status in (200,202,204));return {},ns
        require(resp.status==200);mime=(resp.getheader('Content-Type') or '').split(';')[0].strip().lower();lim=524288 if spec else 65536
        if spec and mime=='text/event-stream':
            for _ in range(64):
                b=resp.readline(lim+1);lim-=len(b);require(b and lim>=0)
                if b.startswith(b'data:'):raw=b[5:];break
            else:raise ValueError('unverified')
        else:
            require(mime=='application/json');raw=resp.read(lim+1);require(len(raw)<=lim)
        row=parse(raw);require(type(row) is dict and 'error' not in row)
        if not spec:return row['data'],ns
        require(row.get('jsonrpc')=='2.0' and type(row.get('id')) is int and row['id']==spec[1] and type(row.get('result')) is dict)
        return row['result'],ns
    finally:conn.close()


def schema_total(t):
    result=[]
    def walk(v,depth):
        require(depth<=32)
        if type(v) is list:
            for x in v:walk(x,depth+1)
        elif type(v) is dict:
            props=v.get('properties')
            if type(props) is dict and 'usage_rub' in props:
                result.append(props['usage_rub'].get('description',''))
            for x in v.values():walk(x,depth+1)
    walk(t,0)
    return bool(result) and all(type(d) is str and TOTAL_WORDS.search(d) and not PERIOD_WORDS.search(d) and not re.search(r'\b(?:not|except|excluding|maybe|unknown|не|кроме)\b',d,re.I) for d in result)


def same(a,b):
    if type(a) is dict:
        return type(b) is dict and a.keys()==b.keys() and all(same(v,b[k]) for k,v in a.items())
    if type(a) is list:
        return type(b) is list and len(a)==len(b) and all(same(v,w) for v,w in zip(a,b))
    if type(a) in (int,D):return type(b) in (int,D) and a==b
    return type(a) is type(b) and a==b


def decode_meter(tool):
    require(tool.get('isError',False) is False)
    a=tool.get('structuredContent');t=tool.get('content')
    if t is not None:
        require(type(t) is list and len(t)==1 and t[0].get('type')=='text');b=parse(t[0]['text'])
        require(a is None or same(a,b));a=b
    require(type(a) is dict and not a.get('isError') and 'error' not in a)
    require(('key' in a)^('key_limit_rub' in a));k=a.get('key',a.get('key_limit_rub'))
    require(type(k) is dict and 'error' not in k)
    return tuple(rub(x,string=True) for x in (a['balance_rub'],k['limit_rub'],k['limit_remaining_rub'],k['usage_rub']))


def collect(key,*,request=wire):
    def direct():
        k,_=request(key,'key');c,_=request(key,'credits')
        require(type(k) is dict and type(c) is dict and k.get('disabled') is False and k.get('limit_reset')=='daily')
        limit,remaining,usage,credits=(rub(k['limit']),rub(k['limit_remaining']),rub(k['usage']),rub(c['credits']))
        require(0<limit and remaining<=limit)
        day=rub(k['usage_daily']) if 'usage_daily' in k else None
        return credits,limit,remaining,usage,day
    direct1=direct()
    start,sid=request(key,'start');v=start.get('protocolVersion');require(v in VERSIONS)
    _,sid=request(key,'ack',v,sid);catalog,sid=request(key,'list',v,sid);tools=catalog.get('tools');require(type(tools) is list and not catalog.get('nextCursor'))
    balanced=[t for t in tools if t.get('name')=='get_balance'];require(len(balanced)==1);t=balanced[0]
    require(type(t.get('inputSchema')) is dict and not t['inputSchema'].get('required') and t.get('annotations',{}).get('readOnlyHint',True) is True)
    total=schema_total(t.get('outputSchema'))
    result,_=request(key,'balance',v,sid);mirror=decode_meter(result)
    require(direct1==direct());credits,limit,remaining,usage,day=direct1
    matched=(credits,limit,remaining,usage)==mirror
    status=('hold_meter_disagrees' if not matched else 'hold_usage_scope_unknown' if not total else
            'hold_daily_reading_missing' if day is None else
            'hold_daily_reading_conflicts' if day!=limit-remaining or day>usage else 'daily_readings_agree')
    return {'status':status,'dailyFieldPresent':day is not None,'mirrorMatches':matched,'schemaDeclaresTotal':total,
            'creditsRub':str(credits),'declaredDayLimitRub':str(limit),'reportedRemainingRub':str(remaining),
            'usageRub':str(usage),'usageDailyRub':None if day is None else str(day),
            'verifiedPeriodRemainderRub':str(min(remaining,limit-day)) if status=='daily_readings_agree' else None}


def key_id_fingerprint(value, token):
    require(type(value) is str and type(token) is str and token not in value)
    return inventory_id_fingerprint(value)


def inventory_id_fingerprint(value):
    # GET /v1/key -> KeyResponse.data -> Key.hash in https://routerai.ru/api/openapi.json:
    # an opaque JSON string (no declared charset, pattern or digest encoding). The
    # authentication guide distinguishes this rotation-stable ID from the bearer token.
    # Apply a conservative local size/control policy, not a made-up hash alphabet.
    # Never normalize, strip, URL-decode, or round-trip the value through a path.
    require(type(value) is str and 1 <= len(value) <= 256 and value.isprintable()
            and not any(c.isspace() for c in value)
            and not value.casefold().startswith(('sk-', 'rmcp_')))
    raw=value.encode('utf-8', errors='strict')
    require(len(raw) <= 256)
    # Identical byte domain for previously accepted ASCII IDs. Only this fingerprint
    # goes into the private receipt; no (possibly sensitive) provider field is logged.
    return hashlib.sha256(b'private-routerai-stable-key-id-v1\0'+raw).hexdigest()


def collect_observation(key,*,request=wire):
    # Observation only. Do not change collect(), which is also called by the independent payer.
    # Record optional canonical ancillary fields from both of the already-issued direct reads.
    evidence=[]
    def record(*args):
        op=args[1]
        labels={'key':'rest_key','credits':'rest_credits','start':'mcp_handshake','ack':'mcp_handshake',
                'list':'mcp_catalog','balance':'mcp_balance'}
        with stage(labels[op]):
            row,sid=request(*args)
        if op=='key':
            with stage('rest_key'):
                require(type(row) is dict)
            with stage('key_identity_format'):
                # Missing ancillary metadata remains unknown; a *present* invalid ID is never
                # silently discarded or replaced with the token, key name or another identifier.
                fingerprint=key_id_fingerprint(row['hash'],key) if 'hash' in row else None
            with stage('key_month_value'):
                usage_monthly=rub(row['usage_monthly']) if 'usage_monthly' in row else None
                require(usage_monthly is None or usage_monthly<=rub(row['usage']))
            evidence.append((fingerprint,usage_monthly))
        return row,sid
    with stage('meter_contract'):
        measured=collect(key,request=record)
    with stage('key_metadata_changed'):
        require(len(evidence)==2)
    (fingerprint,monthly),(other_id,other_month)=evidence
    # Same refusal for every differing pair. Only disclose which comparison failed,
    # never either field, fingerprint, presence, amount or direction of the change.
    if fingerprint!=other_id:
        raise StageFailure('key_identity_and_monthly_changed' if monthly!=other_month else 'key_identity_changed')
    if monthly!=other_month:
        raise StageFailure('key_monthly_changed')
    return {**measured,'keyFingerprint':fingerprint,
            'usageCurrentMonthRub':None if monthly is None else str(monthly)}


def anchored_observation(key, pin, *, request=wire):
    """Compare both service reads to a separately supplied admin fingerprint.

    Fail before any remote read if unconfigured. A mismatch stops immediately,
    including on the first GET. Never turn a different balance into evidence
    for the project. The original daily and mirror checks stay mandatory.
    """
    with stage("project_pin_missing"):
        require(type(pin) is str and re.fullmatch(r"[0-9a-f]{64}", pin))

    def pinned(*args):
        row, sid = request(*args)
        if args[1] == "key":
            with stage("project_key_mismatch"):
                observed = key_id_fingerprint(row["hash"], key)
                require(compare_digest(observed, pin))
        return row, sid

    result = collect_observation(key, request=pinned)
    with stage("project_key_mismatch"):
        require(compare_digest(result["keyFingerprint"], pin))
    return {**result, "independentProjectPinMatched": True}


def fresh_context(env):
    # No form inputs, filename, branch, tokens or monetary values supplied by the caller.
    base.authorized(env)
    require(env.get('GITHUB_ACTOR_ID')=='270664787'
            and env.get('GITHUB_WORKFLOW_REF')==base.REPOSITORY+'/'+WORKFLOW+'@refs/heads/main'
            and env.get('REVIEWED_WORKFLOW_SHA')==env['GITHUB_SHA']
            and not env.get('RUNNER_DEBUG') and env.get('ACTIONS_RUNNER_DEBUG','').lower()!='true')
    run=env.get('GITHUB_RUN_ID','')
    require(type(run) is str and re.fullmatch(r'[1-9][0-9]{0,19}',run))
    return run


def persist(store,digest,source,probe,*,now=time.time,run_id=None):
    require(re.fullmatch(r'[a-f0-9]{40}',source) and store.branch=='main')
    require(run_id is None or (type(run_id) is str and re.fullmatch(r'[1-9][0-9]{0,19}',run_id)))
    note=NOTE if run_id is None else FRESH_ROOT+'/'+run_id+'.json'
    def empty():return store.verified_path(note)==base.ROOT+'/'+note and store.read(note)==(None,None)
    with stage('private_destination'):
        require(empty())
    start=int(now()); data=probe(); end=int(now())
    with stage('observation_window'):
        require(0<=end-start<120)
        for tz in (timezone.utc,ZoneInfo('Europe/Moscow')):
            require(datetime.fromtimestamp(start,tz).date()==datetime.fromtimestamp(end,tz).date())
    with stage('private_destination'):
        require(empty())
    with stage('private_encode'):
        identity=({'schema':'rss-key-period-evidence-v1'} if run_id is None else
                  {'schema':'rss-key-period-evidence-v2','ownerWorkflowRunId':run_id})
        raw=json.dumps({**identity,'workflowRevision':source,'inference':False,
            'approval':False,'budgetChanged':False,'observedStart':start,'observedEnd':end,**data},sort_keys=True,allow_nan=False).encode()
        require(len(raw)<2400)
    with stage('private_write'):
        require(store.write(note,raw,None)==digest(raw))
    with stage('private_verify'):
        require(store.read(note)==(raw,digest(raw)))


def live(env):
    with stage('owner_context'):
        run=fresh_context(env)
    with stage('trusted_setup'):
        p=Path.cwd()/'baseline';require((p/'src/editorial_zen_cloud.py').is_file());sys.path.insert(0,str(p))
        from src.editorial_zen_cloud import GitHubStore,REPO,ROOT,blob_sha
        require(REPO==base.PRIVATE_REPO and ROOT==base.ROOT);store=GitHubStore(env['EDITORIAL_PRIVATE_TOKEN'])
        key=env['ROUTERAI_API_KEY']
    pin = env.get("ZEN_PROJECT_KEY_FINGERPRINT")
    persist(store,blob_sha,env['GITHUB_SHA'],lambda:anchored_observation(key,pin),run_id=run)


def cli():
    try:
        with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()),localcontext() as ctx:
            ctx.prec=96;live(os.environ)
    except StageFailure as exc:
        # Never serialize exception text, URLs, input values or untrusted / subclassed labels.
        code=exc.code if type(exc.code) is str and exc.code in STAGES else 'unknown'
        print('private_period_observation=not_confirmed stage='+code);return 1
    except Exception:
        print('private_period_observation=not_confirmed');return 1
    print('private_period_observation=recorded');return 0

if __name__=='__main__':raise SystemExit(cli())
