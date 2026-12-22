"""Private transport only: a real multi-lane status shape and deterministic CAS contention."""
from contextlib import contextmanager
import io
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from src.editorial_zen_cloud import CloudCore, Conflict, StorageUnavailable, STATE
from src.editorial_zen_control import configured_account
from src.editorial_zen_core import CoreBlocked
from tests.test_editorial_zen_executor import Store

class TransportContentionTest(TestCase):
    def account(self, payload):
        raw=json.dumps(payload, separators=(",",":")).encode()
        @contextmanager
        def respond(*_args,**_kwargs):
            yield io.BytesIO(raw)
        opener=Mock();opener.open.side_effect=respond
        with patch.dict("os.environ",{"ZEN_CORE_CONTROL_ENDPOINT":"https://worker.invalid/internal/zen-core/control","ZEN_CORE_INTAKE_SECRET":"1"*64}), patch("src.editorial_zen_control.bridge_opener",return_value=opener):
            return configured_account(),opener,len(raw)

    def test_account_status_accepts_real_worker_shape_with_parallel_lanes_only(self):
        # Each operation is within account.mjs' 180-char cap; only short-lived
        # transport bounds are under test. No invented aggregate permission.
        stamp=1797953401000
        def lock(channel):
            job="agent:00000000-0000-4000-8000-000000000001"
            return {"id":job,"operation":job+"/"+channel+"/1/image-07-attempt-4-revised-brief-check-length-retry","startedAt":stamp}
        row={"schema":"zen-core/account-status-v1","observedAt":stamp,"production":None,
             "productionLanes":{c:lock(c) for c in ("cinema","legends","science")},
             "claudyEditorial":lock("science"),"chat":{"id":"a"*36,"startedAt":stamp,"status":"uncertain"},
             "executionEnabled":True}
        a,opener,n=self.account(row);self.assertGreater(n,1024);self.assertLess(n,4096)
        self.assertEqual(a("status"),row);opener.open.assert_called_once()

    def test_status_oversize_or_bad_schema_and_oversize_mutating_ack_stay_closed(self):
        for action,payload in [("status",{"schema":"zen-core/account-status-v1","executionEnabled":True,"note":"x"*4100}),
                               ("status",{"schema":"bad","executionEnabled":True,"note":"x"*1100}),
                               ("claim",{"claimed":True,"x":"0"*1100}),("close",{"closed":True,"x":"0"*1100})]:
            with self.subTest(action=action):
                a,opener,_=self.account(payload)
                with self.assertRaises(CoreBlocked):a(action)
                opener.open.assert_called_once()

    def test_colliding_lane_yields_before_reread_and_uses_latest_ledger(self):
        s=Store();cloud=CloudCore(s);reads=[];backoff=[]
        write=s.write
        def contended(path,raw,previous):
            if not backoff:raise Conflict("cloud_compare_and_swap_conflict")
            return write(path,raw,previous)
        def submit(c):
            reads.append(c.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
            return c.submit({"id":"ours","plan":{"items":[{"channel":"science","count":1}],"day":None,"instructions":""}})
        with patch.object(s,"write",side_effect=contended):
            def wait(n):
                self.assertGreater(n,0);backoff.append(n)
                # The competing lane commits while ours yields.
                CloudCore(s).access(lambda c:c.submit({"id":"theirs","plan":{"items":[{"channel":"legends","count":1}],"day":None,"instructions":""}}),change=True)
            with patch("src.editorial_zen_cloud.time.sleep",side_effect=wait):
                self.assertEqual(cloud.access(submit,change=True),"ours")
        self.assertEqual(reads,[0,1]);self.assertEqual(len(backoff),1)
        self.assertEqual(cloud.access(lambda c:c.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]),2)

    def test_five_conflicts_stop_and_ambiguous_write_never_retried(self):
        s=Store(); c=CloudCore(s)
        def edit(db):return db.submit({"id":"ours","plan":{"items":[{"channel":"science","count":1}],"day":None,"instructions":""}})
        for exc,calls,waits in [(Conflict("cloud_compare_and_swap_conflict"),5,4),
                                (StorageUnavailable("cloud_storage_unavailable"),1,0)]:
            with self.subTest(exc=type(exc).__name__),patch.object(s,"write",side_effect=exc) as w,patch("src.editorial_zen_cloud.time.sleep") as delay:
                with self.assertRaises(CoreBlocked):c.access(edit,change=True)
                self.assertEqual(w.call_count,calls);self.assertEqual(delay.call_count,waits)
                self.assertLessEqual(sum(a.args[0] for a in delay.call_args_list),1.875)
                self.assertIsNone(s.read(STATE)[0])
