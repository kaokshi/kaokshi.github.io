import json
import unittest
from unittest.mock import Mock, patch

from src.editorial_semantic_handoff import (RECOVERY_ARTICLE, SCHEMA, patched_text, handoff,
                                            RECHECK)
from src.editorial_zen_cloud import blob_sha
from src.editorial_memory import json_bytes
from src.editorial_zen_executor import classify
from src.editorial_zen_chat_resume import validate, SEMANTIC_RETRY_SCHEMA
from src.editorial_zen_core import CoreBlocked


class SemanticHandoffTest(unittest.TestCase):
    def test_exact_private_patch_and_source_integrity(self):
        source = "Он видел окно. Позже он видел другое окно."
        audit = {"issues": ["несостыковка"], "claims": []}
        row = {"schema": SCHEMA, "article": RECOVERY_ARTICLE, "revision": 1,
               "sourceBlob": blob_sha(source.encode()), "auditBlob": blob_sha(json_bytes(audit)),
               "patches": [{"before": "другое окно", "after": "то же окно"}]}
        with patch("src.editorial_semantic_handoff.SOURCE_BLOB", row["sourceBlob"]), \
             patch("src.editorial_semantic_handoff.AUDIT_BLOB", row["auditBlob"]):
            self.assertEqual(patched_text(RECOVERY_ARTICLE, source, audit, json_bytes(row)),
                             "Он видел окно. Позже он видел то же окно.")
            for change in ({"revision": 2}, {"sourceBlob": "a" * 40},
                           {"patches": [{"before": "видел", "after": "увидел"}]},
                           {"patches": [{"before": "другое окно", "after": "новый\nабзац"}]}):
                with self.assertRaisesRegex(CoreBlocked, "assistant_semantic_patch_invalid"):
                    patched_text(RECOVERY_ARTICLE, source, audit, json_bytes({**row, **change}))
            with self.assertRaisesRegex(CoreBlocked, "assistant_semantic_patch_invalid"):
                patched_text(RECOVERY_ARTICLE, source + "!", audit, json_bytes(row))

    def test_handoff_only_at_exhaustion_and_no_paid_operation(self):
        checkpoints = Mock()
        checkpoints.article = "fixture/legends/1"
        for attempts in (1, 4, 6, 7):
            handoff(checkpoints, "fixture", {"issues": ["issue"]}, ["issue"], [], attempts)
        checkpoints.save.assert_not_called()
        handoff(checkpoints, "fixture", {"issues": ["issue"]}, ["issue"], [], 5)
        name, raw = checkpoints.save.call_args.args
        self.assertTrue(name.startswith("handoff/semantic-"))
        self.assertEqual(json.loads(raw)["assistantRevisionLimit"], 2)
        self.assertEqual(classify(RECHECK, "brain"), ("visual_plan", "required_check", None))
        with self.assertRaises(CoreBlocked):
            classify(RECHECK, "edit")

    def test_retry_schema_only_current_diagnostic(self):
        row = {"schema": SEMANTIC_RETRY_SCHEMA, "command": "retry_assistant_semantic",
               "id": "493c4e47-c3cf-4e31-baf4-cf960f2c853f", "confirm": True,
               "issuedAt": 1000, "expiresAt": 2000, "jobId": RECOVERY_ARTICLE.split("/")[0],
               "articles": ["legends/1"], "ledgerRevision": "b" * 40}
        self.assertEqual(validate(json_bytes(row)), row)
        with self.assertRaises(CoreBlocked):
            validate(json_bytes({**row, "articles": ["legends/2"]}))
