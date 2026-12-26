"""Synthetic, no network/credentials. The network path is exercised with a fake HTTPSConnection."""
import io,json,sys,unittest,copy
from contextlib import redirect_stdout,redirect_stderr
from datetime import datetime,timezone
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import period as p
HASH='1'*40
class Fake:
    def __init__(self):
        self.key=dict(disabled=False,limit_reset='daily',limit=550,limit_remaining=550,usage=1200,usage_daily=0)
        self.credit=805;self.meter=dict(balance_rub='805',key=dict(limit_rub='550',limit_remaining_rub='550',usage_rub='1200'))
        self.tool=dict(name='get_balance',inputSchema={},annotations={'readOnlyHint':True},outputSchema={'properties':{'key':{'properties':{'usage_rub':{'description':'Total usage, lifetime'}}}}})
        self.trace=[];self.detail=None;self.catalog=None;self.drift=False
    def __call__(self,k,op,version='2025-03-26',sid=None):
        assert k=='fixture-token';self.trace.append(op)
        if op=='key':return (dict(self.key,usage=1210) if self.drift and self.trace.count(op)>1 else self.key),None
        if op=='credits':return {'credits':self.credit},None
        if op=='start':return {'protocolVersion':version},'offline-session'
        assert sid=='offline-session'
        return {'ack':{},'list':{'tools':[self.tool]} if self.catalog is None else self.catalog,
                'balance':{'structuredContent':self.meter} if self.detail is None else self.detail}[op],sid
class Store:
    branch='main'
    def __init__(self):self.data={};self.writes=[]
    def verified_path(self,k):return p.base.ROOT+'/'+k
    def read(self,k):return self.data.get(k,(None,None))
    def write(self,k,b,prev):
        assert k==p.NOTE and prev is None and not self.writes;self.data[k]=b,HASH;self.writes.append(k);return HASH
