"""Fixed synthetic inputs: no account, network, queue, model or external file reads."""
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
import os, json, sqlite3, unittest
from unittest.mock import patch
from src import editorial_science_one_shot as s
from src.editorial_zen_core import Core, CoreBlocked
from src.editorial_zen_cloud import CloudCore, Conflict

JOB='agent:00000000-0000-0000-0000-000000000001'; ART=JOB+'/science/1'; OP=ART+'/'+s.STEP
REF='a'*40; SHA='e'*40
ENV=dict(GITHUB_ACTOR='kaokshi',GITHUB_TRIGGERING_ACTOR='kaokshi',GITHUB_REPOSITORY=s.REPO,
         GITHUB_ACTOR_ID='270664787',GITHUB_EVENT_NAME='workflow_dispatch',GITHUB_RUN_ATTEMPT='1',
         GITHUB_REF='refs/heads/main',GITHUB_WORKFLOW_REF=s.REPO+'/'+s.WF+'@refs/heads/main',
         GITHUB_SHA=SHA,TRUSTED_WORKFLOW_SHA=SHA,GITHUB_RUN_ID='200',CONFIRM_SCIENCE_ONE='true',SCIENCE_MAX_RUB='6.50',SCIENCE_EXPIRES_UTC='2030-01-01T00:10:00Z')

# FIXTURES ONLY: independent binding, verified dispatch creation time and provider window.
NOW=s.datetime.now(s.guard.MSK).replace(hour=12,minute=0,second=0,microsecond=0).astimezone(s.timezone.utc)
def stamp(t):return t.strftime('%Y-%m-%dT%H:%M:%SZ')
ENV['SCIENCE_EXPIRES_UTC']=stamp(NOW+s.guard.timedelta(minutes=10))
def binding():
    return dict(kind='trusted_owner_zen_key_binding_v1',project='Zen Project',revoked=False,
        validFromUtc=stamp(NOW-s.guard.timedelta(days=2)),validUntilUtc=stamp(NOW+s.guard.timedelta(days=2)),
        providerKeyFingerprint='8'*64)
def event(_):
    return dict(id=int(ENV['GITHUB_RUN_ID']),run_attempt=1,event='workflow_dispatch',status='in_progress',
        repository={'full_name':s.REPO},head_branch='main',head_sha=SHA,path=s.WF,actor={'id':270664787,'login':'kaokshi'},
        triggering_actor={'id':270664787,'login':'kaokshi'},created_at=stamp(NOW-s.guard.timedelta(seconds=15)),
        verifiedOwnerDispatch=dict(source='private_owner_dispatch_authority',scope='science_source_one_shot',confirmed=True,
            runId=ENV['GITHUB_RUN_ID'],repo=s.REPO,actorId='270664787',sha=SHA,maxRub=ENV['SCIENCE_MAX_RUB'],
            expiresUtc=ENV['SCIENCE_EXPIRES_UTC'],acceptedUtc=stamp(NOW-s.guard.timedelta(seconds=20))))
def tagged(m,t=NOW):
    return dict(m, directKeyFingerprint='8'*64,independentKeyFingerprint='8'*64,observedUtc=stamp(t),
        providerPeriodStart=stamp(NOW-s.guard.timedelta(hours=12)),providerPeriodEnd=stamp(NOW+s.guard.timedelta(hours=12)))

class Store:
    branch='main'
    def __init__(self):self.data={};self.fail=''
    def api(self,r):assert r=='/git/ref/heads/main';return {'ref':'refs/heads/main','object':{'type':'commit','sha':REF}}
    def read(self,n):
        a=self.data.get(n);return a,s.blob_sha(a) if a is not None else None
    def write(self,n,data,prior):
        if self.read(n)[1]!=prior:raise Conflict('synthetic CAS conflict')
        self.data[n]=data
        if self.fail=='after_claim' and n.endswith('-claim.json'):raise OSError('synthetic ambiguous create')
        return s.blob_sha(data)
    def immutable(self,n,data):
        if self.read(n)[0] is None:self.write(n,data,None)
        elif self.read(n)[0]!=data:raise Conflict('immutable conflict')

