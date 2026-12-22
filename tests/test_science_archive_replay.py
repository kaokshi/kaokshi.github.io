"""Exercise the owner's dispatch entry point; all data are synthetic, local and free."""
from contextlib import closing
from hashlib import sha256
import json
import unittest
from unittest.mock import Mock, patch

from src.editorial_routerai import MODELS
from src.editorial_zen_cloud import STATE, CloudCore, StorageUnavailable
from src.editorial_zen_core import Core, CoreBlocked
from src.editorial_zen_recovery import release_blocked_stage
from src.editorial_zen_chat_resume import SCIENCE_REVIEW_SCHEMA, preflight, process, RECEIPTS, CLAIMS
from src.editorial_science_replay import INVALID, REPAIR, ORDERED, PLAIN
from tests.test_editorial_zen_chat_resume import JOB, ID, NOW, Store, bridge, encode, request, fixture_ledger
from tests.test_editorial_zen_production_runner import runner

A = JOB + "/science/1"
PRE = "articles/" + sha256(A.encode()).hexdigest() + "/requests/"
GUARD = lambda *a: lambda *b: 0

def fixture(cover=0, ordered=None, reason="article_visual_review_rejected"):
    row = request(schema=SCIENCE_REVIEW_SCHEMA, command="retry_archived_science_visual", articles=["science/1"])
    store = Store(row)
    def save(core, step, model, passed, best):
        verdict = {"passed": passed, "best_cover_slot": best, "issues": [] if passed else ["wrong scene"]}
        raw = encode({"fingerprint": "a"*64, "answer": {"id":"rai-123", "model": model,
            "choices":[{"finish_reason":"stop","message":{"content": json.dumps(verdict)}}],
            "usage": {"cost": "0.37"}}})
        receipt = encode({"schema":"zen-core/provider-generation-v1", "operation": A+"/"+step,
                          "model":model, "fingerprint":"a"*64, "generationId":"rai-123"})
        store.data[PRE+step+".json"] = raw
        store.data[PRE+step+".generation.json"] = receipt
        core.db.execute("INSERT INTO spend VALUES(?,?,?,?,?,?,?,?,?)",(A+"/"+step,"2026-01-03",A,"qa",
                         "required_check",None,"0.37","0","0.37"))
    with closing(Core(":memory:", checkpoint=fixture_ledger()).db) as db:
        core = Core(":memory:", checkpoint=db.serialize())
        with closing(core.db):
            for stage in ("plan","draft","edit","visual_plan","images"):
                core.stage_result(A,stage,{"status":"passed"})
            core.stage_result(A,"qa",{"status":"blocked","reason":reason})
            with core.db:
                intent = json.loads(core.db.execute("SELECT intent FROM jobs WHERE id=?", (JOB,)).fetchone()[0])
                intent["lengthPolicy"] = "v1"
                core.db.execute("UPDATE jobs SET intent=? WHERE id=?", (json.dumps(intent), JOB))
                for i in range(7):
                    core.db.execute("INSERT INTO images VALUES (?,?,?)", (A,i,"{}"))
                save(core, PLAIN, MODELS["brain"], False, cover)
                if ordered is not None:
                    save(core, ORDERED, MODELS["draft"], ordered, 0)
            store.data[STATE] = core.db.serialize()
    return row, store


