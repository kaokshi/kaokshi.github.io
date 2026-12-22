"""Offline contract tests. No network, accounts, provider calls, file writes or credentials."""
import ast, io, importlib.util, json, os, sys, unittest
from contextlib import redirect_stdout, redirect_stderr
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch
spec=importlib.util.spec_from_file_location("screen",Path(__file__).with_name("screen.py"))
s=importlib.util.module_from_spec(spec); spec.loader.exec_module(s)
REV="1"*40; SHA="2"*40
class Store:
    branch="main"
    def __init__(self): self.data={}; self.writes=[]
    def verified_path(self,p): return s.ROOT+"/"+p
    def read(self,p): return (b"private",REV) if p=="ledger.sqlite" else self.data.get(p,(None,None))
    def write(self,p,b,prev):
        assert p==s.PROOF and prev is None and p not in self.data
        self.writes.append(p); self.data[p]=(b,SHA); return SHA
class Reply(io.BytesIO):
    headers={"Content-Type":"application/json"}; status=200
class Opener:
    def __init__(self,rem=60,usage=50,limit=100,disabled=False): self.reads=[]; self.opts=(rem,usage,limit,disabled)
    def open(self,req,timeout):
        assert req.get_method()=="GET" and req.data is None
        assert req.full_url in ("https://routerai.ru/api/v1/key","https://routerai.ru/api/v1/credits")
        self.reads.append(req.full_url.rsplit("/",1)[1]); rem,u,lim,dis=self.opts
        d={"key":{"limit":lim,"usage":u,"limit_remaining":rem,"limit_reset":"daily","disabled":dis},"credits":{"credits":30}}
        return Reply(json.dumps({"data":d[self.reads[-1]]}).encode())
def snap():
    b={k:"100" for k in ("mainDailyRub","mainRemainingRub","reserveRemainingRub","rollingCapRub","rollingRemainingRub")}
    return {"source":"private_ledger_and_live_owner_policy","ledgerRevision":REV,"budget":dict(b,timezone="Europe/Moscow",day="2026-12-22",unsettledRequest=False,overrun=False,rollingOverrun=False)}
def state():
    return dict(source="live_control",publicationAuthorized=False,rssEnabled=False,stopped=False,privateExecutionConfigured=True,
                productionHold=False,chatHold=False,claudyHold=False,laneHolds=dict.fromkeys(s.CHANNELS,False))
def control(c): return {"get_status":state,"get_budget":snap}[c]()
def funds(o=None): return s.available("not-a-real-api-key",o or Opener())
def run(store=None,ctrl=control,opener=None,holds=(5,5,D("20.87662112135235168"))):
    obj=Store() if store is None else store
    def gethold(rev): assert rev==REV; return holds
    s.receipt(obj,ctrl,gethold,lambda:funds(opener),lambda data:SHA,source=SHA,now=lambda:100)
    return json.loads(obj.data[s.PROOF][0]),obj