class Dispatch(unittest.TestCase):
    def setUp(self):
        self.store=Store();self.cloud=CloudCore(self.store)
        self.cloud.access(lambda c:c.submit({'id':JOB,'mode':'autonomous','plan':{'items':[{'channel':'science','count':1}],'day':None,'instructions':''}}),change=True)
        self.cloud.access(lambda c:c.apply_mode(JOB,'autonomous',1),change=True)
        def stage(c):
            c.stage_result(ART,'plan',{'status':'passed'});c.stage_result(ART,'draft',{'status':'passed'});
            c.stage_result(ART,'edit',{'status':'passed'});c.stage_result(ART,'visual_plan',{'status':'blocked','reason':'qwen_text_or_source_qa_failed'})
        self.cloud.access(stage,change=True)
        self.snapshot=Store();self.snapshot.branch=REF;self.snapshot.data=deepcopy(self.store.data)
        self.prefix='articles/'+s.digest(ART)+'/'
        self.snapshot.data[self.prefix+'science/deepseek-edited.md']=b'old synthetic text'
        self.b=SimpleNamespace(article=ART,operation=OP,variant='science-source-facts',mode_revision=1,
                original_author_model='oldwriter',original_editor_model='oldeditor',evidence_sha256='d'*64,
                parent_text_sha256=s.digest(b'old synthetic text'))
        self.clock=lambda:NOW;self.auth_event=event;self.anchor=binding
        self.meter=dict(status='daily_readings_agree',dailyFieldPresent=True,mirrorMatches=True,schemaDeclaresTotal=True,
                        usageDailyRub='5',verifiedPeriodRemainderRub='40',creditsRub='50',reportedRemainingRub='40',declaredDayLimitRub='45')
        self.meter=tagged(self.meter);self.body={'model':s.MODEL,'reasoning':{'enabled':False},'max_tokens':4096,
            'messages':[{'role':'system','content':'fixture'},{'role':'user','content':'sample'}]}
        self.rates={k:D(v) for k,v in [('prompt','.001'),('completion','.0002')]}
        self.sends=[];self.events=[];self.failure='';self.nr=0
        for obj,k,v in ((s,'TARGET',s.digest(ART)),(s,'prepare_basis',lambda *a,**kw:self.b),
              (s.science,'preview',lambda *a:(SimpleNamespace(fingerprint='f'*64,data=b'fixture-packet'),self.body)),
              (s.science,'candidate',lambda read,b,p,body,reply,generation,charge,max_rub:self.verify(read,b,s.MODEL,reply=reply,generation=generation,charge=charge,max_rub=max_rub))):
            h=patch.object(obj,k,v);h.start();self.addCleanup(h.stop)
    def verify(self,read,b,model,*,reply,generation,charge,max_rub):
        self.assertEqual(charge['actual'],'0.12');self.assertEqual(charge['id'],OP)
        self.assertEqual(json.loads(generation)['model'],model);self.assertEqual(json.loads(reply)['answer']['model'],model)
        if self.failure=='bad_intro':raise CoreBlocked('not an intro')
        return SimpleNamespace(source=b'new intro + original',output_sha256=s.digest(b'new intro + original'))
    def budget(self):return dict(source='private_ledger_and_live_owner_policy',ledgerRevision=self.store.read(s.STATE)[1],
                           budget=self.cloud.access(lambda c:c.budget(c.day())))
    def account(self,*args):
        self.events.append(args)
        if self.failure=='claim_error' and args[0]=='claim':raise CoreBlocked('account_gate_unavailable')
        if self.failure=='change_tariff' and args[0]=='claim':self.rates['prompt']*=2
        if self.failure=='change_room' and args[0]=='claim':self.meter['reportedRemainingRub']='0.01'
        if self.failure=='unstable_identity' and args[0]=='claim':self.meter['directKeyFingerprint']='7'*64
        if self.failure=='uncertain_close' and args[0]=='claim':self.rates['prompt']*=2
        if self.failure=='uncertain_close' and args[0]=='close':raise CoreBlocked('account_close_unknown')
        return {'claimed':True,'closed':True}
    def route(self,path,key,body=None,**options):
        if body is None:
            self.assertEqual(path,'/models');return {'data':[{'id':s.MODEL,'pricing':dict(self.rates),'pricing_units':dict.fromkeys(self.rates,'token')}]}
        self.assertEqual((path,body['model']),('/chat/completions',s.MODEL));self.sends.append(body)
        if self.failure=='ambiguous_provider':raise OSError('POST uncertainty')
        if self.failure!='no_generation_header':options['on_generation_id']('rai-fixture-002')
        return {'model':s.MODEL,'usage':{'cost':'0.12'},'choices':[]}
    def invoke(self,env=ENV):
        return s.run(env,live=self.store,frozen=lambda r:self.snapshot,meter=lambda _:self.meter,
            now=self.clock,anchor=self.anchor,dispatch=self.auth_event,report_selector=lambda a,k:"d"*64,capture=lambda u:self.fail('no network'),control=lambda j,m:1,account=self.account,budget=self.budget,token='synthetic-key',router=self.route)
    def test_owner_only_no_http_admission(self):
        for k in ENV:
            if k not in ('GITHUB_RUN_ID','GITHUB_SHA','TRUSTED_WORKFLOW_SHA'):v='other'
            else:v=''
            with self.subTest(k=k),self.assertRaises(CoreBlocked):self.invoke({**ENV,k:v})
        for k,v in [('RUNNER_DEBUG','1'),('ACTIONS_STEP_DEBUG','true')]:
            with self.assertRaises(CoreBlocked):self.invoke({**ENV,k:v})
        self.assertFalse(self.events or self.sends)
    def test_one_call_settled_never_resets_or_publishes(self):
        self.invoke();self.assertEqual(len(self.sends),1);self.assertEqual([x[0] for x in self.events],['claim','close'])
        rec=json.loads(self.store.read(self.prefix+'revisions/'+s.STEP+'/review.json')[0]);self.assertEqual(rec['fullEditorialQA'],'pending');self.assertFalse(rec['publicationAuthorized'] or rec['rssEnabled']);self.assertTrue(rec['freshStructuralQA']);self.assertEqual(rec['fullFactQA'],'pending')
        for n in ('stages','images','prose','approvals'):
            old=CloudCore(self.snapshot).access(lambda c:list(map(tuple,c.db.execute('SELECT * FROM '+n))))
            self.assertEqual(old,self.cloud.access(lambda c:list(map(tuple,c.db.execute('SELECT * FROM '+n)))))
        with self.assertRaises(CoreBlocked):self.invoke()
        self.assertEqual(len(self.sends),1)
    def test_ambiguous_marker_blocks_even_if_old_ledger_restored(self):
        self.store.fail='after_claim'
        with self.assertRaises(OSError):self.invoke()
        self.store.fail=''
        with self.assertRaises(CoreBlocked):self.invoke()
        self.assertEqual(self.sends,[])
    def test_ambiguous_inference_no_retry_no_fresh_qa(self):
        self.failure='ambiguous_provider'
        with self.assertRaises(OSError):self.invoke()
        self.store.data[s.STATE]=self.snapshot.data[s.STATE]
        with self.assertRaises(CoreBlocked):self.invoke()
        self.assertEqual(len(self.sends),1);self.assertEqual(len(self.events),1)
    def test_no_attested_generation_keeps_reservation_open_and_cannot_retry(self):
        self.failure='no_generation_header'
        with self.assertRaisesRegex(CoreBlocked,'revision_receipt_unverified'):self.invoke()
        self.assertIsNone(self.cloud.access(lambda c:c.checked_spend(OP)['actual']))
        with self.assertRaises(CoreBlocked):self.invoke()
        self.assertEqual(len(self.sends),1);self.assertEqual([x[0] for x in self.events],['claim'])
        self.assertFalse(any('/revisions/' in f for f in self.store.data))
    def test_bad_reply_does_not_create_candidate_or_repeat(self):
        self.failure='bad_intro'
        with self.assertRaises(CoreBlocked):self.invoke()
        with self.assertRaises(CoreBlocked):self.invoke()
        self.assertFalse(any('/revisions/' in f for f in self.store.data));self.assertEqual(len(self.sends),1)
    def test_lost_control_after_reservation_and_changed_quote_no_paid_request(self):
        for state in ('claim_error','change_tariff','change_room'):
            with self.subTest(state=state):
                self.failure=state
                with self.assertRaises(CoreBlocked):self.invoke()
                self.assertEqual(self.sends,[])
                self.doCleanups();self.setUp()
    def test_wrong_meter_and_too_expensive_never_claim(self):
        for k,v in [('mirrorMatches',False),('schemaDeclaresTotal',False),('status','hold_daily_reading_conflicts'),('reportedRemainingRub','0.001')]:
            with self.subTest(k=k),patch.dict(self.meter,{k:v}),self.assertRaises(CoreBlocked):self.invoke()
        with patch.dict(self.rates,prompt=D('1')),self.assertRaises(CoreBlocked):self.invoke()
        self.assertFalse(self.sends or self.events)
    def test_known_provider_shape_without_daily_is_a_free_stop(self):
        self.meter.update(status='hold_daily_reading_missing',dailyFieldPresent=False,usageDailyRub=None,
                creditsRub='900',reportedRemainingRub='550',declaredDayLimitRub='550',verifiedPeriodRemainderRub=None)
        with self.assertRaisesRegex(CoreBlocked,'provider_period_unconfirmed'):self.invoke()
        self.assertFalse(self.events or self.sends);self.assertEqual(self.store.data.keys(),{s.STATE})
    def test_old_bounded_claim_is_withheld_at_its_full_reservation(self):
        def old(c):
            with c.db:
                c.db.execute('INSERT INTO spend VALUES(?,?,?,?,?,?,?,?,?)',('other/legends/1/plan','2025-01-01','other/legends/1','plan','new_article',None,'8','1',None))
        self.cloud.access(old,change=True)
        with self.assertRaises(CoreBlocked):self.cloud.access(lambda c:s.other_risk(c,OP))
        def bound(c):
            with c.db:c.db.execute('INSERT INTO bounded_uncertain_charges(request,maximum,evidence_sha) VALUES(?,?,?)',('other/legends/1/plan','4','b'*64))
        self.cloud.access(bound,change=True)
        self.assertEqual(self.cloud.access(lambda c:s.other_risk(c,OP)),D('9'))
        self.snapshot.data[s.STATE]=self.store.data[s.STATE];self.meter.update(reportedRemainingRub='9.90',verifiedPeriodRemainderRub='9.90',usageDailyRub='35.10')
        with self.assertRaisesRegex(CoreBlocked,'insufficient_provider_room'):self.invoke()
        self.assertFalse(self.sends or self.events)
    def test_changed_ledger_before_claim_does_not_spend(self):
        def bump(c):
            with c.db:c.db.execute("UPDATE job_modes SET revision=2")
        self.cloud.access(bump,change=True)
        with self.assertRaisesRegex(CoreBlocked,'resume_ledger_changed'):self.invoke()
        self.assertFalse(self.events or self.sends)
    def test_true_bounded_second_generation_is_never_attempted(self):
        self.store.data[self.prefix+'requests/'+s.STEP+'.generation.json']=b'prior marker'
        with self.assertRaisesRegex(CoreBlocked,'revision_already_claimed'):self.invoke()
        self.assertFalse(self.sends or self.events)
    def test_workflow_no_untrusted_or_schedule_trigger(self):
        root=Path(__file__).resolve().parents[1]
        self.assertFalse((root/s.WF).exists())
        t=(root/'docs/examples/zen-private-science-facts.yml.example').read_text()
        self.assertNotIn('secrets.',t)
        self.assertNotIn('src.editorial_science_one_shot',t)
        for x in ('schedule:', 'push:', 'pull_request','actions: write','TELEGRAM_BOT_TOKEN','ZEN_CORE_PRODUCTION_ENABLED','inputs.pilot_job'):
            self.assertNotIn(x,t)
        self.assertIn('default: false',t);self.assertIn('github.event_name == \'workflow_dispatch\'',t)



    def test_specific_cap_and_expiry_dont_reuse_cinema_approval(self):
        for k,val in [('SCIENCE_MAX_RUB','0'),('SCIENCE_MAX_RUB','10.01'),('SCIENCE_MAX_RUB','1e2'),
                      ('SCIENCE_MAX_RUB','0.01'),('SCIENCE_EXPIRES_UTC',stamp(NOW+s.guard.timedelta(minutes=31))),
                      ('SCIENCE_EXPIRES_UTC',stamp(NOW-s.guard.timedelta(seconds=1))),('CONFIRM_SCIENCE_ONE','false')]:
            with self.subTest(k=k,val=val),self.assertRaises((CoreBlocked,ValueError)):self.invoke({**ENV,k:val})
        self.assertFalse(self.sends or self.events)


    def test_key_changed_otherwise_equal_marks_not_sent_and_closes_both(self):
        self.failure='unstable_identity'
        with self.assertRaisesRegex(CoreBlocked,'identity_changed'):self.invoke()
        self.assertFalse(self.sends);self.assertEqual(self.events[-1],('close',JOB,OP,'not_sent'))
        row=self.cloud.access(lambda c:dict(c.checked_spend(OP)));self.assertEqual(row['actual'],'0')
        t=self.prefix+'inputs/'+s.STEP+'-not-sent.json'
        self.assertEqual(json.loads(self.store.data[t+'.account.json'])['ledger'],'zero_reconciled')
        s.reconcile_not_sent(self.store,self.cloud,self.prefix,OP,row['day'],D(json.loads(self.store.data[self.prefix+'inputs/'+s.STEP+'-claim.json'])['boundRub']))
        with self.assertRaises(CoreBlocked):self.invoke()
        self.assertFalse(self.sends)
    def test_equal_amounts_wrong_anchor_or_missing_identity_stop_before_claim(self):
        for field in ('directKeyFingerprint','independentKeyFingerprint'):
            keep=self.meter.pop(field)
            with self.assertRaises(CoreBlocked):self.invoke()
            self.meter[field]=keep
        self.anchor=lambda:dict(binding(),providerKeyFingerprint='c'*64)
        with self.assertRaises(CoreBlocked):self.invoke()
        self.assertFalse(self.events or self.sends)
    def test_queue_delay_never_refreshes_owner_ttl(self):
        self.auth_event=lambda rid:dict(event(rid),verifiedOwnerDispatch={**event(rid)['verifiedOwnerDispatch'],'acceptedUtc':stamp(NOW-s.guard.timedelta(minutes=45))})
        with self.assertRaisesRegex(CoreBlocked,'window_required'):self.invoke()
        self.assertEqual(set(self.store.data),{s.STATE});self.assertFalse(self.sends or self.events)
    def test_moscow_midnight_after_reserve_never_calls_model(self):
        before=NOW.astimezone(s.guard.MSK).replace(hour=23,minute=59,second=50).astimezone(s.timezone.utc)
        after=before+s.guard.timedelta(seconds=15); clock=[before]; self.clock=lambda:clock[0]
        self.auth_event=lambda rid:dict(event(rid),created_at=stamp(before-s.guard.timedelta(seconds=5)),verifiedOwnerDispatch={**event(rid)['verifiedOwnerDispatch'],'acceptedUtc':stamp(before-s.guard.timedelta(seconds=10)),'expiresUtc':stamp(before+s.guard.timedelta(minutes=10))})
        self.meter=tagged(self.meter,before);self.meter['providerPeriodStart']=stamp(before-s.guard.timedelta(hours=4));self.meter['providerPeriodEnd']=stamp(before+s.guard.timedelta(hours=20))
        old=self.account
        def cross(*args):
            ack=old(*args)
            if args[0]=='claim':clock[0]=after
            return ack
        self.account=cross
        with patch.object(Core,'day',lambda _c:clock[0].astimezone(s.guard.MSK).date().isoformat()):
            with self.assertRaises(CoreBlocked):self.invoke({**ENV,'SCIENCE_EXPIRES_UTC':stamp(before+s.guard.timedelta(minutes=10))})
        self.assertFalse(self.sends);self.assertEqual(self.events[-1],('close',JOB,OP,'not_sent'))
    def test_uncertain_account_close_holds_despite_pretransport_witness(self):
        self.failure='uncertain_close'
        with self.assertRaises(CoreBlocked):self.invoke()
        terminal=self.prefix+'inputs/'+s.STEP+'-not-sent.json'
        self.assertIn(terminal,self.store.data);self.assertNotIn(terminal+'.account-ack.json',self.store.data)
        self.assertIsNone(self.cloud.access(lambda c:c.checked_spend(OP)['actual']))
        with self.assertRaises(CoreBlocked):self.invoke()
        self.assertFalse(self.sends)

    def test_known_account_denial_reconciles_not_sent_but_unknown_claim_does_not(self):
        def deny(*a):raise CoreBlocked('account_claim_rejected')
        self.account=deny
        with self.assertRaisesRegex(CoreBlocked,'account_claim_rejected'):self.invoke()
        self.assertEqual(self.cloud.access(lambda c:c.checked_spend(OP)['actual']),'0')
        terminal=self.prefix+'inputs/'+s.STEP+'-not-sent.json'
        self.assertEqual(json.loads(self.store.data[terminal+'.account.json'])['account'],'definitely_denied')
        self.assertFalse(self.sends)
    def test_rerun_after_inference_uncertainty_never_acquires_not_sent_witness(self):
        self.failure='ambiguous_provider'
        with self.assertRaises(OSError):self.invoke()
        self.assertIsNone(self.cloud.access(lambda c:c.checked_spend(OP)['actual']))
        self.assertEqual(len(self.sends),1)
        self.assertFalse(any('not-sent' in name for name in self.store.data))
    def test_expired_or_mismatched_dispatch_record_fails_before_reserve(self):
        for k,val in [('run_attempt',2),('event','schedule'),('head_sha','a'*40),('path',s.WF+'.other'),('id',999),('verifiedOwnerDispatch',None)]:
            self.auth_event=lambda rid, k=k,val=val:{**event(rid),k:val}
            with self.subTest(k=k),self.assertRaises(CoreBlocked):self.invoke()
        self.assertFalse(self.sends or self.events)
    def test_explicit_window_missing_or_stale_observation_fails(self):
        for k,v in [('dailyFieldPresent',False),('observedUtc',stamp(NOW-s.guard.timedelta(seconds=65))),
                    ('providerPeriodEnd',stamp(NOW)),('independentKeyFingerprint','f'*64)]:
            keep=self.meter[k];self.meter[k]=v
            with self.subTest(k=k),self.assertRaises(CoreBlocked):self.invoke()
            self.meter[k]=keep
        self.assertEqual(set(self.store.data),{s.STATE});self.assertFalse(self.sends or self.events)
    def test_changed_revision_between_history_check_and_last_gate(self):
        previous=self.budget; changed=[]
        def drift():
            if self.events and not changed:
                def modify(c):
                    c.db.execute("INSERT INTO titles VALUES(?,?,?)",('other/science/1','science','fixture'))
                    c.db.commit()
                self.cloud.access(modify,change=True);changed.append(True)
            return previous()
        self.budget=drift
        with self.assertRaises(CoreBlocked):self.invoke()
        self.assertTrue(changed);self.assertFalse(self.sends)
        self.assertEqual(self.events[-1],('close',JOB,OP,'not_sent'))
