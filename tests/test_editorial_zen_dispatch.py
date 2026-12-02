import unittest
from src.editorial_zen_core import Core, CoreBlocked
from src.editorial_zen_dispatch import select_stage, dispatch_one
from src.editorial_zen_recovery import release_blocked_stage
from src.editorial_zen_cloud import CloudCore
from tests.test_editorial_zen_executor import Store

class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.c = Core(":memory:")
        self.id = "fixture"
        self.article = "fixture/science/1"
        self.c.submit({"id":self.id,"mode":"manual","plan":{"items":[{"channel":"science","count":1}],"day":None,"instructions":""}})
    def tearDown(self):
        self.c.db.close()
    def command(self, stage, mode="manual", revision=0):
        self.c.accept_stage_intent(self.id,{"id":f"stage:{revision}:{self.article}:{stage}","article":self.article,"stage":stage,"mode":mode,"modeRevision":revision,"createdAt":1})
    def test_live_config_never_invokes_executor(self):
        cloud=CloudCore(Store())
        cloud.access(lambda c:c.submit({"id":self.id,"plan":{"items":[{"channel":"science","count":1}],"day":None,"instructions":""}}),change=True)
        def forbidden(*a,**kw):
            self.fail("unexpected execution")
        self.assertEqual(dispatch_one(cloud,self.article,None,guard=forbidden,execute=forbidden)["reason"],"execution_disabled")
    def test_manual_and_recovery_gate(self):
        self.c.policy["execution_enabled"]=True
        self.assertEqual(select_stage(self.c,self.article)["reason"],"owner_stage_intent_required")
        self.command("plan")
        self.assertEqual(select_stage(self.c,self.article)["stage"],"plan")
        self.c.stage_result(self.article,"plan",{"status":"passed"})
        self.assertEqual(select_stage(self.c,self.article)["reason"],"owner_stage_intent_required")
        self.command("draft")
        self.c.stage_result(self.article,"draft",{"status":"blocked","reason":"uncertain"})
        self.assertEqual(select_stage(self.c,self.article)["reason"],"recovery_review_required")
    def test_released_budget_block_returns_the_same_stage(self):
        self.c.policy["execution_enabled"]=True
        self.command("plan")
        self.c.stage_result(self.article,"plan",{"status":"passed"})
        self.command("draft")
        self.c.stage_result(self.article,"draft",{"status":"blocked","reason":"daily_budget_exhausted"})
        self.assertEqual(select_stage(self.c,self.article)["reason"],"recovery_review_required")
        release_blocked_stage(self.c,self.article,"draft","daily_budget_exhausted",confirm=True)
        self.assertEqual(select_stage(self.c,self.article)["stage"],"draft")
        self.assertEqual(select_stage(self.c,self.article)["modeRevision"],0)
    def test_mode_transition_requires_new_boundary_command(self):
        self.c.policy["execution_enabled"]=True
        self.command("plan")
        self.c.apply_mode(self.id,"semi_autonomous",1)
        for stage in ("plan","draft","edit","visual_plan"):
            self.assertEqual(select_stage(self.c,self.article)["stage"],stage)
            self.c.stage_result(self.article,stage,{"status":"passed"})
        self.assertEqual(select_stage(self.c,self.article)["reason"],"owner_stage_intent_required")
        self.command("images","semi_autonomous",1)
        self.assertTrue(select_stage(self.c,self.article)["approvalRequired"])
        self.c.apply_mode(self.id,"autonomous",2)
        self.assertFalse(select_stage(self.c,self.article)["approvalRequired"])
        self.c.apply_mode(self.id,"manual",3)
        self.assertEqual(select_stage(self.c,self.article)["reason"],"owner_stage_intent_required")

class CinemaAutonomousRecoveryTest(unittest.TestCase):
    def test_duplicate_replay_once_with_saved_slots_and_financial_guards(self):
        import json
        from src.editorial_zen_recovery import claim_retry, COOLDOWN_MS

        c = Core(":memory:")
        self.addCleanup(c.db.close)
        c.policy["execution_enabled"] = True
        job, article = "cinema-fixture", "cinema-fixture/cinema/1"
        c.submit({"id": job, "mode": "autonomous", "plan": {
            "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": ""}})
        for stage in ("plan", "draft", "edit", "visual_plan"):
            c.stage_result(article, stage, {"status": "passed"})
        reason = "image_duplicate"
        c.stage_result(article, "images", {"status": "blocked", "reason": reason})
        now = json.loads(c.check_stage(article, "images")["images"])["blockedAt"] + COOLDOWN_MS
        self.assertEqual(select_stage(c, article, now=now)["status"], "blocked")
        with c.db:
            c.db.execute("INSERT INTO images VALUES (?,?,?)", (article, 2, "{}"))
        self.assertEqual(select_stage(c, article, now=now-1)["status"], "blocked")
        self.assertEqual(select_stage(c, article, now=now)["retryReason"], reason)
        c.apply_mode(job, "manual", 1)
        self.assertEqual(select_stage(c, article, now=now)["status"], "blocked")
        c.apply_mode(job, "autonomous", 2)
        c.reserve_call(article + "/fixture", article, "images", "required_check", 1)
        self.assertEqual(select_stage(c, article, now=now)["reason"], "financial_reconciliation_required")
        c.settle(article + "/fixture", 1)
        claim_retry(c, article, "images", 2, reason, now)
        clone = Core(":memory:", checkpoint=c.db.serialize())
        self.addCleanup(clone.db.close)
        clone.policy["execution_enabled"] = True
        self.assertEqual(select_stage(clone, article, now=now+2*COOLDOWN_MS)["status"], "blocked")
        self.assertEqual(clone.budget(clone.day())["meteredRub"], "1")
        self.assertEqual([row[0] for row in clone.db.execute(
            "SELECT slot FROM images WHERE article=?", (article,))], [2])
        self.assertEqual(json.loads(clone.check_stage(article, "images")["images"])["status"], "blocked")
