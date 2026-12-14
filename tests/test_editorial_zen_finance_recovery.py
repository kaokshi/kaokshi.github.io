import json
import unittest
from src.editorial_zen_cloud import CloudCore
from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_finance_recovery import inspect, recover, recover_bounded, recover_owner_waived
from tests.test_editorial_zen_executor import Store

NOW = 1795536000000
OP = "fixture/science/1/plan"


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.cloud = CloudCore(Store())
        self.cloud.access(lambda c: c.submit({"id": "fixture", "plan": {"items": [
            {"channel": "science", "count": 1}], "day": None, "instructions": ""}}), change=True)
        self.hold = {"id": "fixture", "operation": OP, "startedAt": NOW - 10000}
        self.events = []

    def account(self, action, *args):
        if action == "status":
            return {"schema": "zen-core/account-status-v1", "observedAt": NOW,
                    "executionEnabled": False, "production": self.hold,
                    "chat": None}
        self.events.append((action, *args))
        return {"closed": True}

    def test_missing_channel_is_not_a_confirmed_empty_reservation(self):
        from unittest.mock import Mock, patch

        snapshot = self.cloud.store.data.copy()
        for lane in ("science", "legends", "cinema"):
            for malformed in (None, [], {}, "unknown", {"other": None}):
                account = Mock(return_value={**self.account("status"), "productionLanes": malformed})
                with self.subTest(lane=lane, malformed=malformed), \
                        patch.object(self.cloud.store, "read", side_effect=AssertionError("unexpected ledger read")), \
                        self.assertRaisesRegex(CoreBlocked, "account_status_invalid"):
                    inspect(self.cloud, account, NOW, lane=lane)
                account.assert_called_once_with("status")
            account = Mock(return_value={**self.account("status"), "productionLanes": {lane: None}})
            self.assertEqual(inspect(self.cloud, account, NOW, lane=lane)["productionRecovery"], "no_hold")
        self.assertEqual(self.cloud.store.data, snapshot)
        self.assertEqual(self.events, [])

    def test_recovery_refuses_a_mixed_restore_before_writing_evidence_or_closing_a_hold(self):
        def seed(core):
            core.reserve_call(OP, "fixture/science/1", "plan", "new_article", 2)
            with core.db:
                core.db.execute("UPDATE spend SET article='fixture/science/2' WHERE id=?", (OP,))
        self.cloud.access(seed, change=True)
        before = self.cloud.store.data.copy()
        with self.assertRaisesRegex(CoreBlocked, "ledger_operation_mismatch"):
            recover_owner_waived(self.cloud, self.account, confirm=True, expected_reserve="2", now=NOW)
        self.assertEqual(self.cloud.store.data, before)
        self.assertEqual(self.events, [])

    def test_settled_receipt_must_be_in_its_own_channel_lane(self):
        def account(action, *args, **kwargs):
            if action == "status":
                return {**self.account(action), "productionLanes": {"legends": self.hold, "science": self.hold}}
            self.events.append((action, kwargs["lane"]))
        self.cloud.access(lambda c: c.reserve_call(OP, "fixture/science/1", "plan", "new_article", 2), change=True)
        self.cloud.access(lambda c: c.settle(OP, "1.25"), change=True)
        with self.assertRaisesRegex(CoreBlocked, "ledger_operation_mismatch"):
            recover(self.cloud, account, confirm=True, expected_operation=OP, now=NOW, lane="legends")
        self.assertEqual(self.events, [])
        recover(self.cloud, account, confirm=True, expected_operation=OP, now=NOW, lane="science")
        self.assertEqual(self.events, [("close", "science")])

    def test_unknown_or_missing_reservation_never_releases(self):
        self.assertEqual(inspect(self.cloud, self.account, NOW)["productionRecovery"],
                         "missing_reservation_requires_evidence")
        self.cloud.access(lambda c: c.reserve_call(OP, "fixture/science/1", "plan", "new_article", "2"), change=True)
        self.assertEqual(inspect(self.cloud, self.account, NOW)["productionRecovery"],
                         "unsettled_requires_evidence")
        with self.assertRaises(CoreBlocked):
            recover(self.cloud, self.account, confirm=True, expected_operation=OP, now=NOW)
        self.assertEqual(self.events, [])

    def test_settled_hold_requires_confirmation_and_exact_operation(self):
        self.cloud.access(lambda c: c.reserve_call(OP, "fixture/science/1", "plan", "new_article", "2"), change=True)
        self.cloud.access(lambda c: c.settle(OP, "1.25"), change=True)
        before = dict(self.cloud.store.data)
        for confirm, operation in ((False, OP), (True, "different")):
            with self.assertRaises(CoreBlocked):
                recover(self.cloud, self.account, confirm=confirm, expected_operation=operation, now=NOW)
        report = recover(self.cloud, self.account, confirm=True, expected_operation=OP, now=NOW)
        self.assertEqual(report["confirmedRub"], "1.25")
        self.assertEqual(self.events, [("close", "fixture", OP, "settled")])
        self.assertEqual(before, self.cloud.store.data)

    def test_bounded_evidence_retains_reservation_without_confirming_or_resending(self):
        article = "fixture/science/1"
        self.cloud.access(lambda c: c.reserve_call(OP, article, "plan", "new_article", "2"), change=True)
        evidence = {"schema": "zen-core/billing-upper-bound-v1", "provider": "RouterAI",
                    "requestId": OP, "providerEvidence": "synthetic provider statement",
                    "maxFinalRub": "1.80", "billingFinal": True}
        encode = lambda data: json.dumps(data).encode()
        for data in ({**evidence, "billingFinal": False}, {**evidence, "maxFinalRub": "2.01"}):
            with self.assertRaises(CoreBlocked):
                recover_bounded(self.cloud, self.account, encode(data), confirm=True, now=NOW)
        self.assertEqual(self.events, [])
        report = recover_bounded(self.cloud, self.account, encode(evidence), confirm=True, now=NOW)
        self.assertIsNone(report["confirmedRub"])
        self.assertEqual(report["reservedRub"], "2")
        self.assertEqual(self.events, [("close", "fixture", OP, "bounded_uncertain")])
        status = inspect(self.cloud, self.account, NOW)
        self.assertEqual(status["budget"]["meteredRub"], "0")
        self.assertEqual(status["budget"]["boundedUncertainRub"], "2")
        self.assertFalse(status["budget"]["unsettledRequest"])
        self.assertEqual(status["budget"]["mainRemainingRub"], "298")
        with self.assertRaisesRegex(CoreBlocked, "request_already_seen"):
            self.cloud.access(lambda c: c.reserve_call(OP, article, "plan", "new_article", "2"), change=True)
        self.cloud.access(lambda c: c.reconcile(OP, "1.25", "a" * 64), change=True)
        status = inspect(self.cloud, self.account, NOW)
        self.assertEqual(status["budget"]["meteredRub"], "1.25")
        self.assertEqual(status["budget"]["boundedUncertainRub"], "0")
        self.assertEqual(status["budget"]["mainRemainingRub"], "298.75")

    def test_owner_waiver_retains_buffer_and_never_claims_billing_finality(self):
        article = "fixture/science/1"
        self.cloud.access(lambda c: c.reserve_call(OP, article, "plan", "new_article", "2"), change=True)
        for confirm, reserve in ((False, "2"), (True, "1")):
            with self.assertRaises(CoreBlocked):
                recover_owner_waived(self.cloud, self.account, confirm=confirm,
                                     expected_reserve=reserve, now=NOW)
        self.assertEqual(self.events, [])
        result = recover_owner_waived(self.cloud, self.account, confirm=True,
                                      expected_reserve="2", now=NOW)
        self.assertEqual(result["status"], "owner_waived")
        self.assertIsNone(result["confirmedRub"])
        self.assertFalse(result["billingFinal"])
        self.assertEqual(self.events, [("close", "fixture", OP, "bounded_uncertain")])
        budget = inspect(self.cloud, self.account, NOW)["budget"]
        self.assertFalse(budget["unsettledRequest"])
        self.assertEqual(budget["boundedUncertainRub"], "2")
        self.assertEqual(budget["meteredRub"], "0")
        with self.assertRaisesRegex(CoreBlocked, "request_already_seen"):
            self.cloud.access(lambda c: c.reserve_call(OP, article, "plan", "new_article", "2"), change=True)

    def test_missing_cloud_or_stale_account_blocks(self):
        for cloud, now in ((CloudCore(Store()), NOW), (self.cloud, NOW + 60000)):
            with self.assertRaises(CoreBlocked):
                inspect(cloud, self.account, now)
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()