class FullFixture(unittest.TestCase):
    def run_fixture(self,mode):
        from tests.test_editorial_science_repair_packet import PacketTest
        from src.editorial_science_repair_packet import prepare_packet
        h=PacketTest();self.addCleanup(h.doCleanups)
        c,docs=h.setup_basis(); ar=c.article;prefix=c.prefix;pr=c.files
        c.put('science/qwen-plan.json',s.json_bytes({'output':json.dumps({'title':'Synthetic retained plan title'})}))
        sections=[f'**Макет {i}**\n\n'+' '.join(f'метка{i}х{n}.' for n in range(90)) for i in range(6)]
        src=('Синтетическое вступление для теста.\n\n'+'\n\n'.join(sections)+' Подпишитесь на «За гранью очевидного».\n').encode()
        c.put('science/deepseek-edited.md',src)
        qa=json.loads(pr[prefix+c.report_key]);qa['text_sha256']=s.digest(src);raw=s.json_bytes(qa)
        c.report_sha=s.digest(raw);c.report_key='reports/'+c.report_sha+'/science/text-qa.json';c.put(c.report_key,raw)
        op=ar+'/edit'; k='requests/edit.json';r=json.loads(pr[prefix+k]);g=json.loads(pr[prefix+'requests/edit.generation.json'])
        r['answer']['choices'][0]['message']['content']=src.decode();r.update(s.reply_proof(op,r['requestModel'],r['fingerprint'],r['answer'],g['generationId']));c.put(k,s.json_bytes(r))
        opts=c.inputs();pack=prepare_packet(ar,**opts,capture_reader=docs.__getitem__);d=json.loads(pack.data)
        lock=s.science.manifest_hash(c.report_sha,s.digest(src),d['originalSourcesSha256'],d['originalHistorySha256'],s.blob_sha(pr[prefix+'science/qwen-plan.json']))
        for mod,k,val in [(s,'TARGET',s.digest(ar)),(s.science,'TARGET',s.digest(ar)),
                          (s.science,'MANIFEST_LOCK',lock),
                          (s.science,'WINDOWS_PIN',s.digest(s.json_bytes([[r['url'],r['windowSha256']] for r in d['newSourceWindows']])))]:
            ctx=patch.object(mod,k,val);ctx.start();self.addCleanup(ctx.stop)
        live=Store();live.data=dict(pr);arc=Store();arc.branch=REF;arc.data=deepcopy(live.data);cloud=CloudCore(live)
        sends=[];events=[]
        def transport(path,key,body=None,**kw):
            if body is None:
                self.assertEqual(path,'/models')
                return {'data':[{'id':s.MODEL,'pricing':{'prompt':'.00001','completion':'.00001'},'pricing_units':{'prompt':'token','completion':'token'}}]}
            self.assertEqual(path,s.PATH);sends.append(body);kw['on_generation_id']('rai-fixture-only')
            target='метка2х30.';repl='тестовое слово.' if mode!='badyear' else '669,6 сола.'
            if mode=='cta':target='За гранью очевидного';repl='Другой канал'
            return {'model':s.MODEL,'usage':{'cost':'0.05'},'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':json.dumps({'patches':[{'before':target,'after':repl}]},ensure_ascii=False)}}]}
        def call():
            s.run(ENV,live=live,frozen=lambda r:arc,meter=lambda t:tagged({'mirrorMatches':True,'schemaDeclaresTotal':True,'status':'daily_readings_agree','dailyFieldPresent':True,'usageDailyRub':'1','reportedRemainingRub':'99','declaredDayLimitRub':'100','verifiedPeriodRemainderRub':'99','creditsRub':'150'}),control=lambda j,m:1,account=lambda *a:(events.append(a) or {'claimed':True,'closed':True}),budget=lambda:{'source':'private_ledger_and_live_owner_policy','ledgerRevision':live.read(s.STATE)[1],'budget':cloud.access(lambda core:core.budget(core.day()))},token='fixture',router=transport,capture=docs.__getitem__,now=lambda:NOW,anchor=binding,dispatch=event,report_selector=lambda a,k:c.report_sha)
        stem=prefix+'revisions/'+s.STEP+'/'
        if mode=='bad_plan':
            arc.data[prefix+'science/qwen-plan.json']=s.json_bytes({'output':json.dumps({'title':'Changed after review'})})
            with self.assertRaises(CoreBlocked):call()
            self.assertFalse(sends or events);return
        if mode=='ok':
            call();self.assertNotEqual(live.read(stem+'candidate.md')[0],src)
            if hasattr(self,'handoff_checks'):
                self.handoff_checks(live,arc,ar,stem)
            record=json.loads(live.read(stem+'review.json')[0]);self.assertEqual(record['fullFactQA'],'pending');self.assertFalse(record['publicationAuthorized'] or record['rssEnabled'])
        else:
            with self.assertRaises(CoreBlocked):call()
            self.assertIsNone(live.read(stem+'candidate.md')[0]);self.assertIsNone(live.read(stem+'review.json')[0])
        with self.assertRaises(CoreBlocked):call()
        self.assertEqual(len(sends),1);self.assertEqual([a[0] for a in events],['claim','close'])
        self.assertEqual(cloud.access(lambda core:core.article_work(ar)[1]),'visual_plan')
        self.assertEqual(cloud.access(lambda core:core.db.execute('select actual from spend where id=?',(ar+'/'+s.STEP,)).fetchone()[0]),'0.05')
        self.assertEqual(live.read(prefix+'science/deepseek-edited.md')[0],src)
        self.assertFalse(any(n.startswith(prefix+'delivery/') for n in live.data))

    def test_full_receipt_and_one_shot_with_real_core(self):self.run_fixture('ok')
    def test_wrong_year_is_settled_but_never_accepted(self):self.run_fixture('badyear')
    def test_plan_blob_drift_stops_before_any_claim_or_model(self):self.run_fixture('bad_plan')
    def test_cta_mutation_is_settled_but_never_accepted(self):self.run_fixture('cta')