class Methods(unittest.TestCase):
    def runfake(self,f):return p.collect('fixture-token',request=f)
    def test_agreement_yields_observation_only(self):
        f=Fake();r=self.runfake(f);self.assertEqual(r['verifiedPeriodRemainderRub'],'550');self.assertEqual(r['status'],'daily_readings_agree');self.assertEqual(f.trace,['key','credits','start','ack','list','balance','key','credits'])
    def test_lifetime_conflict_without_daily_is_not_550(self):
        f=Fake();del f.key['usage_daily'];r=self.runfake(f);self.assertIsNone(r['verifiedPeriodRemainderRub']);self.assertEqual(r['status'],'hold_daily_reading_missing')
    def test_older_usage_and_daily_conflict(self):
        f=Fake();f.key['usage_daily']=13;r=self.runfake(f);self.assertIsNone(r['verifiedPeriodRemainderRub']);self.assertEqual(r['status'],'hold_daily_reading_conflicts')
        f.key['usage']=0;f.meter['key']['usage_rub']='0';f.key['limit_remaining']=537;f.meter['key']['limit_remaining_rub']='537';self.assertIsNone(self.runfake(f)['verifiedPeriodRemainderRub'])
    def test_mirror_disagreement_blocks_even_if_daily_agrees(self):
        for field in ('limit_rub','limit_remaining_rub','usage_rub','balance_rub'):
            with self.subTest(field=field):
                f=Fake();(f.meter if field=='balance_rub' else f.meter['key'])[field]='42'
                r=self.runfake(f);self.assertEqual(r['status'],'hold_meter_disagrees');self.assertIsNone(r['verifiedPeriodRemainderRub'])
    def test_period_or_unspecified_schema_cannot_relax_existing_hold(self):
        for label in ('spent in current period','total per period','daily usage','usage','today','total usage за текущий период','not total usage'):
            with self.subTest(label=label):
                f=Fake();f.tool['outputSchema']['properties']['key']['properties']['usage_rub']['description']=label
                self.assertEqual(self.runfake(f)['status'],'hold_usage_scope_unknown')
    def test_matches_correct_nonzero_spend(self):
        f=Fake();f.key.update(usage_daily=D('0.875'),limit_remaining=D('549.125'));f.meter['key']['limit_remaining_rub']='549.125';r=self.runfake(f);self.assertEqual(r['verifiedPeriodRemainderRub'],'549.125')
    def test_key_and_wallet_context_must_stay_fresh(self):
        f=Fake();f.drift=True
        with self.assertRaises(ValueError):self.runfake(f)
    def test_both_mirror_serializations_must_match(self):
        f=Fake();f.detail={'structuredContent':f.meter,'content':[{'type':'text','text':json.dumps(dict(f.meter,balance_rub='800'))}]}
        with self.assertRaises(ValueError):self.runfake(f)
        f.detail['content'][0]['text']=json.dumps(f.meter);self.assertEqual(self.runfake(f)['status'],'daily_readings_agree')
    def test_mirror_boolean_is_not_a_decimal_zero(self):
        a={'balance_rub':805,'key':dict(limit_rub=550,limit_remaining_rub=550,usage_rub=0)}
        b=copy.deepcopy(a);b['key']['usage_rub']=False
        with self.assertRaises(ValueError):p.decode_meter({'structuredContent':a,'content':[{'type':'text','text':json.dumps(b)}]})
    def test_invalid_key_window_and_numbers(self):
        for k,v in [('disabled',True),('limit_reset','monthly'),('limit',None),('usage_daily',True),('usage_daily','0'),('usage_daily',D('Infinity')),('usage_daily',-1)]:
            with self.subTest(k=k):
                f=Fake();f.key[k]=v
                with self.assertRaises(ValueError):self.runfake(f)
    def test_tool_list_ambiguity_fails_before_invocation(self):
        f=Fake()
        for cat in ({'tools':[f.tool,f.tool]},{'tools':[]},{'tools':[f.tool],'nextCursor':'next'}, {'tools':[dict(f.tool,annotations={'readOnlyHint':False})]},{'tools':[dict(f.tool,inputSchema={'required':['key']})]}):
            with self.subTest():
                f.catalog=cat;f.trace=[]
                with self.assertRaises(ValueError):self.runfake(f)
                self.assertNotIn('balance',f.trace)
    def test_private_immutable_path_and_one_write(self):
        store=Store();p.persist(store,lambda _:HASH,HASH,lambda:self.runfake(Fake()),now=lambda:100);row=json.loads(store.read(p.NOTE)[0]);self.assertFalse(row['approval']);self.assertFalse(row['inference']);self.assertFalse(row['budgetChanged']);self.assertNotEqual(p.NOTE,p.base.PROOF)
        with self.assertRaises(ValueError):p.persist(store,lambda _:HASH,HASH,lambda:self.fail('called provider'),now=lambda:100)
        self.assertEqual(store.writes,[p.NOTE]);self.assertNotIn('fixture-token',json.dumps(row))
    def test_stale_midnight_and_wrong_private_prefix(self):
        for times in ([100,220],[86400-2,86400+1],[21*3600-2,21*3600+2]):
            with self.subTest(times=times):
                st=Store();ts=iter(times)
                with self.assertRaises(ValueError):p.persist(st,lambda _:HASH,HASH,lambda:self.runfake(Fake()),now=lambda:next(ts))
                self.assertFalse(st.writes)
        st=Store();st.verified_path=lambda k:'public/'+k
        with self.assertRaises(ValueError):p.persist(st,lambda _:HASH,HASH,lambda:self.fail('called provider'))
    def test_no_arbitrary_rpc_or_routes(self):
        for op in ('tools/call','get_statement','generate_image','send_message','/api/v1/chat/completions','https://invalid.local/','mcp'):
            with self.assertRaises(ValueError):p.wire('fixture-token',op,connection=lambda *a,**k:self.fail('unexpected network'))
    def test_exact_wire_shape(self):
        seen=[]
        class R(io.BytesIO):
            status=200
            def getheader(self,n):return 'application/json' if n=='Content-Type' else None
        class Conn:
            def __init__(sel,host,timeout):self.assertEqual(host,'routerai.ru')
            def request(sel,method,path,body,headers):seen.append((method,path,json.loads(body) if body else None))
            def getresponse(sel):
                obj=seen[-1][2];return R(json.dumps({'data':{}} if not obj else {'jsonrpc':'2.0','id':obj.get('id',0),'result':{}}).encode())
            def close(sel):pass
        for op in ('key','credits','start','ack','list','balance'):p.wire('fixture-token',op,connection=Conn)
        self.assertEqual([(m,path) for m,path,_ in seen],[('GET','/api/v1/key'),('GET','/api/v1/credits')]+[('POST','/api/v1/mcp')]*4)
        self.assertEqual([o['method'] for _,_,o in seen[2:]],['initialize','notifications/initialized','tools/list','tools/call']);self.assertEqual(seen[-1][2]['params'],{'name':'get_balance','arguments':{}})
    def test_ambiguous_mcp_no_privacy_leak(self):
        for raw in ('{"a":1,"a":2}','{"a":NaN}'):
            with self.assertRaises(Exception):p.parse(raw)
        def fail(_):print('private number secret');raise RuntimeError('private_url')
        buf=io.StringIO()
        with patch.object(p,'live',fail),redirect_stdout(buf),redirect_stderr(buf):self.assertEqual(p.cli(),1)
        self.assertEqual(buf.getvalue(),'private_period_observation=not_confirmed\n')

