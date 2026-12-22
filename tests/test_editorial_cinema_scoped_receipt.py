"""Private-recovery mechanism with pinned synthetic inputs and synthetic provider evidence."""
from decimal import Decimal
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src import editorial_cinema_scoped_receipt as sc
from src.editorial_memory import digest, json_bytes
from src.editorial_routerai_receipts import reply_proof
from src.editorial_routerai_two_articles import json_bytes as request_json
from src.editorial_zen_core import CoreBlocked


ART='agent:00000000-0000-0000-0000-000000000001/cinema/1'
OP=ART+'/scoped-text-revision-v1'
FILM='Q123456'

class CinemaScopedReceiptTest(unittest.TestCase):
    def setUp(self):
        sections = [f"**Макет {i}**\n\n" + " ".join(f"метка{i}х{n}." for n in range(90)) for i in range(6)]
        self.source = ("\n\n".join(sections) + " Подпишитесь на «Кадр за Кадром».\n").encode()
        draft = b"synthetic-different-draft"
        self.data = {"cinema/claude-draft.md":draft,"cinema/deepseek-edited.md":self.source,
                     "inputs/history.json": json_bytes({"prose":[],"titles":[]}),
                     "cinema/qwen-plan.json":json_bytes({"output":json.dumps({"qid":FILM,"year":3000,"title":"Fixture"})}),
                     "inputs/cinema-evidence.json":json_bytes({"film":{"qid":FILM,"year":3000},"records":[
                         {"url":f"https://{i}.example.test", "text":"Synthetic source", "status":"accessible"} for i in range(3)]}),
                     'qa':json_bytes({"text_sha256":digest(self.source),"edited_from_sha256":digest(draft),
                                           "section_count":6,"issues":["intro_missing"]})}
        raw=self.data.pop('qa');self.qa='reports/'+digest(raw)+'/cinema/text-structural-qa.json';self.data[self.qa]=raw
        self.basis = SimpleNamespace(article=ART, operation=OP, variant="cinema-intro",
                                     parent_text_sha256=digest(self.source), report_sha256=digest(self.data[self.qa]),
                                     stage="edit", blocked_reason="edited_text_structural_check_failed",
                                     original_author_model="google/gemini-3.5-flash", original_editor_model="anthropic/claude-sonnet-5.5",
                                     history_sha256=digest(self.data["inputs/history.json"]),
                                     parent_source_sha256=digest(self.data["inputs/cinema-evidence.json"]),source_commit="5"*40)
        self.model = sc.MODEL
        for k,v in (('LOCK',sc.manifest_lock({key:sc.blob_sha(val) for key,val in self.data.items()})),('TARGET',digest(ART))):
            patcher=patch.object(sc,k,v);patcher.start();self.addCleanup(patcher.stop)
        self.intro = "Синтетическое вступление для стенда проверки границ и контрольной суммы."
        self.price = "0.61"
        self.charge={"id":OP,"article":ART,"stage":"edit","reason":"required_correction","actual":self.price,
                     "slot":None,"main":self.price,"reserve":"0"}

    def reader(self, data=None):
        def read_at(commit,path):
            self.assertEqual(commit,self.basis.source_commit)
            prefix="articles/"+digest(ART)+"/"
            self.assertTrue(path.startswith(prefix))
            raw=(data or self.data).get(path.removeprefix(prefix))
            return (raw,sc.blob_sha(raw)) if raw is not None else (None,None)
        return read_at

    def fixture_receipts(self, *, code=None, model=None, fingerprint=None, op=None, finish="stop", content=None):
        request=sc.request_preview(self.reader(),self.basis,self.model)
        fp=fingerprint or digest(request_json({"path":"/chat/completions","body":request}))
        model=model or self.model; op=op or OP
        ans={"model":model,"id":"fixture","usage":{"cost":self.price},"choices":[{"finish_reason":finish,
             "message":{"role":"assistant","content":content if content is not None else json.dumps(
                 {"intro":self.intro} if code is None else code)}}]}
        gid="rai-fixture-generation"
        answer={"fingerprint":fp,"answer":ans,**reply_proof(op,model,fp,ans,gid)}
        gen=json_bytes({"schema":"zen-core/provider-generation-v1","operation":op,"model":model,
                        "generationId":gid,"fingerprint":fp})
        return {"reply":json_bytes(answer),"generation":gen,"charge":self.charge,"max_rub":Decimal("1.00")}

    def inspect(self, data=None, basis=None, model=None, **kw):
        return sc.verify_candidate(self.reader(data),basis or self.basis,model or self.model,**kw)

    def test_receipt_one_intro_original_six_sections_unchanged(self):
        r=self.inspect(**self.fixture_receipts())
        self.assertEqual(r.source,(self.intro+"\n\n").encode()+self.source)
        self.assertEqual(r.actual_rub,Decimal("0.61")); self.assertEqual(r.parent_sha256,digest(self.source))
        self.assertEqual(r.output_sha256,digest(r.source)); self.assertNotEqual(r.output_sha256,r.parent_sha256)

    def test_reentry_does_not_accept_unverified_html_or_stale_preferred_selection(self):
        r=self.inspect(**self.fixture_receipts())
        self.assertEqual(sc.recheck_for_original_runner(r, self.source, expected_output=r.output_sha256),r.source.decode())
        for record,parent,pin in ((None,self.source,r.output_sha256),(r,self.source+b"!",r.output_sha256),
                                 (r,self.source,r.parent_sha256),(vars(r),self.source,r.output_sha256)):
            with self.assertRaises(CoreBlocked):
                sc.recheck_for_original_runner(record,parent,expected_output=pin)

    def test_archived_scope_cannot_switch_film_draft_provenance_or_which_qa_passed(self):
        receipts=self.fixture_receipts()
        for key in self.data:
            with self.subTest(key=key),self.assertRaises(CoreBlocked):
                self.inspect(data={**self.data,key:self.data[key]+b" "},**receipts)
        for k in ("parent_text_sha256","report_sha256","article","operation","variant","parent_source_sha256","history_sha256",
                  "stage","blocked_reason","original_author_model","original_editor_model"):
            with self.subTest(k=k),self.assertRaises(CoreBlocked):
                b=SimpleNamespace(**{**vars(self.basis),k:"changed"})
                self.inspect(basis=b,**receipts)
        for model in (*sc.PRIOR_MODELS,"qwen/qwen3.6-plus","not-allowlisted/example"):
            with self.assertRaises(CoreBlocked):
                self.inspect(model=model,**receipts)

    def test_dedicated_generation_model_cost_selected_request_and_claim_must_match(self):
        wrong=[self.fixture_receipts(op=ART+"/edit-correction-2"),
               self.fixture_receipts(model="anthropic/claude-sonnet-5.5"),self.fixture_receipts(fingerprint="5"*64)]
        for field in ("reply", "generation"):
            wrong.extend({**self.fixture_receipts(),field:v} for v in (None,b"{}",b'{"v":"a","v":"b"}'))
        for field in self.charge:
            wrong.append({**self.fixture_receipts(),"charge":{**self.charge,field:"other" if field!="actual" else "0.60"}})
        wrong.append({**self.fixture_receipts(),"max_rub":Decimal("0.60")})
        for row in wrong:
            with self.assertRaises(CoreBlocked):
                self.inspect(**row)

    def test_ambiguous_marker_missing_intro_markup_duplicate_and_length_are_not_success(self):
        data=[self.fixture_receipts(finish="length"),self.fixture_receipts(code={"patches":[]}),
              self.fixture_receipts(content='{"intro":"a","intro":"b"}'),
              self.fixture_receipts(code={"intro":self.intro,"publish":True}),
              self.fixture_receipts(code={"intro":self.intro+"\n**unexpected**"}),
              self.fixture_receipts(code={"intro":" ".join(self.source.decode().split("\n\n")[1].split()[:16])})]
        for row in data:
            with self.assertRaises(CoreBlocked):
                self.inspect(**row)

    def test_scope_model_is_required_and_no_network_authority_is_issued(self):
        request=sc.request_preview(self.reader(),self.basis,self.model)
        self.assertEqual(set(request),{"model","messages","max_tokens","reasoning"})
        self.assertEqual(request["max_tokens"],1200); self.assertEqual(request["reasoning"],{"enabled":False})
        r=self.inspect(**self.fixture_receipts())
        for field in ("mayPublish","dispatch","approval","markPassed","release"):
            self.assertFalse(hasattr(r,field))

    def test_independent_known_original_method_must_satisfy_pinned_structural_gate(self):
        self.data[self.qa]=json_bytes({"text_sha256":digest(self.source),"edited_from_sha256":"a"*64,
                                         "section_count":6,"issues":[]})
        with patch.object(sc,'LOCK',sc.manifest_lock({key:sc.blob_sha(val) for key,val in self.data.items()})),self.assertRaises(CoreBlocked):
            sc.request_preview(self.reader(),self.basis,self.model)