class ScienceResumeAdmission(unittest.TestCase):
    def plan(self, store, row):
        return preflight(store, row, "", bridge=bridge, guard_factory=GUARD)

    def test_only_unused_independent_review_is_dispatchable(self):
        row, store = fixture()
        before = dict(store.data)
        payload = self.plan(store, row)
        self.assertEqual(payload["inputs"]["release_stages"], "science/1:qa:article_visual_review_rejected")
        self.assertEqual(payload["inputs"]["resume_ledger_revision"], row["ledgerRevision"])
        self.assertEqual(store.data, before)

    def test_cave_cover_and_asteroid_saved_second_refusal_stop_without_dispatch(self):
        for config in ({"cover":3}, {"ordered":False, "reason":"article_ordered_visual_review_rejected"}):
            with self.subTest(config=config):
                row, store = fixture(**config)
                before = dict(store.data)
                dispatch=Mock()
                status = process(store, "", "", enabled=True, clock=lambda:NOW,
                                 planner=lambda s,r,k:self.plan(s,r), submit=dispatch)
                self.assertEqual(status,"blocked"); dispatch.assert_not_called()
                self.assertEqual(json.loads(store.data[RECEIPTS+ID+".json"])["reason"],REPAIR)
                self.assertNotIn(CLAIMS+ID+".json",store.data)
                self.assertTrue(all(store.data[k]==v for k,v in before.items()))

    def test_missing_receipt_wrong_operation_changed_cost_or_ambiguous_decision_block(self):
        for fault in ("receipt","operation","cost","multiple_keys","missing_paid_reply","unknown_retry"):
            with self.subTest(fault=fault):
                row,store=fixture()
                key=PRE+PLAIN+".json"; gen=PRE+PLAIN+".generation.json"
                if fault=="receipt": del store.data[gen]
                elif fault=="operation":
                    receipt=json.loads(store.data[gen]); receipt["operation"] += "other"; store.data[gen]=encode(receipt)
                elif fault=="unknown_retry": store.data[PRE+ORDERED+"-length-retry.json"] = b"{}"
                elif fault=="missing_paid_reply": del store.data[key]
                else:
                    saved=json.loads(store.data[key])
                    if fault=="cost": saved["answer"]["usage"]["cost"]="0"
                    else:
                        text=saved["answer"]["choices"][0]["message"]["content"]
                        saved["answer"]["choices"][0]["message"]["content"] = text.replace('"passed": false','"passed": true, "passed": false')
                    store.data[key]=encode(saved)
                with self.assertRaisesRegex(CoreBlocked,INVALID): self.plan(store,row)

    def test_transient_storage_error_is_not_an_editorial_refusal(self):
        row,store=fixture(); original=store.read
        def read(name):
            if name == PRE + PLAIN + ".json":
                raise StorageUnavailable("cloud_storage_rate_limited")
            return original(name)
        with patch.object(store,"read",side_effect=read):
            with self.assertRaisesRegex(StorageUnavailable,"cloud_storage_rate_limited"):
                self.plan(store,row)

    def test_ledger_disagrees_with_archived_reply(self):
        for cfg in ({"ordered":True,"reason":"article_ordered_visual_review_rejected"},
                    {"reason":"article_ordered_visual_review_rejected"},{"ordered":False}):
            row,store=fixture(**cfg)
            with self.assertRaisesRegex(CoreBlocked,INVALID): self.plan(store,row)

    def test_actual_runner_rechecks_before_ledger_mutation(self):
        from tests.test_editorial_zen_executor import Store as CloudStore
        row,bad=fixture(cover=3)
        store=CloudStore(); store.data.update(bad.data)
        saved=dict(store.data); cloud=CloudCore(store)
        with self.assertRaisesRegex(CoreBlocked,REPAIR):
            runner.chat_cinema_releases(cloud, "science/1:qa:article_visual_review_rejected",store.read(STATE)[1],
                                        JOB,"science",{A},guard=GUARD(),account=lambda *_:{"executionEnabled":True})
        self.assertEqual(store.data,saved)

    def test_direct_release_does_not_bypass_admission_or_require_other_lanes_to_use_it(self):
        row,store=fixture(cover=3)
        c=Core(":memory:",checkpoint=store.data[STATE])
        with closing(c.db):
            before=c.db.serialize()
            with self.assertRaisesRegex(CoreBlocked,INVALID): release_blocked_stage(c,A,"qa","article_visual_review_rejected",confirm=True)
            with self.assertRaisesRegex(CoreBlocked,REPAIR): release_blocked_stage(c,A,"qa","article_visual_review_rejected",confirm=True,store=store)
            self.assertEqual(c.db.serialize(),before)
