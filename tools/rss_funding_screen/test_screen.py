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
if __name__=="__main__":unittest.main()
