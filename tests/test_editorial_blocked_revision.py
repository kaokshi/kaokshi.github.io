"""One private snapshot; synthetic blobs and a strictly read-only core."""
from copy import deepcopy
import json
import sqlite3
import unittest

from src.editorial_blocked_revision import prepare_basis, SCOPES
from src.editorial_memory import digest
from src.editorial_routerai_receipts import reply_proof
from src.editorial_zen_core import STAGES, Core, CoreBlocked, settings_canonical
from src.editorial_zen_cloud import blob_sha


class ReviewBasisTest(unittest.TestCase):
    def make(self, ch):
        commit = "b"*40
        job = "agent:87654321-4321-4321-4321-123456789012"
        self.article = job+"/"+ch+"/1"
        self.prefix = "articles/"+digest(self.article)+"/"
        self.files = {}
        core = Core(":memory:")
        self.addCleanup(core.db.close)
        models = core.policy["future_order_models"]
        reasoning = dict.fromkeys(models,"off")
        plan = {"mode":"autonomous","plan":{"items":[{"channel":ch,"count":1}],"day":None,"instructions":""},
                "id":job, "editorialSettings":{"models":{"revision":2,"value":models,
                "hash":digest(settings_canonical(models,reasoning))},"reasoning":reasoning}}
        core.submit(plan)
        core.apply_mode(job,"autonomous",1)
        stage, reason, _, leaf = SCOPES[ch]
        for s in STAGES[:STAGES.index(stage)]:
            core.db.execute("INSERT INTO stages VALUES (?,?,?)",(self.article,s,'{"status":"passed"}'))
        self.db = core.db
        core.db.execute("INSERT INTO stages VALUES (?,?,?)",(self.article,stage,json.dumps({"status":"blocked","reason":reason})))
        self.source = "inputs/cinema-evidence.json" if ch=="cinema" else "inputs/sources.json"
        def put(name,b):
            self.files[self.prefix+name]=b
        self.put=put
        put(self.source, b'["source archive"]')
        put("inputs/history.json",b'{"titles":[],"prose":[]}')
        txt = "Archived edited version."
        draft = "Archived draft."
        put(ch+"/deepseek-edited.md",txt.encode())
        put(ch+"/claude-draft.md",draft.encode())
        report = {"text_sha256":digest(txt),"edited_from_sha256":digest(draft),"section_count":6,
                  "issues":["intro_missing"] if ch=="cinema" else []}
        if ch=="science":
            report.update(fact_issues=["unsupported_claim: a"], editorial_attempts=5)
        raw=json.dumps(report).encode()
        self.report_key = f"reports/{digest(raw)}/{ch}/{leaf}.json"
        put(self.report_key,raw)
        lane = "edit" if ch=="cinema" else "audit"
        steps = ["plan","draft","edit",*(f"{lane}-correction-{n}" for n in range(2,6))]
        if ch=="science":
            steps.extend(("plan-length-retry","editorial_and_image_plan","audit-correction-2-qa"))
        for step in steps:
            role="plan" if step.startswith("plan") else "draft" if step=="draft" else (
                "visual_plan" if step=="editorial_and_image_plan" or step.endswith("-qa") else "edit")
            phase=stage if "-correction-" in step else role
            why = ("required_correction" if role=="edit" else "required_check" if role=="visual_plan" else "new_article")
            op=self.article+"/"+step
            self.db.execute("INSERT INTO spend VALUES (?,?,?,?,?,?,?,?,?)",
                            (op,"2026-01-03",self.article,phase,why,None,"1","0","1"))
            fp=digest("request"+step); gen="rai-test-"+step; model=models[role]
            answer={"usage":{"cost":"1"},"choices":[{"finish_reason":"stop",
                     "message":{"content":txt if step=="edit" else draft if step=="draft" else "fixture"}}]}
            put("requests/"+step+".json", json.dumps({"fingerprint":fp,"answer":answer,
                     **reply_proof(op,model,fp,answer,gen)}).encode())
            put("requests/"+step+".generation.json",json.dumps({"schema":"zen-core/provider-generation-v1",
                     "operation":op,"model":model,"fingerprint":fp,"generationId":gen}).encode())
        self.db.commit()
        self.pin=commit
        self.report_sha=digest(raw)

    def inputs(self):
        snap=self.db.serialize()
        self.files["ledger.sqlite"]=snap
        def read(ref, path):
            assert ref==self.pin
            raw=self.files.get(path)
            return (raw,blob_sha(raw)) if raw is not None else (None,None)
        return dict(report_sha256=self.report_sha,source_commit=self.pin,read_at=read,
                    private_ledger_blob=blob_sha(snap))

    def test_scopes_are_distinct_stable_and_never_approve(self):
        for ch in SCOPES:
            with self.subTest(ch=ch):
                self.make(ch)
                inputs=self.inputs(); before=deepcopy(self.files)
                a=prepare_basis(self.article,**inputs)
                self.assertEqual(a,prepare_basis(self.article,**inputs))
                self.assertEqual(a.operation,self.article+"/scoped-text-revision-v1")
                self.assertFalse(a.executable or a.publication_authorized)
                self.assertEqual(before,self.files)
                self.assertEqual(self.files["ledger.sqlite"],self.db.serialize())
                self.pin="c"*40
                b=prepare_basis(self.article,**self.inputs())
                self.assertNotEqual(a.evidence_sha256,b.evidence_sha256)
                self.assertEqual(a.operation,b.operation)

    def test_gates_and_orphans(self):
        for ch in SCOPES:
            for case in ("text","qa","receipt","crossarticle","claim","partial","budget","selected",
                         "delivered","approved","stage","inflight","extra","role","source","statepin"):
                with self.subTest(ch=ch,case=case):
                    self.make(ch); a=self.article; p=self.prefix
                    if case=="text": self.put(ch+"/deepseek-edited.md",b"replacement")
                    if case=="qa": self.put(self.report_key,b'{"approved":true}')
                    if case=="receipt": del self.files[p+"requests/edit.generation.json"]
                    if case=="crossarticle":
                        row=json.loads(self.files[p+"requests/edit.generation.json"])
                        row["operation"]="other/edit"
                        self.put("requests/edit.generation.json",json.dumps(row).encode())
                    if case=="claim": self.put("inputs/scoped-text-revision-v1-claim.json",b"claimed")
                    if case=="partial": self.put("requests/scoped-text-revision-v1.generation.json",b"pending")
                    if case=="budget": self.db.execute("UPDATE spend SET actual='2' WHERE id=?",(a+"/edit",))
                    if case=="selected": self.put("inputs/editorial-selection.json",b"selected")
                    if case=="delivered": self.put("delivery/manifest.json",b"delivered")
                    if case=="approved": self.db.execute("INSERT INTO prose VALUES (?,?,?)",(a,digest("x"),"[]"))
                    if case=="stage": self.db.execute("UPDATE stages SET result='{}' WHERE article=? AND stage=?",(a,SCOPES[ch][0]))
                    if case=="inflight": self.db.execute("UPDATE spend SET actual=NULL WHERE id=?",(a+"/edit",))
                    if case=="extra": self.db.execute("UPDATE spend SET id=id||'-extra' WHERE id=?",(a+"/edit",))
                    if case=="role": self.db.execute("UPDATE job_modes SET mode='manual'")
                    if case=="source": del self.files[p+self.source]
                    self.db.commit()
                    inp=self.inputs()
                    if case=="statepin": inp["private_ledger_blob"]="a"*40
                    with self.assertRaises(CoreBlocked):prepare_basis(a,**inp)

    def test_documented_historical_risk_is_not_an_article_charge(self):
        self.make("cinema")
        self.db.execute("INSERT INTO spend VALUES (?,?,?,?,?,?,?,?,?)", ("other/cinema/1/plan", "2026-01-03",
                "other/cinema/1","plan","new_article",None,"2","0",None))
        with self.assertRaises(CoreBlocked):prepare_basis(self.article,**self.inputs())
        self.db.execute("INSERT INTO bounded_uncertain_charges(request,maximum,evidence_sha) VALUES(?,?,?)",
                        ("other/cinema/1/plan","2","d"*64))
        self.assertEqual(prepare_basis(self.article,**self.inputs()).variant,"cinema-intro")
