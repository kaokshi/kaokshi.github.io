"""Offline regression: a missing lane or ambiguous ACK is never permission to clear work."""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.editorial_zen_chat_mailbox import bridge_read, read_data, process, RECEIPTS
from src.editorial_zen_cloud import CloudCore, STATE
from src.editorial_zen_core import CoreBlocked
from tests.test_editorial_zen_executor import Store
from tests.test_editorial_zen_chat_mailbox import Store as MailStore, request, ID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
import production_runner as runner


def observed():
    return {"schema": "zen-core/account-status-v1", "observedAt": int(time.time()*1000),
            "production": None, "claudyEditorial": None, "chat": None, "executionEnabled": True,
            "productionLanes": dict.fromkeys(("cinema", "legends", "science"))}


def unsafe_rows():
    for field in observed():
        value = observed()
        del value[field]
        yield "missing_"+field, value
    for label, change in (
            ("stale", {"observedAt": int(time.time()*1000)-31000}),
            ("future", {"observedAt": int(time.time()*1000)+6000}),
            ("bool-clock", {"observedAt": True}), ("bad-schema", {"schema":"unused"}),
            ("string-enable", {"executionEnabled": "yes"}), ("empty-hold", {"production": {}}),
            ("array-chat", {"chat": []}), ("false-hold", {"production":False}),
            ("missing-lane", {"productionLanes": {"cinema":None, "science":None}}),
            ("extra-lane", {"productionLanes": {**observed()["productionLanes"],"other":None}}),
            ("placeholder-lane", {"productionLanes": {**observed()["productionLanes"],"legends":{}}})):
        yield label, {**observed(), **change}


