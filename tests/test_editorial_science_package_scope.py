"""Exercise the proposed package-only seam, never a worker or dispatch path."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from src.editorial_memory import digest
from src.editorial_routerai_receipts import decode_evidence
from src.editorial_routerai_two_articles import chat_payload, json_bytes
from src.editorial_science_package_scope import SciencePackageScope
from src.editorial_zen_cloud import blob_sha
from src.editorial_zen_core import STAGES, CoreBlocked
from src.editorial_zen_executor import MeteredRouter, Session, _required_replies, classify
from tests.test_editorial_zen_executor import Store
from src.editorial_zen_pair_guard import STEPS
from tests.test_editorial_science_draft_revision_review import ARTICLE, RevisionTrace as Fixture
from tests.test_editorial_science_draft_revision_review import response
from src.editorial_science_draft_revision_review import STAGE


class FrozenView:
    def __init__(self, core, records):
        self.core = core
        self.store = Store()
        self.prefix = "articles/" + digest(ARTICLE) + "/"
        self.store.data = {self.prefix + k: v for k,v in records.items()}

    def access(self, fn, *, expected_revision=None, change=False):
        before = self.core.db.serialize()
        assert not change
        if expected_revision is not None and expected_revision != blob_sha(before):
            raise CoreBlocked("resume_ledger_changed")
        try:
            return fn(self.core)
        finally:
            assert self.core.db.serialize() == before


class ScienceScopedPackageTest(TestCase):
    def setUp(self):
        f = Fixture("test_selects_only_complete_fingerprinted_text_and_same_five_sources")
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f = f
        c = self.c = f.c
        chosen = f.selected()
        edited, audit, quality, text = f.qa(chosen)
        quality["contact_sheet"] = {"reviewed_set_matches":True}
        q = f.qa_opts(chosen, edited, audit, quality, text)
        plan = c.article_work(ARTICLE)[0]
        models = plan["editorialSettings"]["models"]["value"]
        files = {"requests/" + k: v for k,v in f.inputs["replies"].items()}
        for operation, stage, why, role, slot in [
            ("edit", "edit", "required_correction", "edit", None),
            ("editorial_and_image_plan", "visual_plan", "required_check", "visual_plan", None),
            ("article_visual_review", "qa", "required_check", "visual_plan", None),
            ("image-00-attempt-1-qas", "images", "required_check", "visual_plan", None),
        ]:
            packet = response(operation,models[role],digest("offline "+operation),"Synthetic","rai-fixture-"+operation)
            files.update({"requests/" + k: v for k,v in packet.items()})
            with c.db:
                c.db.execute("INSERT INTO spend VALUES (?,?,?,?,?,?,?,?,?)", (
                    ARTICLE + "/" + operation,c.day(),ARTICLE,stage,why,slot,"0.001","0","0.001"))
        for stage in STAGES[1:-1]:
            c.stage_result(ARTICLE,stage,{"status":"passed"})
        self.assertEqual(c.article_work(ARTICLE)[1],"package")
        text_sha,quality_sha,audit_sha = map(digest, (q["text_review"], q["report"], q["audit"]))
        files.update({"inputs/editorial-selection.json":json_bytes({"attempt":0,"text_sha256":digest(edited),
                                                                   "audit_sha256":audit_sha}),
                      "science/deepseek-edited.md":edited.encode(),"science/qwen-visual-plan.json":q["audit"],
                      "reports/" + text_sha + "/science/text-qa.json":q["text_review"],
                      "quality/" + quality_sha + ".json":q["report"]})
        self.scope = SciencePackageScope(blob_sha(c.db.serialize()),
                                         {k:v for k,v in f.inputs.items() if k != "replies"},
                                         chosen.evidence_sha,q["checker"],q["expected_review"],
                                         "science/deepseek-edited.md",digest(files["inputs/editorial-selection.json"]),
                                         audit_sha,text_sha,quality_sha)
        with c.db:
            c.db.executemany("INSERT INTO images VALUES (?, ?, ?)", [(ARTICLE, i, "{}") for i in range(7)])
        # Pin the exact state after all synthetic checkpoints are registered.
        self.scope = replace(self.scope, ledger=blob_sha(c.db.serialize()))
        self.session = Session(FrozenView(c, files), ARTICLE, target="package")
        self.session.package_requests = frozenset(self.session._request_inventory())
        self.store = self.session.core.store.data
        self.router = MeteredRouter.__new__(MeteredRouter)
        self.router.session = self.session
        self.router.models = {**models,"brain":models["plan"]}
        self.router.reasoning = {"draft":"low"}
        self.router.providers = {}
        self.router.package_only = True
        self.router.image_batch = None
        self.router.report = {"calls":[]}
        self.forbidden = Mock(side_effect=AssertionError("not a payer"))
        self.router.transport = self.router.balance = self.session.account_call = self.forbidden

    def tearDown(self):
        self.forbidden.assert_not_called()

    def test_only_the_explicit_scope_counts_both_draft_receipts(self):
        before = dict(self.store),self.c.db.serialize()
        with self.assertRaisesRegex(CoreBlocked,"package_receipt_invalid"):
            self.router._package_receipts()
        original = self.session._science_revision_bytes
        count = {}
        def read_once(path):
            count[path] = count.get(path,0)+1
            return original(path)
        self.session._science_revision_bytes = read_once
        proofs = self.router._package_receipts(science_review=self.scope)
        for step in ("plan","draft",STAGE):
            self.assertEqual(count["requests/"+step+".generation.json"],2)
        self.assertEqual(proofs["draft"],digest(self.f.old["draft.json"]))
        self.assertEqual(proofs[STAGE],digest(self.f.new[STAGE+".json"]))
        self.assertEqual(before,(self.store,self.c.db.serialize()))
        self.assertNotIn(STAGE,STEPS)
        self.assertIsNone(_required_replies("requests/"+STAGE+".json"))
        with self.assertRaisesRegex(CoreBlocked,"unknown_routerai_operation"):
            classify(STAGE,"draft")
        with self.assertRaisesRegex(CoreBlocked,"unknown_routerai_operation"):
            self.router.request("science",STAGE,"draft","/chat/completions",
                                chat_payload("no transport",7200,"low"),0)

    def test_history_does_not_replace_the_selected_revision(self):
        with self.c.db:
            self.c.db.execute("DELETE FROM spend WHERE id LIKE '%draft-source-revision-1'")
        for leaf in (STAGE+".json",STAGE+".generation.json"):
            del self.store[self.session.prefix+"requests/"+leaf]
        self.session.package_requests = frozenset(self.session._request_inventory())
        proofs = self.router._package_receipts()
        self.assertNotIn(STAGE,proofs)
        self.router.package_proofs = proofs
        old_prompt = decode_evidence(self.f.legacy_body)["body"]["messages"][1]["content"]
        with self.assertRaisesRegex(CoreBlocked,"package_required_reply_missing"):
            self.router.chat("science","draft","draft",old_prompt,3600)
        self.assertEqual(self.router.report["calls"][0]["replayed"], True)

    def test_lost_stale_or_altered_artifacts_are_never_silently_ignored(self):
        names = ["requests/plan.json","requests/draft.generation.json","requests/"+STAGE+".json",
                 "requests/"+STAGE+".generation.json","science/deepseek-edited.md",
                 "science/qwen-visual-plan.json","inputs/editorial-selection.json",
                 "quality/"+self.scope.quality_sha+".json"]
        for path in names:
            key=self.session.prefix+path
            before=self.store[key]
            for change in (None,b"{}",before+b" "):
                with self.subTest(path=path,missing=change is None):
                    if change is None:
                        self.store.pop(key, None)
                    else:
                        self.store[key]=change
                    with self.assertRaises(CoreBlocked):
                        self.router._package_receipts(science_review=self.scope)
            self.store[key]=before
        wrong = replace(self.scope, ledger="0"*40)
        with self.assertRaisesRegex(CoreBlocked,"resume_ledger_changed"):
            self.router._package_receipts(science_review=wrong)
        before=self.c.db.serialize()
        with self.c.db:
            self.c.db.execute("UPDATE spend SET actual=NULL WHERE id LIKE '%draft-source-revision-1'")
        changed = replace(self.scope, ledger=blob_sha(self.c.db.serialize()))
        with self.assertRaises(CoreBlocked):
            self.router._package_receipts(science_review=changed)
        self.c.db.deserialize(before)

    def test_lost_ack_between_snapshot_and_standard_receipt_check_refuses_output(self):
        target = "requests/" + STAGE + ".generation.json"
        read = self.session._science_revision_bytes
        count = 0
        def change_on_second_read(path):
            nonlocal count
            raw = read(path)
            if path == target:
                count += 1
                if count > 1:
                    return raw + b" "
            return raw
        self.session._science_revision_bytes = change_on_second_read
        with self.assertRaisesRegex(CoreBlocked,"science_package_scope_unverified"):
            self.router._package_receipts(science_review=self.scope)
        self.assertEqual(count, 2)

    def test_first_draft_read_keeps_the_old_stop_and_does_not_read_from_cache(self):
        f = Fixture("test_selects_only_complete_fingerprinted_text_and_same_five_sources")
        f.setUp()
        self.addCleanup(f.doCleanups)
        options = dict(f.inputs)
        input_files = {"requests/" + k: v for k,v in options.pop("replies").items()}
        expected = f.c.db.serialize()
        session = Session(FrozenView(f.c,input_files), ARTICLE, target="draft")
        original = session.read("requests/draft.json")
        self.assertIn(b"length", original)
        result,_ = session.read_scoped_science_draft(selection=options,ledger=blob_sha(expected))
        self.assertFalse(result.executable or result.publication_authorized)
        self.assertEqual(len(decode_evidence(result.records)), 5)
        self.assertEqual(f.c.article_work(ARTICLE)[1],"draft")
        self.assertEqual(expected, f.c.db.serialize())
        self.assertNotEqual(decode_evidence(original)["answer"]["choices"][0]["message"]["content"],result.text)
        self.assertEqual(result.text, f.selected().text)
        session.core.store.data.pop(session.prefix + "requests/draft.json")
        self.assertEqual(session.read("requests/draft.json"),original)
        with self.assertRaises(CoreBlocked):
            session.read_scoped_science_draft(selection=options,ledger=blob_sha(expected))
        with self.assertRaises(CoreBlocked):
            session._science_revision_bytes("requests/edit.json")

    def test_cannot_freeze_new_history_without_actual_source_and_qa_pin(self):
        for adjusted in (replace(self.scope,science_pin="0"*64),
                         replace(self.scope,expected_review="0"*64),
                         replace(self.scope,edited_path="science/deepseek-audit-correction-2.md"),
                         replace(self.scope,selection={**self.scope.selection,"replies":self.f.inputs["replies"]})):
            with self.assertRaises(CoreBlocked):
                self.router._package_receipts(science_review=adjusted)
        for channel in ("cinema","legends"):
            self.session.channel=channel
            with self.assertRaises(CoreBlocked):
                self.router._package_receipts(science_review=self.scope)
        self.session.channel="science"
        extra="requests/"+STAGE+"-length-retry.json"
        self.session.package_requests=self.session.package_requests|{extra}
        with self.assertRaises(CoreBlocked):
            self.router._package_receipts(science_review=self.scope)
