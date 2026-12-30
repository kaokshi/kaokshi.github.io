"""Fixed synthetic inputs: no account, network, queue, model or external file reads."""
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
import os, json, sqlite3, unittest
from unittest.mock import patch
from src import editorial_cinema_one_shot as s
from src.editorial_zen_core import Core, CoreBlocked
from src.editorial_zen_cloud import CloudCore, Conflict

JOB='agent:00000000-0000-0000-0000-000000000001'; ART=JOB+'/cinema/1'; OP=ART+'/'+s.STEP
REF='a'*40; SHA='e'*40; FIXTURE_PIN='2'*64
ENV=dict(GITHUB_ACTOR='kaokshi',GITHUB_TRIGGERING_ACTOR='kaokshi',GITHUB_REPOSITORY=s.REPO,
         GITHUB_ACTOR_ID='270664787',GITHUB_EVENT_NAME='workflow_dispatch',GITHUB_RUN_ATTEMPT='1',
         GITHUB_REF='refs/heads/main',GITHUB_WORKFLOW_REF=s.REPO+'/'+s.WF+'@refs/heads/main',
         GITHUB_SHA=SHA,TRUSTED_WORKFLOW_SHA=SHA,GITHUB_RUN_ID='200',CONFIRM_ONE='true',
         ZEN_PROJECT_KEY_FINGERPRINT=FIXTURE_PIN)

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
        self.cloud.access(lambda c:c.submit({'id':JOB,'mode':'autonomous','plan':{'items':[{'channel':'cinema','count':1}],'day':None,'instructions':''}}),change=True)
        self.cloud.access(lambda c:c.apply_mode(JOB,'autonomous',1),change=True)
        def stage(c):
            c.stage_result(ART,'plan',{'status':'passed'});c.stage_result(ART,'draft',{'status':'passed'});
            c.stage_result(ART,'edit',{'status':'blocked','reason':'edited_text_structural_check_failed'})
        self.cloud.access(stage,change=True)
        self.snapshot=Store();self.snapshot.branch=REF;self.snapshot.data=deepcopy(self.store.data)
        self.prefix='articles/'+s.digest(ART)+'/'
        self.snapshot.data[self.prefix+'cinema/deepseek-edited.md']=b'old synthetic text'
        self.b=SimpleNamespace(article=ART,operation=OP,variant='cinema-intro',mode_revision=1,
                original_author_model='oldwriter',original_editor_model='oldeditor',evidence_sha256='d'*64,
                parent_text_sha256=s.digest(b'old synthetic text'))
        self.meter=dict(keyFingerprint=FIXTURE_PIN,status='daily_readings_agree',dailyFieldPresent=True,mirrorMatches=True,schemaDeclaresTotal=True,
                        usageDailyRub='5',verifiedPeriodRemainderRub='40',creditsRub='50',reportedRemainingRub='40',declaredDayLimitRub='45')
        self.body={'model':s.MODEL,'reasoning':{'enabled':False},'max_tokens':1200,
            'messages':[{'role':'system','content':'fixture'},{'role':'user','content':'sample'}]}
        self.rates={k:D(v) for k,v in [('prompt','.001'),('completion','.001')]}
        self.sends=[];self.events=[];self.failure='';self.nr=0
        for obj,k,v in ((s,'TARGET',s.digest(ART)),(s,'prepare_basis',lambda *a,**kw:self.b),
              (s.cinema,'request_preview',lambda *a:self.body),(s.cinema,'verify_candidate',self.verify),
              (s.cinema,'recheck_for_original_runner',lambda c,o,expected_output:c.source.decode())):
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
        if self.failure=='change_key' and args[0]=='claim':self.meter['keyFingerprint']='3'*64
        if self.failure=='change_room' and args[0]=='claim':self.meter['reportedRemainingRub']='0.01'
    def route(self,path,key,body=None,**options):
        if body is None:
            self.assertEqual(path,'/models');return {'data':[{'id':s.MODEL,'pricing':dict(self.rates),'pricing_units':dict.fromkeys(self.rates,'token')}]}
        self.assertEqual((path,body['model']),('/chat/completions',s.MODEL));self.sends.append(body)
        if self.failure=='ambiguous_provider':raise OSError('POST uncertainty')
        if self.failure!='no_generation_header':options['on_generation_id']('rai-fixture-002')
        return {'model':s.MODEL,'usage':{'cost':'0.12'},'choices':[]}
    def invoke(self,env=ENV):
        return s.run(env,live=self.store,frozen=lambda r:self.snapshot,meter=lambda _:self.meter,
            control=lambda j,m:1,account=self.account,budget=self.budget,token='synthetic-key',router=self.route)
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
        rec=json.loads(self.store.read(self.prefix+'revisions/'+s.STEP+'/review.json')[0]);self.assertEqual(rec['fullEditorialQA'],'pending');self.assertFalse(rec['publicationAuthorized'] or rec['rssEnabled']);self.assertTrue(rec['freshStructuralQA'])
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
    def test_real_cli_wires_identity_observation_without_printing_the_pin(self):
        import io
        from contextlib import redirect_stdout
        from tools.rss_funding_screen import period
        output = io.StringIO()
        env = {**ENV, 'EDITORIAL_PRIVATE_TOKEN': 'fixture', 'ROUTERAI_API_KEY': 'fixture'}
        with patch.dict(os.environ, env, clear=True), redirect_stdout(output), \
                patch.object(s, 'configured_guard'), patch.object(s, 'configured_account'), \
                patch.object(s, 'GitHubStore'), patch.object(s, 'run', side_effect=CoreBlocked(
                    'project_key_unconfirmed')) as route:
            self.assertEqual(s.cli(), 1)
        self.assertIs(route.call_args.kwargs['meter'], period.collect_observation)
        self.assertNotIn(FIXTURE_PIN, output.getvalue())
        self.assertIn('project_key_unconfirmed', output.getvalue())

    def test_missing_or_wrong_identity_never_claims_even_when_balances_match(self):
        for invalid in (None, '', False, '2'*63, '3'*64, '\u0430'*64):
            with self.subTest(invalid=invalid), patch.dict(self.meter, keyFingerprint=invalid):
                with self.assertRaisesRegex(CoreBlocked, 'project_key_unconfirmed'):
                    self.invoke()
        with self.assertRaisesRegex(CoreBlocked, 'project_key_unconfirmed'):
            self.invoke({k:v for k,v in ENV.items() if k!='ZEN_PROJECT_KEY_FINGERPRINT'})
        self.assertFalse(self.events or self.sends)
        self.assertEqual(set(self.store.data), {s.STATE})

    def test_identity_changes_under_account_lock_never_send_or_retry(self):
        self.failure = 'change_key'
        with self.assertRaisesRegex(CoreBlocked, 'project_key_unconfirmed'):
            self.invoke()
        self.assertEqual([event[0] for event in self.events], ['claim'])
        self.assertFalse(self.sends)
        self.meter['keyFingerprint'] = FIXTURE_PIN
        with self.assertRaises(CoreBlocked):
            self.invoke()
        self.assertFalse(self.sends)

    def test_meter_staleness_including_midnight_in_either_zone(self):
        from datetime import datetime, timedelta, timezone
        for hour, seconds in [(20,2), (23,2), (12,120), (12,-1)]:
            start = datetime(2026,1,1,hour,59,59,tzinfo=timezone.utc)
            with self.subTest(hour=hour,seconds=seconds), self.assertRaisesRegex(
                    CoreBlocked, 'provider_observation_stale'):
                s._fresh(start,start+timedelta(seconds=seconds))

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
        self.snapshot.data[s.STATE]=self.store.data[s.STATE];self.meter.update(reportedRemainingRub='10.3',verifiedPeriodRemainderRub='10.3',usageDailyRub='34.7')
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
        t=(Path(__file__).resolve().parents[1]/s.WF).read_text()
        for x in ('schedule:', 'push:', 'pull_request','actions: write','TELEGRAM_BOT_TOKEN','ZEN_CORE_PRODUCTION_ENABLED','inputs.pilot_job'):
            self.assertNotIn(x,t)
        self.assertIn('default: false',t);self.assertIn('github.event_name == \'workflow_dispatch\'',t)
        self.assertIn('ZEN_PROJECT_KEY_FINGERPRINT: ${{ secrets.ZEN_PROJECT_KEY_FINGERPRINT }}',t)
        self.assertNotIn('inputs.key', t)


