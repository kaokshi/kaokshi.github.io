"""Synthetic-only version lineage tests. No credentials, account, or transport."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src import editorial_review as review
from src import editorial_science_draft_revision_review as route
from src import editorial_zen_pair_next_review as preview
from src.editorial_ai_check import MODEL_A
from src.editorial_image_provenance import metadata_sha256
from src.editorial_length import length_policy
from src.editorial_manifest import SCHEMA
from src.editorial_memory import digest
from src.editorial_package import package
from src.editorial_routerai_receipts import decode_evidence, reply_proof
from src.editorial_routerai_two_articles import json_bytes
from src.editorial_subscription import CHANNELS
from src.editorial_zen_core import CONFIG, STAGES, Core, CoreBlocked, settings_canonical
from src.editorial_zen_executor import classify
from src.editorial_zen_pair_guard import STEPS
from src.editorial_zen_parallel import plan_hash
from tests.test_editorial_cinema_sources import jpg
from tests.test_editorial_zen_pair_next_review import briefing

JOB = "agent:00111111-2222-4333-a444-555555555555"
ARTICLE = JOB + "/science/1"
PARTIAL = "Synthetic paid answer cut off."
CLAIM = "Луна влияет на приливы у берегов."


def whole(edit=False):
    sections = ["Берег", "Луна", "Ритм", "Залив", "Судно", "Итог"]
    blocks = [CLAIM + (" Синтетическая проверка редакции." if edit else " Синтетический полный ответ.")]
    for i, heading in enumerate(sections):
        words = ("Вымышленная тестовая фраза о теме " + heading.lower() + " без новых фактов.")
        blocks.extend(["**" + heading + "**", " ".join(words for _ in range(13))])
    return "\n\n".join([*blocks, f"Подпишитесь на «{CHANNELS['science']}»."])


def response(step, model, key, text, identity, *, finish="stop", cost="0.001"):
    op = ARTICLE + "/" + step
    result = {"usage": {"cost": cost}, "choices":[{"finish_reason": finish, "message":{"content":text}}]}
    return {step + ".json": json_bytes({"fingerprint":key, "answer":result,
                                       **reply_proof(op,model,key,result,identity)}),
            step + ".generation.json": json_bytes({"schema":"zen-core/provider-generation-v1",
                                                  "operation":op,"model":model,"fingerprint":key,
                                                  "generationId":identity})}


class RevisionTrace(TestCase):
    def setUp(self):
        prev, args = briefing()
        self.c = Core(":memory:")
        self.addCleanup(self.c.db.close)
        models = decode_evidence(CONFIG.read_bytes())["future_order_models"]
        reasoning = {**dict.fromkeys(models,"off"),"draft":"low"}
        settings = {"models":{"revision":7,"value":models,"hash":digest(settings_canonical(models,reasoning))},
                    "reasoning":reasoning}
        self.c.submit({"id":JOB,"mode":"autonomous","editorialSettings":settings,
                       "plan":{"day":None,"instructions":"Synthetic","items":[{"channel":"science","count":1}]}})
        self.c.stage_result(ARTICLE,"plan",{"status":"passed"})
        self.c.stage_result(ARTICLE,"draft",{"status":"blocked","reason":"batch_step_not_approved"})
        self.snapshot = preview.Snapshot("a"*40,digest("synthetic archive"),digest("cinema not science"),
                                         prev,Decimal("0.002"),Decimal(0),Decimal(17),Decimal(50),self.c.day())
        self.legacy_body = preview._body(args["prompt"], 3600, "low")
        old_plan = decode_evidence(args["saved_plan"])["output"]
        self.old = response("plan", models["plan"], digest("original plan payload"),old_plan,"rai-test-plan")
        self.old.update(response("draft", models["draft"], digest(self.legacy_body),PARTIAL,"rai-test-partial",finish="length"))
        self.scope = route.archived_scope(ARTICLE,self.snapshot,self.legacy_body,self.old)
        self.units = preview.science(prev, **args)
        context, view = route._visible(args["records"], args["windows"], args["source_pin"])
        old = preview.source_context(decode_evidence(args["old_sources"]))
        revised_prompt = (args["prompt"].replace("Фильм для киноподборки не нужен здесь. ", "")
                          .replace("\n"+old,preview.NOTE+"\n"+context))
        self.body = preview._body(revised_prompt, self.units.max_tokens, "low")
        self.plan_pin = plan_hash([self.units.request_sha,self.units.evidence_sha,args["source_pin"],digest(view)])
        self.new = response(route.STAGE,models["draft"],digest(self.body),whole(),"rai-test-revision")
        self.inputs = dict(snapshot=self.snapshot,expected_scope=self.scope,previous_request=self.legacy_body,
                           comparison=self.units,expected_comparison=self.plan_pin,body=self.body,
                           records=args["records"],windows=args["windows"],source_pin=args["source_pin"],
                           replies={**self.old,**self.new},expected_new_receipts=self.receipt_pin(self.new))
        with self.c.db:
            for op, stage in (("plan","plan"),("draft","draft"),(route.STAGE,"draft")):
                self.c.db.execute("INSERT INTO spend VALUES (?,?,?,?,?,?,?,?,?)", (
                    ARTICLE + "/" + op,self.c.day(),ARTICLE,stage,"new_article",None,"0.001","0","0.001"))

    def receipt_pin(self, records):
        return plan_hash([self.units.request_sha] + [digest(records[route.STAGE + t]) for t in route.SUFFIXES])

    def selected(self, **kw):
        return route.select_draft(self.c, ARTICLE, **{**self.inputs, **kw})

    def test_selects_only_complete_fingerprinted_text_and_same_five_sources(self):
        ledger = self.c.db.serialize()
        archived = dict(self.old)
        result = self.selected()
        self.assertEqual(result.text, whole())
        self.assertEqual(len(decode_evidence(result.records)), 5)
        self.assertNotEqual(result.text, PARTIAL)
        self.assertFalse(result.executable or result.publication_authorized)
        self.assertEqual(self.old, archived)
        self.assertEqual(self.c.db.serialize(), ledger)
        self.assertNotIn(route.STAGE, STEPS)
        with self.assertRaisesRegex(CoreBlocked,"unknown_routerai_operation"):
            classify(route.STAGE,"draft")

    def test_missing_receipt_tampering_source_swap_or_old_request_is_never_selected(self):
        all_replies = self.inputs["replies"]
        for missing in all_replies:
            with self.subTest(missing=missing), self.assertRaises(CoreBlocked):
                self.selected(replies={k:v for k,v in all_replies.items() if k != missing})
        cases=(dict(body=self.legacy_body),dict(body=self.body+b" "),
               dict(expected_new_receipts="0"*64),dict(expected_scope="0"*64),dict(expected_comparison="0"*64),
               dict(comparison=replace(self.units, cap_kop=1000.0)),
               dict(comparison=replace(self.units, units=float(self.units.units))),
               dict(windows=self.inputs["windows"][::-1]),
               dict(records=self.inputs["records"][::-1]),
               dict(replies={**all_replies,"draft.json":all_replies["draft.json"]+b" "}),
               dict(replies={**all_replies,"draft-length-retry.json":b"{}"}))
        for bad in cases:
            with self.subTest(keys=tuple(bad)), self.assertRaises(CoreBlocked):
                self.selected(**bad)

    def test_a_repriced_unconfirmed_or_extra_operation_never_passes(self):
        original = self.c.db.serialize()
        for statement in (
            "UPDATE spend SET actual=NULL WHERE id LIKE '%draft-source-revision-1'",
            "UPDATE spend SET stage='plan' WHERE id LIKE '%draft-source-revision-1'",
            "UPDATE spend SET main='0.002' WHERE id LIKE '%draft-source-revision-1'",
            "UPDATE spend SET reserve='0.001' WHERE id LIKE '%draft-source-revision-1'",
            "UPDATE spend SET id=id || '-length-retry' WHERE id LIKE '%draft-source-revision-1'",
        ):
            with self.c.db:
                self.c.db.execute(statement)
            with self.assertRaises(CoreBlocked):
                self.selected()
            self.c.db.deserialize(original)

    def test_an_exact_but_excessive_settlement_never_enters_qa(self):
        too_much = "10.00000000001"
        with self.c.db:
            self.c.db.execute("UPDATE spend SET main=?,actual=? WHERE id LIKE '%draft-source-revision-1'",
                              (too_much,too_much))
        packet = response(route.STAGE,preview.MODEL,self.units.request_sha,whole(),"rai-test-revision",
                          cost=too_much)
        with self.assertRaises(CoreBlocked):
            self.selected(replies={**self.old,**packet},expected_new_receipts=self.receipt_pin(packet))

    def test_another_model_reused_id_or_any_truncation_block_even_with_new_byte_pins(self):
        for model, ident, text, finish in (
            (preview.MODEL, "rai-test-partial",whole(),"stop"),
            (preview.MODEL, "rai-test-plan",whole(),"stop"),
            (preview.MODEL, "rai-test-revision",whole(),"length"),
            (preview.MODEL, "rai-test-revision","Не полный материал.","stop"),
            ("synthetic/other", "rai-test-revision",whole(),"stop"),
        ):
            package = response(route.STAGE,model,self.units.request_sha,text,ident,finish=finish)
            with self.subTest(model=model,identity=ident,finish=finish), self.assertRaises(CoreBlocked):
                self.selected(replies={**self.old,**package},expected_new_receipts=self.receipt_pin(package))

    def qa(self, selected):
        edited = whole(edit=True)
        proof = {"issues": [], "claims": [{"claim":CLAIM,"source":"S2",
                   "quote":"The Moon's gravity drives ocean tides.","verdict":"supported"}]}
        detector = {k: {"status": "completed", "data": {"score_percent": 20.0}} for k in MODEL_A}
        detector["ai_accent_detector"] = {"status":"completed","data":{"ai_accent_score":.2}}
        with length_policy("v3"), patch.object(review,"measure_text",return_value=detector), \
                patch.object(review,"grammar",return_value={"status":"completed","issues":[]}):
            quality = review.qa(edited,"science",[],decode_evidence(selected.records),
                                lambda *_: proof,lambda: 3600)
        self.assertEqual(quality["issues"], [])
        quality["source_markdown_sha256"] = digest(edited)
        text = {"text_sha256":digest(edited),"edited_from_sha256":digest(selected.text),
                "fact_issues":[],"fact_evidence":quality["facts"]["evidence"],"issues":[],"editorial_issues":[],
                "chars_without_spaces":quality["chars_without_spaces"]}
        return edited,proof,quality,text

    def qa_opts(self, selected, edited, audit, quality, text):
        v = (digest(edited),digest(json_bytes(text)), digest(json_bytes(quality)), digest(json_bytes(audit)))
        return {"expected_draft":selected.evidence_sha,"checker":review.CURRENT_FACT_CHECKER,
                "expected_review":plan_hash([selected.evidence_sha,review.CURRENT_FACT_CHECKER,*v]),
                "edited":edited,"text_review":json_bytes(text),"report":json_bytes(quality),"audit":json_bytes(audit)}

    def test_qa_will_not_relabel_the_partial_or_borrow_another_source(self):
        selected = self.selected()
        edited, proof, quality, text = self.qa(selected)
        self.assertEqual(route.verify_quality(selected,**self.qa_opts(selected,edited,proof,quality,text)),
                         digest(review.canonical(review.parse_article(edited))))
        for fault in ("wrong-base","wrong-source","no-editor","wrong-version","new-issues"):
            p,q,t = deepcopy(proof),deepcopy(quality),deepcopy(text)
            if fault == "wrong-base":
                t["edited_from_sha256"] = digest(PARTIAL)
            if fault == "wrong-source":
                p["claims"][0]["source"] = "S1"
            if fault == "no-editor":
                q["editorial"]["status"] = "unavailable"
            if fault == "wrong-version":
                q["source_markdown_sha256"] = digest(PARTIAL)
            if fault == "new-issues":
                p["issues"] = ["unsupported inference"]
            with self.subTest(fault=fault), self.assertRaises(CoreBlocked):
                route.verify_quality(selected,**self.qa_opts(selected,edited,p,q,t))

    def test_real_word_checks_need_completed_scope_and_matching_text_qa(self):
        selected = self.selected()
        edited, audit, quality, text = self.qa(selected)
        raws = [jpg(seed) for seed in range(7)]
        rows = [dict(file=f"image-{i:02d}.jpg",section=max(1,i),cover_score=1 if i==0 else .2,sha256=digest(raw),kind="photo",
                     source="Wikimedia Commons", rights_status="license_metadata_verified",
                     attribution="Fictional test source",size=len(raw),score=0.9)
                for i,raw in enumerate(raws)]
        quality.update(image_sha256=[r["sha256"] for r in rows], image_metadata_sha256=metadata_sha256(rows),
                       contact_sheet={"reviewed_set_matches":True})
        options = self.qa_opts(selected,edited,audit,quality,text)
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for row,raw in zip(rows,raws):
                (directory / row["file"]).write_bytes(raw)
            target = directory / "science-01"
            title = "Синтетический Word — тест"
            pack = package(target,title,[],quality,rows,directory,
                           {"publication_authorized":False,"status":"review_pending"})
            self.assertEqual(pack["cover"], rows[0]["file"])
            word = (target / "Статья.docx").read_bytes()
        manifest = {"schema":SCHEMA,"article":ARTICLE,"sha256":digest(word),"images":7,
                    "title_sha256":digest(title),"text_sha256":quality["text_sha256"],
                    "chars_without_spaces":quality["chars_without_spaces"],
                    "source_markdown_sha256":digest(edited),"text_qa_sha256":digest(options["text_review"]),
                    "quality_sha256":digest(options["report"]),"publication_authorized":False}
        def verify(**change):
            data = dict(manifest=manifest,word=word,rows=rows,images=raws,selection=self.inputs,**options)
            data.update(change)
            data["manifest"] = json_bytes(data["manifest"])
            return route.verify_word(self.c,selected,**data,expected_manifest=digest(data["manifest"]))
        # An output with matching hashes still cannot bypass required stages.
        with self.assertRaises(CoreBlocked):
            verify()
        for stage in STAGES[1:]:
            self.c.stage_result(ARTICLE,stage,{"status":"passed"})
        before = self.c.db.serialize()
        out = verify()
        self.assertFalse(out.executable or out.publication_authorized)
        self.assertEqual(out.sha256,digest(word))
        for fault in (dict(selection={**self.inputs,"replies":self.old}),
                      dict(manifest={**manifest,"publication_authorized":True}),
                      dict(manifest={**manifest,"source_markdown_sha256":digest(PARTIAL)}),
                      dict(manifest={**manifest,"title_sha256":"a"*64}),
                      dict(word=word[:-1]),dict(images=raws[::-1]),dict(text_review=b"{}")):
            with self.assertRaises(CoreBlocked):
                verify(**fault)
        self.assertEqual(self.c.db.serialize(),before)
        with self.c.db:
            self.c.db.execute("UPDATE spend SET actual=NULL WHERE id LIKE '%draft-source-revision-1'")
        with self.assertRaises(CoreBlocked):
            verify()