class ClaudyLaneRecoveryTest(unittest.TestCase):
    """The Claudy editorial lock is recovered on its own lane, never as the RouterAI hold."""
    def setUp(self):
        self.cloud = CloudCore(Store())
        self.cloud.access(lambda c: c.submit({"id": "fixture", "plan": {"items": [
            {"channel": "science", "count": 1}], "day": None, "instructions": ""}}), change=True)
        self.events = []

    def account(self, action, *args, lane=None):
        if action == "status":
            return {"schema": "zen-core/account-status-v1", "observedAt": NOW, "executionEnabled": False,
                    "production": None, "chat": None,
                    "claudyEditorial": {"id": "fixture", "operation": OP, "startedAt": NOW - 10000}}
        self.events.append((action, *args, lane))
        return {"closed": True}

    def test_lane_hold_is_inspected_and_closed_with_its_lane(self):
        self.cloud.access(lambda c: c.reserve_call(OP, "fixture/science/1", "plan", "new_article", "2"), change=True)
        self.assertEqual(inspect(self.cloud, self.account, NOW)["productionRecovery"], "no_hold")
        report = inspect(self.cloud, self.account, NOW, lane="claudy_editorial")
        self.assertEqual(report["productionRecovery"], "unsettled_requires_evidence")
        with self.assertRaises(CoreBlocked):
            recover(self.cloud, self.account, confirm=True, expected_operation=OP, now=NOW, lane="claudy_editorial")
        waived = recover_owner_waived(self.cloud, self.account, confirm=True, expected_reserve="2", now=NOW,
                                      lane="claudy_editorial")
        self.assertEqual((waived["status"], waived["confirmedRub"]), ("owner_waived", None))
        self.assertEqual(self.events, [("close", "fixture", OP, "bounded_uncertain", "claudy_editorial")])
        with self.assertRaises(CoreBlocked):
            inspect(self.cloud, self.account, NOW, lane="other")