class Cases(unittest.TestCase):
    def test_exact_private_scope(self):
        op=Opener(); r,obj=run(opener=op)
        self.assertEqual(op.reads,["key","credits"]); self.assertEqual(obj.writes,[s.PROOF]); self.assertFalse(r["inference"])
        self.assertFalse(r["approval"]);self.assertEqual(D(r["availableAfterHoldsRub"]),D("9.12337887864764832"))
    def test_scope_and_redaction(self):
        def c(k):
            d=control(k); d["ownerEmail"]="secret-person";d["token"]="secret-key"
            if k=="get_budget": d["budget"]["article"]="secret-story"
            return d
        raw=json.dumps(run(ctrl=c)[0]); self.assertNotIn("secret-",raw);self.assertNotIn("ownerEmail",raw)
    def test_no_overwrite(self):
        _,obj=run(); op=Opener()
        with self.assertRaises(s.Blocked): run(obj,opener=op)
        self.assertEqual(op.reads,[]);self.assertEqual(obj.writes,[s.PROOF])
    def test_no_public_sink(self):
        obj=Store();obj.verified_path=lambda p:"public/"+p
        with self.assertRaises(s.Blocked): run(obj)
        self.assertFalse(obj.writes)
    def test_drift(self):
        n=0
        def c(k):
            nonlocal n
            d=control(k)
            if k=="get_budget":
                n+=1
                if n>1:d["ledgerRevision"]="3"*40
            return d
        o=Store()
        with self.assertRaises(s.Blocked): run(o,ctrl=c)
        self.assertFalse(o.writes)
    def test_limit_zero_not_inferred_from_credits(self):
        r,_=run(opener=Opener(rem=80,usage=150,limit=100))
        self.assertEqual(r["keyConservative"],"0");self.assertEqual(r["availableAfterHoldsRub"],"0")
    def test_unlimited_only_if_both_null(self):
        r,_=run(opener=Opener(rem=None,usage=5,limit=None));self.assertIsNone(r["keyConservative"])
        with self.assertRaises(s.Blocked):run(opener=Opener(rem=10,limit=None))
    def test_declines_disabled_key(self):
        with self.assertRaises(s.Blocked):run(opener=Opener(disabled=True))
    def test_no_redirects(self): self.assertIsNone(s.NoRedirect().redirect_request(None,None,None,None,None,None))
    def test_duplicate_provider_key(self):
        with self.assertRaises(s.Blocked):s.unique([("balance",1),("balance",99)])
    def test_fail_closed_missing_gate(self):
        def c(k):
            d=control(k)
            if k=="get_status": d["publicationAuthorized"]=True
            return d
        with self.assertRaises(s.Blocked):run(ctrl=c)
    def test_owner_only_no_debug_no_retry(self):
        e=dict(GITHUB_REPOSITORY=s.REPOSITORY,GITHUB_REF="refs/heads/main",GITHUB_EVENT_NAME="workflow_dispatch",
               GITHUB_RUN_ATTEMPT="1",GITHUB_ACTOR="kaokshi",GITHUB_TRIGGERING_ACTOR="kaokshi",GITHUB_SHA=SHA)
        s.authorized(e)
        for k,v in (("GITHUB_REF","refs/pull/9"),("GITHUB_ACTOR","bot"),("GITHUB_TRIGGERING_ACTOR","bot"),
             ("GITHUB_RUN_ATTEMPT","2"),("RUNNER_DEBUG","1"),("GITHUB_EVENT_NAME","push")):
            with self.assertRaises(s.Blocked):s.authorized(dict(e,**{k:v}))
    def test_generic_public_error(self):
        def failure(*args):print("raw-private");raise ValueError("secret-content")
        buf=io.StringIO()
        with patch.object(s,"live",failure),redirect_stdout(buf),redirect_stderr(buf): self.assertEqual(s.cli(),1)
        self.assertEqual(buf.getvalue(),"private_funding_receipt=not_confirmed\n")
    def test_one_private_mutation_only(self):
        t=ast.parse(Path(__file__).with_name("screen.py").read_text())
        names=[z.func.attr for z in ast.walk(t) if isinstance(z,ast.Call) and isinstance(z.func,ast.Attribute)]
        self.assertEqual(names.count("write"),1); self.assertNotIn("dispatch",names); self.assertNotIn("submit",names)
