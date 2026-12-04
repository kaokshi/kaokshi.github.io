import json
import unittest
from unittest.mock import Mock, patch

from src.editorial_marker_cleanup import (clean_markers, pin_contract, CONTRACT, CONTRACT_DATA,
                                          RECOVERY_ARTICLE, recovery_text)
from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_chat_resume import validate, MARKER_RETRY_SCHEMA
from src.editorial_routerai_two_articles import check_text
from src.editorial_length import length_policy


class MarkerCleanupTest(unittest.TestCase):
    def test_only_standalone_explicit_directives_removed(self):
        raw = "[Изображение: свет в окне]\n\nТекст.\n\n**Название**\n[Иллюстрация: стул]\n\nОн видел [Изображение: знак] на стене.\n[Изображение: надпись] — это улика.\n"
        clean, count = clean_markers(raw)
        self.assertEqual(count, 2)
        self.assertEqual(clean, "\nТекст.\n\n**Название**\n\nОн видел [Изображение: знак] на стене.\n[Изображение: надпись] — это улика.\n")
        self.assertEqual(clean_markers(clean), (clean, 0))

    def test_new_contract_pinned_but_historical_requests_untouched(self):
        checkpoint = Mock()
        checkpoint.read.return_value = None
        self.assertTrue(pin_contract(checkpoint, "v3"))
        checkpoint.save.assert_called_once_with(CONTRACT, CONTRACT_DATA)
        checkpoint.save.reset_mock()
        checkpoint.read.side_effect = lambda name: b"paid" if name == "requests/plan.json" else None
        self.assertFalse(pin_contract(checkpoint, "v3"))
        checkpoint.save.assert_not_called()
        self.assertFalse(pin_contract(checkpoint, "v1"))

    def test_recovery_rejects_nonmatching_source(self):
        with self.assertRaisesRegex(CoreBlocked, "marker_cleanup_source_changed"):
            recovery_text("[Изображение: тест]")

    def test_resume_schema_only_exact_diagnostic(self):
        row = {"schema": MARKER_RETRY_SCHEMA, "command": "retry_marker_cleanup",
               "id": "87f81eb5-bc57-49a7-b065-2e223a4390d1", "confirm": True,
               "issuedAt": 1000, "expiresAt": 2000, "jobId": RECOVERY_ARTICLE.split("/")[0],
               "articles": ["legends/1"], "ledgerRevision": "a" * 40}
        self.assertEqual(validate(json.dumps(row).encode()), row)
        for change in ({"articles": ["legends/2"]}, {"articles": ["legends/1", "legends/2"]},
                       {"jobId": "agent:11111111-1111-4111-8111-111111111111"}):
            with self.assertRaisesRegex(CoreBlocked, "invalid_chat_resume_request"):
                validate(json.dumps({**row, **change}).encode())
