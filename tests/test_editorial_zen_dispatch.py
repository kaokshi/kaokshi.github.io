import json
import unittest
from unittest.mock import Mock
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

    def test_restored_intent_must_match_its_exact_row_before_selection_or_acknowledgment(self):
        self.c.policy["execution_enabled"] = True
        self.command("plan")
        key, original = self.c.db.execute("SELECT id,payload FROM stage_intents").fetchone()
        command = json.loads(original)
        other = "fixture/science/2"
        for damaged in (json.dumps(dict(command, article=other, id=f"stage:0:{other}:plan")),
                        json.dumps(dict(command, stage="draft", id=f"stage:0:{self.article}:draft")),
                        json.dumps(dict(command, modeRevision=False)), json.dumps(dict(command, createdAt="1")),
                        original.replace('"stage":', '"stage":"draft","stage":'), "null", "{"):
            with self.subTest(damaged=damaged), self.c.db:
                self.c.db.execute("UPDATE stage_intents SET payload=?", (damaged,))
                before = self.c.db.total_changes
                with self.assertRaisesRegex(CoreBlocked, "invalid_stage_intent"):
                    select_stage(self.c, self.article)
                with self.assertRaisesRegex(CoreBlocked, "invalid_stage_intent"):
                    self.c.stage_acknowledgment(self.id, key)
                forbidden = Mock(side_effect=AssertionError("unexpected command"))
                with self.assertRaisesRegex(CoreBlocked, "invalid_stage_intent"):
                    dispatch_one(Mock(access=lambda callback: callback(self.c)), self.article, None,
                                 guard=forbidden, execute=forbidden)
                forbidden.assert_not_called()
                self.assertEqual(before, self.c.db.total_changes)
        # Formatting is not part of the command. An old acknowledgement alone
        # does not approve the next stage.
        with self.c.db:
            self.c.db.execute("UPDATE stage_intents SET payload=?", (json.dumps(command, indent=2),))
        self.assertEqual(select_stage(self.c, self.article)["stage"], "plan")
        self.c.stage_result(self.article, "plan", {"status": "passed"})
        self.assertEqual(self.c.stage_acknowledgment(self.id, key),
                         {"id": key, "modeRevision": 0, "status": "recorded_only"})
        self.assertEqual(select_stage(self.c, self.article)["reason"], "owner_stage_intent_required")

    def test_invalid_restored_transition_is_not_implicit_autonomy(self):
        self.c.policy["execution_enabled"] = True
        for mode, revision in (("unknown", 1), ("autonomous", 0), ("autonomous", 1.5), ("autonomous", 2**53)):
            with self.subTest(mode=mode, revision=revision), self.c.db:
                self.c.db.execute("INSERT OR REPLACE INTO job_modes VALUES (?,?,?)", (self.id, mode, revision))
                with self.assertRaisesRegex(CoreBlocked, "invalid_(execution_mode|mode_transition)"):
                    select_stage(self.c, self.article)

    def test_change_between_selection_and_confirmation_prevents_approval_and_execution(self):
        self.c.policy["execution_enabled"] = True
        self.c.apply_mode(self.id, "semi_autonomous", 1)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            self.c.stage_result(self.article, stage, {"status": "passed"})
        self.command("images", "semi_autonomous", 1)

        def access(callback, *, change=False):
            if change:
                with self.c.db:
                    self.c.db.execute("UPDATE stage_intents SET payload='{}'")
            return callback(self.c)

        execute = Mock(side_effect=AssertionError("unexpected execution"))
        with self.assertRaisesRegex(CoreBlocked, "invalid_stage_intent"):
            dispatch_one(Mock(access=access), self.article, None, guard=lambda *_: 1, execute=execute)
        execute.assert_not_called()
        self.assertEqual(self.c.db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], 0)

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