class ReleaseTest(unittest.TestCase):
    job="agent:fixture"
    article=job+"/legends/1"
    spec="legends/1:visual_plan:account_gate_unavailable"

    def setUp(self):
        self.store=Store()
        self.cloud=CloudCore(self.store)
        def setup(c):
            c.submit({"id":self.job, "plan":{"items":[{"channel":"legends","count":1}],
                     "day": None, "instructions": "synthetic"}})
            c.apply_mode(self.job, "autonomous", 1)
            for s in ("plan","draft","edit"):
                if s == "draft":
                    c.reserve_call(self.article+"/draft",self.article,"draft","new_article","1")
                    c.settle(self.article+"/draft","0.5")
                c.stage_result(self.article,s,{"status":"passed"})
            c.stage_result(self.article,"visual_plan",{"status":"blocked","reason":"account_gate_unavailable"})
        self.cloud.access(setup,change=True)
        self.store.immutable("fixture/checkpoint",b"saved")
        self.guard=Mock(return_value=1)
        self.account=Mock(side_effect=lambda *_:observed())

    def release(self, *args):
        with patch.object(runner,"configured_guard", return_value=self.guard), patch.object(
                runner,"configured_account", return_value=self.account):
            return runner.owner_releases(self.cloud, *(args or (self.spec,self.job,"legends",{self.article})))

    def test_bad_observations_leave_ledger_and_saved_reply_byte_identical(self):
        before=dict(self.store.data)
        for label,row in unsafe_rows():
            with self.subTest(label=label):
                self.account.side_effect=None
                self.account.return_value=row
                with self.assertRaisesRegex(CoreBlocked,"account_status_invalid"):
                    self.release()
                self.assertEqual(self.store.data,before)
        self.assertTrue(all(c.args==("status",) for c in self.account.call_args_list))

    def test_busy_or_disabled_never_releases(self):
        h={"id":self.job,"operation":"fixture/private","startedAt":1}
        for change in ({"production":h}, {"chat":{"id":"fixture","startedAt":1,"status":"pending"}},
                       {"executionEnabled":False},
                       {"productionLanes":{**observed()["productionLanes"],"legends":h}}):
            with self.subTest(change=list(change)):
                before=dict(self.store.data)
                self.account.side_effect=None
                self.account.return_value={**observed(),**change}
                with self.assertRaisesRegex(CoreBlocked,"resume_control_or_hold"):
                    self.release()
                self.assertEqual(self.store.data,before)

    def test_guard_error_or_changed_revision_fails_closed(self):
        for error in (CoreBlocked("control_blocked"),None):
            with self.subTest(error=error):
                before=dict(self.store.data)
                self.guard.side_effect=error
                self.guard.return_value=9
                with self.assertRaises(CoreBlocked):
                    self.release()
                self.assertEqual(self.store.data,before)
                self.account.assert_not_called()

    def test_exact_selector_checked_before_any_writes(self):
        before=dict(self.store.data)
        for raw,chan,scope in [(self.spec,None,None),(self.spec,"legends",None),
                               (self.spec,"legends",{self.article,self.job+"/legends/2"}),
                               ("legends/1:edit:account_gate_unavailable,"+self.spec,"legends",{self.article}),
                               (self.spec+","+self.spec,"legends",{self.article})]:
            with self.subTest(raw=raw,channel=chan,scope=scope):
                with self.assertRaisesRegex(CoreBlocked,"account_release_requires_exact_scope"):
                    self.release(raw,self.job,chan,scope)
                self.assertEqual(self.store.data,before)
        self.guard.assert_not_called()

    def test_unrelated_lanes_do_not_block_and_no_spend_or_lost_checkpoints(self):
        foreign={"id":"other","operation":"other/science/1/image","startedAt":1}
        self.account.side_effect=lambda *_:{**observed(),"claudyEditorial":foreign,
                    "productionLanes":{"legends":None,"cinema":foreign,"science":foreign}}
        def billing(c): return [tuple(x) for x in c.db.execute("select * from spend")]
        before=self.cloud.access(billing)
        self.assertEqual(len(before),1)
        self.assertEqual(self.release(),[{"article":"legends/1","stage":"visual_plan",
                                         "releasedReason":"account_gate_unavailable"}])
        self.assertEqual(self.cloud.access(billing),before)
        self.assertEqual(self.store.read("fixture/checkpoint")[0],b"saved")
        self.assertEqual(self.cloud.access(lambda c:c.article_work(self.article)[1]),"visual_plan")
        self.assertEqual(self.cloud.access(lambda c:set(c.check_stage(self.article,"visual_plan"))),
                         {"plan","draft","edit"})
        self.guard.assert_called_once_with(self.job,"autonomous")
        self.account.assert_called_once_with("status")

    def test_cas_conflict_rechecks_live_lane_before_retry(self):
        before=dict(self.store.data)
        self.store.conflict=True
        self.account.side_effect=[observed(),{**observed(),"production":{"id":"x","operation":"x","startedAt":1}}]
        with self.assertRaisesRegex(CoreBlocked,"resume_control_or_hold"):
            self.release()
        self.assertEqual(self.account.call_count,2)
        self.assertEqual(self.store.data,before)

    def test_transport_timeout_never_releases(self):
        before=dict(self.store.data)
        self.account.side_effect=CoreBlocked("account_gate_unavailable")
        with self.assertRaisesRegex(CoreBlocked,"account_gate_unavailable"):
            self.release()
        self.assertEqual(self.store.data,before)


class MailboxTest(unittest.TestCase):
    def test_duplicate_lane_fields_in_raw_wire_data_never_mean_free(self):
        blob=json.dumps(observed()).replace('"legends": null', '"legends": {"hidden":1}, "legends": null')
        with patch("src.editorial_zen_chat_mailbox.bridge_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value=blob.encode()
            with self.assertRaisesRegex(CoreBlocked,"chat_bridge_invalid_json"):
                bridge_read("a"*64,"account")

    def test_missing_stale_and_malformed_account_emit_only_unavailable_receipt(self):
        for label,row in unsafe_rows():
            with self.subTest(label=label):
                now=int(time.time()*1000)
                store=MailStore(request(command="get_status",issuedAt=now,expiresAt=now+10000))
                def read(store,command,secret):
                    return read_data(store,command,secret,bridge=lambda _,route:row if route=="account"
                        else {"schema":"zen-core/queue-v1","stopped":False,"publicationAuthorized":False,"rssEnabled":False})
                self.assertEqual(process(store,"",reader=read),"unavailable")
                out=json.loads(store.data[RECEIPTS+ID+".json"])
                self.assertEqual(out["reason"],"chat_bridge_contract_invalid")
                self.assertNotIn("data",out)
