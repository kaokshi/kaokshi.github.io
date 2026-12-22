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
if __name__=='__main__':unittest.main()