class FreshObservations(unittest.TestCase):
    def env(self):
        return dict(GITHUB_REPOSITORY=p.base.REPOSITORY, GITHUB_REF='refs/heads/main',
                    GITHUB_EVENT_NAME='workflow_dispatch',GITHUB_RUN_ATTEMPT='1',
                    GITHUB_ACTOR='kaokshi',GITHUB_TRIGGERING_ACTOR='kaokshi',
                    GITHUB_ACTOR_ID='270664787',GITHUB_RUN_ID='12345',
                    GITHUB_SHA=HASH,REVIEWED_WORKFLOW_SHA=HASH,
                    GITHUB_WORKFLOW_REF=p.base.REPOSITORY+'/'+p.WORKFLOW+'@refs/heads/main')
    def store(self):
        import hashlib
        class Memory:
            branch='main'
            def __init__(self):self.files={p.NOTE:(b'previous observation','historical')}; self.writes=[]
            def verified_path(self,k):return p.base.ROOT+'/'+k
            def read(self,k):return self.files.get(k,(None,None))
            def write(self,k,b,prev):
                assert k not in self.files and prev is None
                self.writes.append(k);self.files[k]=(b,hashlib.sha256(b).hexdigest())
                return self.files[k][1]
        return Memory(),lambda b:hashlib.sha256(b).hexdigest()
    def test_monthly_is_not_daily_private_key_id_not_exposed_and_reads_not_added(self):
        f=Fake();h='provider-only-private-test-id';f.key.update(hash=h,usage_monthly=D('0.875'));del f.key['usage_daily']
        result=p.collect_observation('fixture-token',request=f)
        self.assertRegex(result['keyFingerprint'],'^[0-9a-f]{64}$');self.assertNotIn(h,json.dumps(result))
        self.assertEqual(result['usageCurrentMonthRub'],'0.875');self.assertEqual(result['status'],'hold_daily_reading_missing')
        self.assertIsNone(result['verifiedPeriodRemainderRub']);self.assertEqual(len(f.trace),8)
        f.key['hash']='different-private-test-id';self.assertNotEqual(p.collect_observation('fixture-token',request=f)['keyFingerprint'],result['keyFingerprint'])
        # Payer continues to call collect(), which returns the same contract and cannot use new fields.
        fresh=p.collect('fixture-token',request=f);self.assertNotIn('usageCurrentMonthRub',fresh);self.assertNotIn('keyFingerprint',fresh)
    def test_ancillary_fields_optional_but_not_ambiguous(self):
        f=Fake();v=p.collect_observation('fixture-token',request=f);self.assertIsNone(v['keyFingerprint']);self.assertIsNone(v['usageCurrentMonthRub'])
        for k,bad in [('usage_monthly',True),('usage_monthly','0'),('usage_monthly',-1),('usage_monthly',1201),
                      ('hash',True),('hash','bad identifier'),('hash','a'*257)]:
            f=Fake();f.key[k]=bad
            with self.subTest(k=k,bad=bad),self.assertRaises(ValueError):p.collect_observation('fixture-token',request=f)
        for k,bad in [('usage_monthly',72),('hash','changed')]:
            f=Fake();f.key.update(usage_monthly=70,hash='stable-test-id')
            def drift(*a):
                value,sid=f(*a)
                return (dict(value,**{k:bad}),sid) if a[1]=='key' and f.trace.count('key')==2 else (value,sid)
            with self.subTest(k=k),self.assertRaises(ValueError):p.collect_observation('fixture-token',request=drift)
    def test_opaque_identity_preserves_exact_bytes_and_previous_receipt_domain(self):
        values=['old-id.1:example','id+/=:$%a','id%2Fpart','id/part','\u00e9','e\u0301','a'*256,'\u00e9'*128]
        seen=set()
        for value in values:
            f=Fake();f.key['hash']=value;del f.key['usage_daily']
            row=p.collect_observation('fixture-token',request=f)
            expected=p.hashlib.sha256(b'private-routerai-stable-key-id-v1\0'+value.encode('utf-8')).hexdigest()
            self.assertEqual(row['keyFingerprint'],expected)
            self.assertNotIn(expected,seen);seen.add(expected)
            self.assertNotIn('hash',row);self.assertFalse(any(raw==value for raw in row.values()))
            self.assertEqual((row['status'],row['verifiedPeriodRemainderRub']),('hold_daily_reading_missing',None))
            self.assertEqual(f.trace,['key','credits','start','ack','list','balance','key','credits'])
    def test_present_invalid_identity_fails_closed_without_secret_egress_or_next_read(self):
        for value in [None,17,True,[],{},'', 'a'*257,'\u00e9'*129,
                      'x\0x','x\ny','x\x7fy','a\u200bb','\ud800','id with space',
                      'fixture-token','x/fixture-token','sk-example-only','RMCP_EXAMPLE_ONLY']:
            f=Fake();f.key['hash']=value
            with self.assertRaises(p.StageFailure) as err:p.collect_observation('fixture-token',request=f)
            self.assertEqual(err.exception.code,'key_identity_format');self.assertEqual(f.trace,['key'])
    def test_opaque_identity_changed_between_direct_reads_still_blocks_observation(self):
        f=Fake();f.key['hash']='id%2Fpart'
        def request(*args):
            row,sid=f(*args)
            if args[1]=='key' and f.trace.count('key')==2:row=dict(row,hash='id/part')
            return row,sid
        with self.assertRaises(p.StageFailure) as err:p.collect_observation('fixture-token',request=request)
        self.assertEqual(err.exception.code,'key_identity_changed')

    def test_authenticated_workflow_and_run_required(self):
        e=self.env();self.assertEqual(p.fresh_context(e),'12345')
        for k,bad in {'GITHUB_ACTOR':'other','GITHUB_TRIGGERING_ACTOR':'other',
            'GITHUB_ACTOR_ID':'123','GITHUB_SHA':'future','REVIEWED_WORKFLOW_SHA':'0'*40,
            'GITHUB_REF':'refs/heads/test','GITHUB_RUN_ATTEMPT':'2',
            'GITHUB_EVENT_NAME':'push','GITHUB_RUN_ID':'../old','GITHUB_WORKFLOW_REF':'other',
            'ACTIONS_STEP_DEBUG':'true','RUNNER_DEBUG':'1','ACTIONS_RUNNER_DEBUG':'true'}.items():
            with self.subTest(k=k),self.assertRaises((ValueError,p.base.Blocked)):p.fresh_context(dict(e,**{k:bad}))
    def test_fresh_no_duplicate_no_old_write_and_missing_daily_stays_unknown(self):
        mem,digest=self.store();f=Fake();del f.key['usage_daily'];f.key['usage_monthly']=200
        for seq in ('123','124'):
            p.persist(mem,digest,HASH,lambda:p.collect('fixture-token',request=f),run_id=seq,now=lambda:100)
            k=p.FRESH_ROOT+'/'+seq+'.json';rr=json.loads(mem.read(k)[0])
            self.assertEqual((rr['ownerWorkflowRunId'],rr['workflowRevision'],rr['schema']),(seq,HASH,'rss-key-period-evidence-v2'))
            self.assertEqual(rr['status'],'hold_daily_reading_missing');self.assertIsNone(rr['verifiedPeriodRemainderRub'])
            self.assertFalse(any(rr[x] for x in ('inference','approval','budgetChanged')))
            with self.assertRaises(ValueError):p.persist(mem,digest,HASH,lambda:self.fail('duplicate queried live meter'),run_id=seq,now=lambda:100)
        self.assertEqual(mem.writes,[p.FRESH_ROOT+'/123.json',p.FRESH_ROOT+'/124.json']);self.assertEqual(mem.read(p.NOTE),(b'previous observation','historical'))
        self.assertEqual(f.trace,['key','credits','start','ack','list','balance','key','credits']*2)
    def test_untrusted_or_noncanonical_copy_cannot_select_private_path(self):
        for run in ['0','00','01','-1','1/../123',True,123,'١٢٣','a'*21,'1.2','1?','9'*21]:
            mem,digest=self.store()
            with self.subTest(run=run),self.assertRaises(ValueError):
                p.persist(mem,digest,HASH,lambda:self.fail('unexpected probe'),run_id=run,now=lambda:100)
            self.assertEqual(mem.writes,[])
    def test_race_preserves_first_receipt(self):
        mem,digest=self.store();path=p.FRESH_ROOT+'/123.json'
        def intervene():
            mem.files[path]=(b'other observation','other')
            return p.collect('fixture-token',request=Fake())
        with self.assertRaises(ValueError):p.persist(mem,digest,HASH,intervene,run_id='123',now=lambda:100)
        self.assertEqual(mem.read(path),(b'other observation','other'));self.assertFalse(mem.writes)
    def test_new_storage_never_treats_divergent_values_as_daily_proof(self):
        mem,digest=self.store();f=Fake();f.meter['key']['limit_remaining_rub']='127'
        p.persist(mem,digest,HASH,lambda:p.collect('fixture-token',request=f),run_id='11',now=lambda:100)
        rr=json.loads(mem.read(p.FRESH_ROOT+'/11.json')[0])
        self.assertEqual(rr['status'],'hold_meter_disagrees');self.assertIsNone(rr['verifiedPeriodRemainderRub'])


