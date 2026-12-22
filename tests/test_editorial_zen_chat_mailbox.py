import json
import hashlib
from time import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from src.editorial_zen_chat_mailbox import REQUEST, RECEIPTS, encode, process, validate, read_data, jobs_projection, bridge_read
from src.editorial_zen_core import CoreBlocked, settings_canonical
from src.editorial_zen_chat_mailbox import model_readiness

# Synthetic fixtures only, no production data, provider calls or network.
NOW = 1796050000000
ID = "00000000-0000-4000-8000-000000000001"
def request(**changes):
    return {"schema": "zen-core/chat-request-v1", "id": ID, "command": "get_jobs",
            "issuedAt": NOW, "expiresAt": NOW + 60000, **changes}


class Store:
    def __init__(self, value=None):
        self.data = {} if value is None else {REQUEST: encode(value)}
        self.writes = []

    def read(self, path):
        return self.data.get(path), "fixture-revision"

    def immutable(self, path, data):
        if path in self.data:
            raise AssertionError("receipt overwritten")
        self.data[path] = data
        self.writes.append(path)


class MailboxTest(unittest.TestCase):
    def test_strict_commands(self):
        for command in ["start", "resume", "stop", "publish", "shell", "../ledger.sqlite", {}]:
            with self.assertRaises(CoreBlocked):
                validate(encode(request(command=command)))
        for changes in [{"args": {}}, {"id": "../escape"}, {"expiresAt": NOW + 3600001}, {"issuedAt": True}]:
            with self.assertRaises(CoreBlocked):
                validate(encode(request(**changes)))

    def test_idle_and_replay(self):
        self.assertEqual(process(Store(), "", clock=lambda: NOW), "idle")
        s = Store(request())
        calls = []
        def reader(store, command, secret):
            calls.append(command)
            return {"fixture": True}
        self.assertEqual(process(s, "", clock=lambda: NOW, reader=reader), "ok")
        self.assertEqual(process(s, "", clock=lambda: NOW, reader=reader), "already_recorded")
        self.assertEqual(calls, ["get_jobs"])
        self.assertEqual(s.writes, [RECEIPTS + ID + ".json"])
        self.assertEqual(json.loads(s.data[s.writes[0]])["scope"], "read_only")
        s.data[REQUEST] = encode(request(command="get_status"))
        with self.assertRaises(CoreBlocked):
            process(s, "", clock=lambda: NOW, reader=reader)

    def test_expired_and_unavailable(self):
        def blocked(*args):
            raise RuntimeError("PRIVATE_FIXTURE_SECRET")
        s = Store(request(expiresAt=NOW + 1))
        self.assertEqual(process(s, "", clock=lambda: NOW + 2, reader=blocked), "expired")
        s = Store(request())
        self.assertEqual(process(s, "", clock=lambda: NOW, reader=blocked), "unavailable")
        self.assertNotIn(b"PRIVATE_FIXTURE_SECRET", s.data[s.writes[0]])

    def test_bridge_uses_shared_transport_and_safe_http_reason(self):
        with patch("src.editorial_zen_chat_mailbox.bridge_opener") as opener:
            opener.return_value.open.side_effect = HTTPError(
                "https://fixture.invalid", 403, "PRIVATE_FIXTURE_SECRET", {}, None)
            with self.assertRaisesRegex(CoreBlocked, "^chat_bridge_queue_http_403$"):
                bridge_read("a" * 64, "queue")
            opener.assert_called_once()
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url.rsplit("/", 1)[-1], "queue")
            self.assertEqual(req.method, "POST")

    def test_safe_diagnostic_receipt(self):
        for failure, expected in [
            ("chat_bridge_account_http_401", "chat_bridge_account_http_401"),
            ("PRIVATE_FIXTURE_SECRET", "chat_read_unavailable"),
        ]:
            with self.subTest(failure=failure):
                s = Store(request())
                def blocked(*args):
                    raise CoreBlocked(failure)
                self.assertEqual(process(s, "", clock=lambda: NOW, reader=blocked), "unavailable")
                receipt = json.loads(s.data[s.writes[0]])
                self.assertEqual(receipt["reason"], expected)
                self.assertNotIn("PRIVATE_FIXTURE_SECRET", json.dumps(receipt))

    def test_model_readiness_only_reads_catalogue_and_preserves_old_snapshot(self):
        target = {"plan": "anthropic/claude-sonnet-5.5", "draft": "google/gemini-3.5-flash",
                  "edit": "deepseek/deepseek-v4-pro-0813", "visual_plan": "anthropic/claude-sonnet-5.5",
                  "images": "bytedance-seed/seedream-5-0-flash"}
        reasoning = {r: "off" for r in target}
        def settings(models, revision):
            return {"models": {"revision": revision, "value": models,
                               "hash": hashlib.sha256(settings_canonical(models, reasoning).encode()).hexdigest()},
                    "reasoning": reasoning}
        old = settings({**target, "plan": "qwen/qwen3.6-plus"}, 0)
        new = settings(target, 1)
        s = Store()
        s.data["editorial-model-settings.json"] = encode(old)
        def bridge(secret, route):
            self.assertEqual(route, "model-settings")
            return {"schema": "zen-core/settings-v1", "settings": new, "executionEnabled": False,
                    "publicationAuthorized": False, "rssEnabled": False}
        def provider(path, token, **kwargs):
            self.assertEqual(path, "/models")
            self.assertEqual(token, "fixture")
            return {"data": [{"id": m, "pricing": {"prompt": "0.01", "completion": "0.02", "image_output": "0.1"},
                              "pricing_units": {"prompt": "token", "completion": "token", "image_output": "image"}}
                             for m in set(target.values())]}
        with patch.dict("os.environ", {"ROUTERAI_API_KEY": "fixture"}):
            result = model_readiness(s, "", target, bridge=bridge, provider=provider)
            self.assertTrue(result["catalogueVerified"])
            self.assertFalse(result["policyMatches"])
            self.assertEqual(result["executorSnapshot"], old)
            self.assertEqual(s.writes, [])
            self.assertNotIn("fixture", json.dumps(result["catalogue"]))
            s.data["editorial-model-settings.json"] = encode(new)
            self.assertTrue(model_readiness(s, "", target, bridge=bridge, provider=provider)["policyMatches"])
            missing = model_readiness(s, "", target, bridge=bridge, provider=lambda *a, **k: {"data": []})
            self.assertFalse(missing["catalogueVerified"])
            self.assertEqual(s.writes, [])

    def test_missing_ledger_never_reported_as_empty(self):
        with self.assertRaises(CoreBlocked):
            read_data(Store(), "get_jobs", "")

    def test_control_uses_fixed_read_routes(self):
        calls = []
        def bridge(secret, route):
            calls.append(route)
            return ({"schema": "zen-core/queue-v1", "stopped": True,
                     "publicationAuthorized": False, "rssEnabled": False} if route == "queue" else
                    {"schema": "zen-core/account-status-v1", "executionEnabled": True, "observedAt": int(time()*1000),
                     "production": None, "claudyEditorial": None, "chat": None,
                     "productionLanes": {"cinema": None, "legends": None, "science":
                                         {"id": "test", "startedAt": NOW, "operation": "PRIVATE_FIXTURE"}}})
        view = read_data(Store(), "get_status", "", bridge=bridge)
        self.assertEqual(calls, ["queue", "account"])
        self.assertTrue(view["stopped"])
        self.assertTrue(view["laneHolds"]["science"])
        self.assertNotIn("PRIVATE_FIXTURE", json.dumps(view))
        self.assertFalse(view["publicationAuthorized"])

    def test_projection_redacts_private_checks(self):
        snap = {"jobs": [{"id": "fixture", "day": None, "mode": "manual",
                          "items": [{"channel": "science", "count": 1}],
                          "articles": [{"id": "fixture/science/1", "acceptedImageSlots": [0],
                                        "meteredRub": "1", "stages": [{"id": "images", "status": "blocked",
                                          "reason": "missing_image", "checks": "PRIVATE_FIXTURE"}]}]}]}
        view = jobs_projection(snap)
        self.assertNotIn("PRIVATE_FIXTURE", json.dumps(view))
        self.assertEqual(view["jobs"][0]["articles"][0]["stages"][0]["reason"], "missing_image")


if __name__ == "__main__":
    unittest.main()
