"""Synthetic tests for the owner-approved editor-only cutover."""
import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
from model_cutover import apply_editor, validate, prior_policy
from src.editorial_zen_core import settings_canonical, CoreBlocked
from src.editorial_memory import digest

TARGET = json.loads((Path(__file__).resolve().parents[1] / "config" / "zen_core.json")
                     .read_text(encoding="utf-8"))["future_order_models"]
PRIOR = {**TARGET, "edit": "deepseek/deepseek-v4-pro-0813"}
REASONING = {r: "off" if r == "images" else "low" for r in TARGET}
NOW = 1796131080000
REQ = {"schema": "zen-core/model-editor-cutover-v1", "id": "00000000-0000-4000-8000-000000000001",
       "confirm": True, "issuedAt": NOW, "expiresAt": NOW+60000, "expectedRevision": 5,
       "expectedHash": digest(settings_canonical(PRIOR, REASONING))}


class EditorCutoverTests(unittest.TestCase):
    def test_exact_editor_change_and_idempotency(self):
        self.assertEqual(validate(json.dumps(REQ).encode(), NOW), REQ)
        self.assertEqual(prior_policy(TARGET, REQ), PRIOR)
        old = {"revision": 5, "hash": REQ["expectedHash"], "models": PRIOR, "reasoning": REASONING}
        calls = []
        def api(path, body):
            nonlocal old
            if path == "/api/core/models":
                return {"requested": old, "publicationAuthorized": False, "rssEnabled": False,
                        "catalogue": [{"id": m, "available": True, "priceVerified": True} for m in set(TARGET.values())]}
            self.assertEqual(path, "/api/core/models/settings")
            self.assertEqual(body["models"], TARGET)
            self.assertEqual(body["reasoning"], REASONING)
            self.assertEqual(body["revision"], 5)
            self.assertIs(body["confirm"], True)
            calls.append(path)
            old = {"revision": 6, "hash": digest(settings_canonical(TARGET, REASONING)),
                   "models": TARGET, "reasoning": REASONING}
            return {"requested": old}
        self.assertEqual(apply_editor({"target": TARGET}, REQ, api), 6)
        self.assertEqual(apply_editor({"target": TARGET}, REQ, api), 6)
        self.assertEqual(len(calls), 1)
        with self.assertRaisesRegex(CoreBlocked, "policy_changed"):
            apply_editor({"target": TARGET}, {**REQ, "expectedHash": "a"*64}, api)
        self.assertEqual(len(calls), 1)

    def test_reject_other_changes(self):
        with self.assertRaises(CoreBlocked):
            prior_policy({**TARGET, "plan": "qwen/qwen3.6-plus"}, REQ)

    def test_prior_policy_follows_the_owner_configuration(self):
        """The cutover code must not carry its own copy of the model set."""
        from model_cutover import pinned_target
        self.assertEqual(pinned_target(), TARGET)
        # A target that differs from config/zen_core.json is refused.
        with self.assertRaisesRegex(CoreBlocked, "model_cutover_target_invalid"):
            prior_policy({**TARGET, "images": "qwen/qwen3.6-plus"}, REQ)