class SafeFailureStages(unittest.TestCase):
    def assertStage(self,code,fn):
        with self.assertRaises(p.StageFailure) as problem:fn()
        self.assertEqual(problem.exception.code,code)
    def test_incomplete_credentials_or_owner_denial_stops_before_transport(self):
        with patch.object(p,'collect_observation',side_effect=AssertionError('unexpected network')):
            self.assertStage('owner_context',lambda:p.live({}))
            synthetic=FreshObservations().env()
            with patch.object(p.Path,'cwd',return_value=Path('absent-offline-fixture')):
                self.assertStage('trusted_setup',lambda:p.live(synthetic))
    def test_metadata_drift_refuses_write_and_reveals_only_fixed_category(self):
        # Values exist only in this offline fixture. Absence is not zero or an identity.
        cases=[
            ({'hash':'old/private'},{'hash':'new/private'},'key_identity_changed'),
            ({},{'hash':'new/private'},'key_identity_changed'),
            ({'hash':'old/private'},{},'key_identity_changed'),
            ({'usage_monthly':7},{'usage_monthly':8},'key_monthly_changed'),
            ({},{'usage_monthly':0},'key_monthly_changed'),
            ({'usage_monthly':0},{},'key_monthly_changed'),
            ({'hash':'old/private','usage_monthly':8},{'hash':'new/private','usage_monthly':7},'key_identity_and_monthly_changed'),
            ({'hash':'old/private'},{'usage_monthly':0},'key_identity_and_monthly_changed')]
        for first,second,code in cases:
            f=Fake();mem,h=FreshObservations().store()
            def request(*args):
                row,sid=f(*args)
                if args[1]=='key':row={**row,**(first if f.trace.count('key')==1 else second)}
                return row,sid
            def live(_):
                p.persist(mem,h,HASH,lambda:p.collect_observation('fixture-token',request=request),run_id='123',now=lambda:100)
            out=io.StringIO()
            with self.subTest(code=code),patch.object(p,'live',live),redirect_stdout(out),redirect_stderr(out):
                self.assertEqual(p.cli(),1)
                self.assertEqual(out.getvalue(),'private_period_observation=not_confirmed stage='+code+'\n')
                self.assertEqual(f.trace,['key','credits','start','ack','list','balance','key','credits'])
                self.assertFalse(mem.writes)
    def test_different_decimal_scale_is_not_drift_nor_a_daily_reading(self):
        f=Fake();del f.key['usage_daily']
        def request(*args):
            row,sid=f(*args)
            if args[1]=='key':row={**row,'hash':'id%2Fpart','usage_monthly':7 if f.trace.count('key')==1 else D('7.00')}
            return row,sid
        out=p.collect_observation('fixture-token',request=request)
        self.assertEqual(out['status'],'hold_daily_reading_missing')
        self.assertIsNone(out['verifiedPeriodRemainderRub'])
        self.assertEqual(out['usageCurrentMonthRub'],'7')
    def test_transport_stages_never_resend(self):
        for op,code in {'key':'rest_key','credits':'rest_credits','start':'mcp_handshake','ack':'mcp_handshake','list':'mcp_catalog','balance':'mcp_balance'}.items():
            f=Fake();ops=[]
            def request(*args):
                ops.append(args[1])
                if args[1]==op:raise RuntimeError('private body, private credentials, balance')
                return f(*args)
            with self.subTest(op=op):
                self.assertStage(code,lambda:p.collect_observation('fixture-token',request=request))
                self.assertEqual(ops.count(op),1)
    def test_independent_shapes_and_concurrent_changes(self):
        for k,bad,code in [('hash','value with space','key_identity_format'),('usage_monthly',None,'key_month_value'),
                           ('usage_monthly',1201,'key_month_value'),('disabled',True,'meter_contract')]:
            f=Fake();f.key[k]=bad
            with self.subTest(k=k):self.assertStage(code,lambda:p.collect_observation('fixture-token',request=f))
        f=Fake();f.drift=True
        self.assertStage('meter_contract',lambda:p.collect_observation('fixture-token',request=f))
        f=Fake();f.key['hash']='alpha'
        def changed(*args):
            row,sid=f(*args)
            return (dict(row,hash='beta'),sid) if args[1]=='key' and f.trace.count('key')==2 else (row,sid)
        self.assertStage('key_identity_changed',lambda:p.collect_observation('fixture-token',request=changed))
    def test_private_destination_write_verify_are_distinct(self):
        def probe():return p.collect_observation('fixture-token',request=Fake())
        path=p.FRESH_ROOT+'/123.json'
        for stage in ['private_destination','private_write','private_verify']:
            st,h=FreshObservations().store()
            if stage=='private_destination':st.read=lambda k:(_ for _ in ()).throw(RuntimeError('private storage'))
            if stage=='private_write':st.write=lambda *a:(_ for _ in ()).throw(RuntimeError('private storage'))
            if stage=='private_verify':
                oldread=st.read
                def rd(k):return (b'changed','wrong') if k==path and k in st.files else oldread(k)
                st.read=rd
            with self.subTest(stage=stage):
                self.assertStage(stage,lambda:p.persist(st,h,HASH,probe,run_id='123',now=lambda:100))
        st,h=FreshObservations().store();tt=iter((100,220))
        self.assertStage('observation_window',lambda:p.persist(st,h,HASH,probe,run_id='123',now=lambda:next(tt)))
    def test_public_log_is_allowlist_only(self):
        for secretish,expected in [('rest_key','rest_key'),('secret-or-provider-response','unknown'),('123456','unknown'),(True,'unknown')]:
            def bad(_):
                print('private value 765.435 and credential')
                raise p.StageFailure(secretish)
            out=io.StringIO()
            with patch.object(p,'live',bad),redirect_stdout(out),redirect_stderr(out):self.assertEqual(p.cli(),1)
            self.assertEqual(out.getvalue(),'private_period_observation=not_confirmed stage='+expected+'\n')

if __name__=='__main__':unittest.main()