class Diagnoses(unittest.TestCase):
    def test_scaled_zero_in_unsettled_hold_uses_exact_storage_arithmetic(self):
        import sqlite3
        from types import SimpleNamespace
        from contextlib import closing
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("CREATE TABLE spend(id TEXT,main TEXT,reserve TEXT,actual TEXT); CREATE TABLE bounded_uncertain_charges(request TEXT);")
            bound=D("2.12345678901234567"); main=min(bound,D("100")); reserve=bound-main
            self.assertEqual(str(reserve),"0E-17")
            db.execute("INSERT INTO spend VALUES ('fake',?,?,NULL)",(str(main),str(reserve)))
            db.execute("INSERT INTO bounded_uncertain_charges VALUES ('fake')")
            self.assertEqual(s.aggregate_holds(SimpleNamespace(db=db)),(1,1,bound))
            self.assertEqual(db.total_changes,2)
    def test_boundary_does_not_relax_ordinary_nonzero_or_provider_fields(self):
        for value in ("0E-7","0E-17","0E-28","0E-64"):
            self.assertEqual(s.exact(value),D("0"))
        for value in ("-0E-17","0e-17","0E-0007","0E+7","0E-65","1E-17","1e3","NaN"," 0E-17",0,None):
            with self.subTest(value=value),self.assertRaises(s.Blocked): s.exact(value)
        with self.assertRaises(s.Blocked): s.provider_amount("0E-17")
    def assert_code(self,call,label):
        def execute(env): call()
        buf=io.StringIO()
        with patch.object(s,"live",execute),redirect_stdout(buf),redirect_stderr(buf): self.assertEqual(s.cli(),1)
        self.assertEqual(buf.getvalue(),"private_funding_receipt=not_confirmed\nprivate_funding_stage="+label+"\n")
    def test_private_provider_error_cannot_enter_logs(self):
        for path,expected in [("key","provider_key"),("credits","provider_credits")]:
            with self.subTest(path=path):
                class Bad(Opener):
                    def open(self,req,timeout):
                        if req.full_url.endswith("/"+path):
                            print("private-test-token; balance=999; fake@example.invalid")
                            raise RuntimeError("private-test-token\n::notice::arbitrary")
                        return super().open(req,timeout)
                obj=Store();self.assert_code(lambda:run(obj,opener=Bad()),expected);self.assertEqual(obj.writes,[])
    def test_wrong_public_label_never_exposes_untrusted_detail(self):
        def bad(env): raise s.StageFailure("private-test-token\n::notice::arbitrary")
        buf=io.StringIO()
        with patch.object(s,"live",bad),redirect_stdout(buf),redirect_stderr(buf):self.assertEqual(s.cli(),1)
        self.assertEqual(buf.getvalue(),"private_funding_receipt=not_confirmed\n")
    def test_distinguishes_control_read_contract_hold_and_destination(self):
        def badctrl(cmd): raise ValueError("private-test-url")
        def wrong_status(cmd): return badctrl(cmd) if cmd=="get_status" else control(cmd)
        def invalid(cmd):
            data=control(cmd)
            if cmd=="get_budget": data["budget"]["rollingRemainingRub"]="1E-20"
            return data
        for f,stage_name in [(lambda o:run(o,ctrl=badctrl),"budget_read"),
                             (lambda o:run(o,ctrl=wrong_status),"status_read"),
                             (lambda o:run(o,ctrl=invalid),"budget_contract"),
                             (lambda o:run(o,holds=(1,3,D(0))),"held_totals")]:
            with self.subTest(stage_name=stage_name):
                obj=Store();self.assert_code(lambda:f(obj),stage_name);self.assertEqual(obj.writes,[])
        obj=Store();obj.verified_path=lambda p:"somewhere-else";self.assert_code(lambda:run(obj),"private_destination")
    def test_distinguishes_failed_write_from_unverified_write(self):
        class Reject(Store):
            def write(self,*args):raise PermissionError("private-test-secret")
        class Mismatch(Store):
            def read(self,p):return (b"wrong",SHA) if p==s.PROOF and self.writes else super().read(p)
        a=Reject();b=Mismatch();self.assert_code(lambda:run(a),"private_write");self.assert_code(lambda:run(b),"private_verify")
        self.assertEqual(a.writes,[]);self.assertEqual(b.writes,[s.PROOF])
    def test_scaled_zero_without_hold_is_not_a_release_and_does_not_increase_provider_funds(self):
        def ctrl(k):
            v=control(k)
            if k=="get_budget":v["budget"]["mainRemainingRub"]="0E-17"
            return v
        r,obj=run(ctrl=ctrl);self.assertEqual(r["mainRemainingRub"],"0");self.assertFalse(r["approval"])
        self.assertEqual(obj.writes,[s.PROOF]);self.assertEqual(D(r["availableAfterHoldsRub"]),D("9.12337887864764832"))

if __name__=="__main__":unittest.main()
