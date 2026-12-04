"""Synthetic owner-order contract tests."""
import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
from chat_order import validate, propose, read_attempt
from src.editorial_zen_core import CoreBlocked

NOW = 1796130758000
ROW = {"schema": "zen-core/chat-order-v1", "id": "00000000-0000-4000-8000-000000000001",
       "confirm": True, "issuedAt": NOW, "expiresAt": NOW + 60000,
       "channel": "legends", "count": 2, "modelRevision": 5, "modelHash": "a"*64}
PLAN = {"items": [{"channel": "legends", "count": 2}], "day": None, "instructions": "Synthetic fixture"}


class OrderTests(unittest.TestCase):
    def test_scope_and_expiry(self):
        self.assertEqual(validate(json.dumps(ROW).encode(), NOW), ROW)
        cinema = {**ROW, "channel": "cinema"}
        self.assertEqual(validate(json.dumps(cinema).encode(), NOW), cinema)
        cinema_single = {**cinema, "count": 1}
        self.assertEqual(validate(json.dumps(cinema_single).encode(), NOW), cinema_single)
        legends_single = {**ROW, "count": 1}
        self.assertEqual(validate(json.dumps(legends_single).encode(), NOW), legends_single)
        science_single = {**ROW, "channel": "science", "count": 1}
        self.assertEqual(validate(json.dumps(science_single).encode(), NOW), science_single)
        science_pair = {**ROW, "channel": "science", "count": 2}
        self.assertEqual(validate(json.dumps(science_pair).encode(), NOW), science_pair)
        for override in ({"count": 3}, {"channel": "unknown"}, {"confirm": False}, {"expiresAt": NOW-1}):
            with self.assertRaises(CoreBlocked):
                validate(json.dumps({**ROW, **override}).encode(), NOW)

    def test_only_exact_verified_proposal_applied(self):
        calls = []
        def api(path, body):
            calls.append(path)
            if path == "/api/core/jobs":
                return {"requestedMode": "autonomous", "stopped": False, "jobs": []}
            if path == "/api/core/models":
                m = {"revision": 5, "hash": ROW["modelHash"]}
                return {"requested": m, "effective": m, "pendingSync": False,
                        "publicationAuthorized": False, "rssEnabled": False}
            if path == "/api/core/agent":
                return {"enabled": True, "model": "anthropic/claude-sonnet-5.5",
                        "perCall": 15, "messages": []}
            if path == "/api/core/agent/chat":
                return {"message": {"id": ROW["id"], "status": "complete", "costVerified": True,
                                     "cost": 0.1, "proposal": None, "job": PLAN}}
            if path == "/api/core/agent/apply":
                self.assertIs(body["confirm"], True)
                return {"job": {"id": "agent:"+ROW["id"], "plan": PLAN, "publicationAuthorized": False}}
            raise AssertionError(path)
        self.assertEqual(propose(api, ROW), ("agent:"+ROW["id"], 0.1))
        self.assertEqual(calls.count("/api/core/agent/apply"), 1)
        calls.clear()
        with self.assertRaisesRegex(CoreBlocked, "proposal_not_confirmed"):
            propose(api, {**ROW, "channel": "cinema"})
        self.assertNotIn("/api/core/agent/apply", calls)
        calls.clear()
        def bad(path, body):
            result = api(path, body)
            if path == "/api/core/agent/chat":
                result["message"]["job"] = {**PLAN, "items": [{"channel": "legends", "count": 3}]}
            return result
        with self.assertRaisesRegex(CoreBlocked, "proposal_not_confirmed"):
            propose(bad, ROW)
        self.assertNotIn("/api/core/agent/apply", calls)

    def test_limit_above_owner_ceiling_never_submits(self):
        def api(path, body):
            if path == "/api/core/jobs":
                return {"requestedMode": "autonomous", "stopped": False, "jobs": []}
            if path == "/api/core/models":
                m = {"revision": 5, "hash": ROW["modelHash"]}
                return {"requested": m, "effective": m, "pendingSync": False,
                        "publicationAuthorized": False, "rssEnabled": False}
            if path == "/api/core/agent":
                return {"enabled": True, "model": "anthropic/claude-sonnet-5.5",
                        "perCall": 16, "messages": []}
            raise AssertionError("Unexpected paid request")
        with self.assertRaisesRegex(CoreBlocked, "agent_limit_mismatch"):
            propose(api, ROW)

    def test_read_only_attempt_reports_charge_and_shape_without_private_text(self):
        def api(path, body):
            self.assertEqual((path, body), ("/api/core/agent", {}))
            return {"messages": [{"id": ROW["id"], "status": "failed", "cost": 0.55,
                                  "costVerified": True, "reply": "synthetic private reply"}]}
        self.assertEqual(read_attempt(api, ROW), {"status": "failed", "costRub": 0.55,
                         "costVerified": True, "jobPresent": False, "exactPlan": False,
                         "scheduleProposalPresent": False, "applied": False})