class EndToEnd(unittest.TestCase):
    def test_real_private_validation_and_real_core_with_a_synthetic_transport(self):
        # The only fabricated inputs are explicitly synthetic test fixtures and a
        # stand-in network. Real historic validation, request→receipt linkage,
        # scoping, settlement, structural verification and archival all run.
        from tests import test_editorial_blocked_revision as h
        from tests import test_editorial_cinema_scoped_receipt as m
        hist=h.ReviewBasisTest(); hist.make('cinema');self.addCleanup(hist.doCleanups)
        film=m.CinemaScopedReceiptTest();film.setUp();self.addCleanup(film.doCleanups)
        art=hist.article;scope=s.digest(art);pr='articles/'+scope+'/'
        hist.files.pop(pr+hist.report_key);hist.files.update({pr+k:v for k,v in film.data.items()})
        for step,k in [('edit','cinema/deepseek-edited.md'),('draft','cinema/claude-draft.md')]:
            name=pr+'requests/'+step+'.json';r=json.loads(hist.files[name]);g=json.loads(hist.files[pr+'requests/'+step+'.generation.json'])
            r['answer']['choices'][0]['message']['content']=film.data[k].decode();r.update(s.reply_proof(art+'/'+step,r['requestModel'],r['fingerprint'],r['answer'],g['generationId']));hist.files[name]=s.json_bytes(r)
        live=Store();live.data=dict(hist.files);live.data[s.STATE]=hist.db.serialize();arc=Store();arc.branch=REF;arc.data=deepcopy(live.data)
        c=CloudCore(live);net=[];actions=[]
        def route(path,key,data=None,**opts):
            if data is None:
                self.assertEqual(path,'/models');return {'data':[{'id':s.MODEL,'pricing':dict(prompt='.0001',completion='.0003'),'pricing_units':dict(prompt='token',completion='token')}]}
            self.assertEqual(path,'/chat/completions');net.append(data['model']);opts['on_generation_id']('rai-fixture-private')
            return {'id':'fixture','model':s.MODEL,'usage':{'cost':'0.12'},'choices':[{'finish_reason':'stop','message':
                    {'role':'assistant','content':json.dumps({'intro':film.intro},ensure_ascii=False)}}]}
        def budget():return dict(source='private_ledger_and_live_owner_policy',ledgerRevision=live.read(s.STATE)[1],budget=c.access(lambda x:x.budget(x.day())))
        def call():
            s.run(ENV,live=live,frozen=lambda r:arc,control=lambda j,m:1,account=lambda *x:actions.append(x),budget=budget,
                token='test-only',router=route,meter=lambda _:dict(keyFingerprint=FIXTURE_PIN,mirrorMatches=True,schemaDeclaresTotal=True,status='daily_readings_agree',
                dailyFieldPresent=True,usageDailyRub='0',reportedRemainingRub='50',verifiedPeriodRemainderRub='50',declaredDayLimitRub='50',creditsRub='50'))
        with patch.object(s,'TARGET',scope),patch.object(s.cinema,'TARGET',scope),patch.object(s,'REPORT',film.basis.report_sha256):
            call()
            with self.assertRaises(CoreBlocked):call()
        self.assertEqual(net,[s.MODEL]);self.assertEqual([x[0] for x in actions],['claim','close']);self.assertEqual(c.access(lambda x:x.article_work(art)[1]),'edit')
        new=live.read(pr+'revisions/'+s.STEP+'/candidate.md')[0];self.assertEqual(new,(film.intro+'\n\n').encode()+film.source)
        self.assertEqual(c.access(lambda x:tuple(x.db.execute("SELECT id,actual FROM spend WHERE id=?",(art+'/'+s.STEP,)).fetchone())),(art+'/'+s.STEP,'0.12'))
        self.assertFalse(c.access(lambda x:x.db.execute('SELECT 1 FROM prose').fetchone()));self.assertFalse(any('manifest.json' in n for n in live.data))
