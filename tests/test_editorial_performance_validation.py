import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
from performance_validation import ORDER, PROFILE_REQUEST, REQUEST, prepare
from src.editorial_memory import json_bytes
from src.editorial_routerai import SUNBURST
from src.editorial_zen_core import CoreBlocked


class Store:
    def __init__(self):
        self.data = {}

    def read(self, name):
        return self.data.get(name), None

    def write(self, name, raw, previous):
        if name in self.data:
            raise AssertionError("overwrite")
        self.data[name] = raw


class ProfileValidationTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.views = {
            "get_status": {"privateExecutionConfigured": True, "stopped": False, "productionHold": False,
                           "claudyHold": False, "chatHold": False, "laneHolds": {}},
            "get_budget": {"budget": {"unsettledRequest": False, "overrun": False,
                                     "rollingOverrun": False, "mainDailyRub": "500",
                                     "rollingCapRub": "15000", "mainRemainingRub": "300"}},
            "get_models": {"policyMatches": True, "catalogueVerified": True,
                           "target": {"images": SUNBURST},
                           "requested": {"models": {"revision": 8, "hash": "a" * 64}}},
        }

    def prepare(self):
        prepare(self.store, "fixture", clock=lambda: 1000,
                reader=lambda store, command, secret: self.views[command])

    def test_exact_one_order_and_no_retry(self):
        self.prepare()
        row = json.loads(self.store.data[PROFILE_REQUEST])
        self.assertEqual((row["id"], row["channel"], row["count"]), (ORDER, "legends", 1))
        self.assertEqual(row["modelRevision"], 8)
        self.assertEqual(row["expiresAt"] - row["issuedAt"], 3600000)
        with self.assertRaisesRegex(CoreBlocked, "profile_order_already_attempted"):
            self.prepare()

    def test_unsettled_budget_and_shared_mailbox_block(self):
        self.views["get_budget"]["budget"]["unsettledRequest"] = True
        with self.assertRaisesRegex(CoreBlocked, "profile_budget_blocked"):
            self.prepare()
        self.assertEqual(self.store.data, {})
        self.store.data[REQUEST] = json_bytes({"id": "1" * 36})
        with self.assertRaisesRegex(CoreBlocked, "profile_shared_mailbox_pending"):
            self.prepare()
        self.assertNotIn(PROFILE_REQUEST, self.store.data)

    def test_model_and_budget_cap_block(self):
        self.views["get_budget"]["budget"]["mainDailyRub"] = "501"
        with self.assertRaisesRegex(CoreBlocked, "profile_budget_blocked"):
            self.prepare()
        self.views["get_budget"]["budget"]["mainDailyRub"] = "500"
        self.views["get_models"]["target"]["images"] = "other"
        with self.assertRaisesRegex(CoreBlocked, "profile_models_not_verified"):
            self.prepare()
        self.assertEqual(self.store.data, {})
