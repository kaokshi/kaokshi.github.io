"""Offline contract tests: remote pause and invalid observations prevent model dispatch."""
import json
import unittest
from unittest.mock import Mock, patch
from src.editorial_zen_transport import bridge_opener, NoRedirect, USER_AGENT
from src.editorial_zen_control import configured_account, validate_control, control_guard
from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_executor import execute
from tests.test_editorial_zen_executor import Store
from src.editorial_zen_cloud import CloudCore


class ControlTest(unittest.TestCase):
    def test_control_observation_never_implicitly_authorizes_execution(self):
        now = 1795536000000
        row = {"schema": "zen-core/control-v1", "jobId": "fixture", "observedAt": now,
               "version": 2, "modeRevision": 2, "mode": "autonomous", "jobMode": "autonomous", "stopped": False,
               "controlClear": True, "reason": None, "executionEnabled": False,
               "publicationAuthorized": False, "rssEnabled": False}
        self.assertEqual(validate_control(row, "fixture", "autonomous", now=now, require_execution=False), 2)
        with self.assertRaisesRegex(CoreBlocked, "execution_disabled"):
            validate_control(row, "fixture", "autonomous", now=now)
        for change in ({"stopped": True}, {"controlClear": False}, {"reason": "job_cancelled"},
                       {"observedAt": now - 31000}, {"jobMode": "manual"}, {"mode": "manual"},
                       {"rssEnabled": True}, {"publicationAuthorized": True}, {"jobId": "other"}):
            with self.assertRaises(CoreBlocked):
                validate_control({**row, **change}, "fixture", "autonomous", now=now, require_execution=False)

    def test_duplicate_fields_do_not_clear_control_or_confirm_an_account_operation(self):
        now = 1795536000000
        row = {"schema": "zen-core/control-v1", "jobId": "fixture", "observedAt": now,
               "version": 2, "modeRevision": 2, "mode": "manual", "jobMode": "manual", "stopped": False,
               "controlClear": True, "reason": None, "executionEnabled": True,
               "publicationAuthorized": False, "rssEnabled": False}
        url, token = "https://example.invalid/internal/zen-core/control", "a" * 64
        with patch("src.editorial_zen_control.bridge_opener") as opener, \
                patch("src.editorial_zen_control.time.time", return_value=now / 1000), \
                patch.dict("os.environ", {"ZEN_CORE_CONTROL_ENDPOINT": url, "ZEN_CORE_INTAKE_SECRET": token},
                           clear=True):
            read = opener.return_value.open.return_value.__enter__.return_value.read
            check = control_guard(url, token)
            read.return_value = json.dumps(row).replace('"stopped":', '"stopped":true,"stopped":').encode()
            with self.assertRaisesRegex(CoreBlocked, "control_unavailable"):
                check("fixture", "manual")
            read.return_value = json.dumps(row).encode()
            self.assertEqual(check("fixture", "manual"), 2)

            account = configured_account()
            for action, raw in (("claim", b'{"claimed":false,"claimed":true}'),
                                ("close", b'{"closed":false,"closed":true}'),
                                ("status", b'{"schema":"zen-core/account-status-v1","executionEnabled":false,'
                                           b'"productionLanes":{"science":{},"science":null}}')):
                read.return_value = raw
                with self.subTest(action=action), self.assertRaisesRegex(CoreBlocked, "account_gate_unavailable"):
                    account(action, "fixture", "fixture/science/1/plan")
            read.return_value = b'{"schema":"zen-core/account-v1","claimed":true}'
            self.assertIs(account("claim", "fixture", "fixture/science/1/plan")["claimed"], True)
            read.return_value = b'{"closed":true,"replay":true}'
            self.assertIs(account("close", "fixture", "fixture/science/1/plan", "settled")["closed"], True)

    def test_uncertain_claim_keeps_reservation_without_dispatch_or_retry(self):
        from src.editorial_zen_executor import MeteredRouter, MODELS, Session

        cloud = CloudCore(Store())
        cloud.access(lambda c: c.submit({"id": "fixture", "mode": "autonomous", "plan": {
            "items": [{"channel": "science", "count": 1}], "day": None, "instructions": ""}}), change=True)
        url = "https://example.invalid/internal/zen-core/control"
        with patch("src.editorial_zen_control.bridge_opener") as opener, \
                patch.dict("os.environ", {"ZEN_CORE_CONTROL_ENDPOINT": url, "ZEN_CORE_INTAKE_SECRET": "a" * 64},
                           clear=True):
            read = opener.return_value.open.return_value.__enter__.return_value.read
            read.return_value = b'{"claimed":false,"claimed":true}'
            account = configured_account()
            for reason in ("account_gate_unavailable", "request_already_seen"):
                session = Session(cloud, "fixture/science/1", account=account)
                transport = Mock(return_value={"data": [{"id": name} for name in set(MODELS.values())]})
                router = MeteredRouter(session, "fixture", transport=transport, balance=lambda _: 100, use_seedream=False)
                transport.reset_mock()
                with self.assertRaisesRegex(CoreBlocked, reason):
                    router.request("science", "plan", "brain", "/chat/completions", {"prompt": "fixture"}, 2)
                transport.assert_not_called()
            read.assert_called_once()
        self.assertEqual(cloud.access(lambda c: [r[0] for r in c.db.execute("SELECT actual FROM spend")]), [None])

    def test_executor_stops_before_even_reading_catalog(self):
        cloud = CloudCore(Store())
        cloud.access(lambda c: c.submit({"id": "fixture", "mode": "autonomous", "plan": {
            "items": [{"channel": "science", "count": 1}], "day": None, "instructions": ""}}), change=True)
        def guard(*_):
            raise CoreBlocked("control_blocked")
        def unexpected(*_, **__):
            self.fail("provider contacted despite blocked control")
        with self.assertRaisesRegex(CoreBlocked, "control_blocked"):
            execute(cloud, "fixture/science/1", "fixture", guard=guard, transport=unexpected)

    def test_transport_identifies_executor_and_blocks_redirects(self):
        opener = bridge_opener()
        self.assertEqual(opener.addheaders, [("User-Agent", USER_AGENT)])
        self.assertEqual(USER_AGENT, "ZEN-Control-Executor/1.0")
        self.assertTrue(any(isinstance(h, NoRedirect) for h in opener.handlers))
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.invalid"))

    def test_invalid_endpoint_is_rejected(self):
        for endpoint in ("http://host/internal/zen-core/control", "https://host/other", "https://host/internal/zen-core/control?x=1"):
            with self.assertRaises(CoreBlocked):
                control_guard(endpoint, "a" * 64)


if __name__ == "__main__":
    unittest.main()
