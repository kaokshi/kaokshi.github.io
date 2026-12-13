"""Offline owner-review delivery: immutable fixture store, fake transport only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
from threading import Event
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
import owner_review_delivery as review
from src.editorial_memory import digest, json_bytes
from src.editorial_zen_cloud import StorageUnavailable
from src.editorial_zen_core import CoreBlocked, STAGES
from dzen_transfer_delivery import deliver_transfer_documents
from tests.test_editorial_dzen_transfer import fixture as synthetic_word
from tests.test_editorial_zen_executor import Store

ARTICLE = "agent:00000000-0000-4000-8000-000000000001/legends/1"
BASE = "articles/" + digest(ARTICLE) + "/delivery/"
VERSION = "article-v4"
MARKER = BASE + VERSION + "/telegram.json"
LEGACY = BASE + "owner-review/" + VERSION + ".json"


def fixture():
    store = Store()
    source = b"synthetic source file"
    common = {"article": ARTICLE, "images": 7, "publication_authorized": False}
    store.data[BASE + "article.docx"] = source
    store.data[BASE + "manifest.json"] = json_bytes({**common, "sha256": digest(source)})
    for name, (file, _) in review.VERSIONS.items():
        raw = ("synthetic " + name).encode()
        origin = ({"previous_docx_sha256": digest(source), "layout_version": name}
                  if name == "layout-v2" else {"source_docx_sha256": digest(source),
                                                "live_dzen_verified": False})
        prefix = BASE + name + "/"
        store.data[prefix + file] = raw
        store.data[prefix + "manifest.json"] = json_bytes({**common, **origin, "sha256": digest(raw)})
    return store


class ReviewDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.store = fixture()
        self.send = Mock(return_value=42)

    def deliver(self, version=VERSION):
        return review.deliver(self.store, ARTICLE, version, "1:fixture", "123", send=self.send)

    def test_only_the_requested_verified_version_and_one_confirmation(self):
        for version, (file, ext) in review.VERSIONS.items():
            raw = self.store.data[BASE + version + "/" + file]
            result = self.deliver(version)
            self.assertEqual(result["status"], "sent")
            self.assertEqual(result["messageId"], 42)
            self.assertFalse(result["publicationAuthorized"])
            self.send.assert_called_once_with("1:fixture", "123", f"legends-1-{version}.{ext}", raw)
            self.assertEqual(self.deliver(version), {**result, "status": "alreadySent"})
            self.send.assert_called_once()
            self.send.reset_mock()

    def test_html_and_zip_created_by_batch_worker_share_the_owner_receipt(self):
        self.store = Store()
        word = synthetic_word()
        self.store.data[BASE + "article.docx"] = word
        self.store.data[BASE + "manifest.json"] = json_bytes({
            "article": ARTICLE, "images": 7, "sha256": digest(word), "publication_authorized": False})
        articles = [{"id": ARTICLE, "stages": [{"id": stage, "status": "passed"} for stage in STAGES]}]
        job = ARTICLE.split("/")[0]
        for version in (VERSION, "transfer-v3"):
            result = deliver_transfer_documents(self.store, articles, job, "1:fixture", "123",
                                                single_file=version == VERSION, send=self.send)
            self.assertEqual(result["sent"], 1)
            self.assertEqual(self.deliver(version)["status"], "alreadySent")
            self.send.assert_called_once()
            self.send.reset_mock()

    def test_mismatched_version_source_or_manifest_cannot_reach_transport(self):
        for version, (file, _) in review.VERSIONS.items():
            target = BASE + version + "/"
            for mutation in ("wrong_article", "changed_package", "changed_source", "missing_manifest",
                             "mismatched_origin", "wrong_count", "approval", "wrong_layout"):
                if mutation == "wrong_layout" and version != "layout-v2":
                    continue
                self.store = fixture()
                record = json.loads(self.store.data[target + "manifest.json"])
                if mutation == "wrong_article":
                    record["article"] = "other"
                if mutation == "changed_package":
                    self.store.data[target + file] += b"modified"
                if mutation == "changed_source":
                    self.store.data[BASE + "article.docx"] += b"modified"
                if mutation == "mismatched_origin":
                    field = "previous_docx_sha256" if version == "layout-v2" else "source_docx_sha256"
                    record[field] = "f" * 64
                if mutation == "wrong_count":
                    record["images"] = 8
                if mutation == "approval":
                    record["publication_authorized"] = True
                if mutation == "wrong_layout":
                    record["layout_version"] = "other"
                self.store.data[target + "manifest.json"] = json_bytes(record)
                if mutation == "missing_manifest":
                    del self.store.data[target + "manifest.json"]
                with self.subTest(version=version, mutation=mutation), self.assertRaises(CoreBlocked):
                    self.deliver(version)
        self.send.assert_not_called()

    def test_legacy_and_other_delivery_routes_never_trigger_resend(self):
        raw = self.store.data[BASE + VERSION + "/article.html"]
        legacy = {"article": ARTICLE, "version": VERSION, "publicationAuthorized": False,
                  "status": "sent", "messageId": 10, "sha256": digest(raw)}
        self.store.data[LEGACY] = json_bytes(legacy)
        self.assertEqual(self.deliver()["messageId"], 10)
        self.assertEqual(self.store.data[LEGACY], json_bytes(legacy))
        del self.store.data[LEGACY]
        self.store.data[MARKER] = json_bytes({"status": "sent", "message_id": 11, "sha256": digest(raw)})
        self.assertEqual(self.deliver()["status"], "alreadySent")
        for marker in (MARKER, LEGACY):
            for bad in (b"{}", b"broken", json_bytes({"status": "sending", "sha256": digest(raw)}),
                        json_bytes({**legacy, "sha256": "0" * 64}),
                        json_bytes({**legacy, "messageId": True})):
                self.store = fixture()
                self.store.data[marker] = bad
                with self.subTest(marker=marker, value=bad), self.assertRaises(CoreBlocked):
                    self.deliver()
        self.send.assert_not_called()

    def test_distinct_historical_receipts_are_not_silently_combined(self):
        self.deliver()
        raw = self.store.data[BASE + VERSION + "/article.html"]
        legacy = {"article": ARTICLE, "version": VERSION, "publicationAuthorized": False,
                  "status": "sent", "messageId": 41, "sha256": digest(raw)}
        self.store.data[LEGACY] = json_bytes(legacy)
        with self.assertRaisesRegex(CoreBlocked, "owner_review_delivery_unconfirmed"):
            self.deliver()
        self.store.data[LEGACY] = json_bytes({**legacy, "messageId": 42})
        self.assertEqual(self.deliver()["status"], "alreadySent")
        self.send.assert_called_once()

    def test_temporary_read_failure_after_confirmation_does_not_repeat_send(self):
        read = self.store.read

        def unavailable(key):
            raw, revision = read(key)
            if key == MARKER and raw and json.loads(raw)["status"] == "sent":
                raise StorageUnavailable("fixture")
            return raw, revision

        with patch.object(self.store, "read", side_effect=unavailable):
            with self.assertRaisesRegex(CoreBlocked, "owner_review_delivery_unconfirmed"):
                self.deliver()
        self.assertEqual(self.deliver()["status"], "alreadySent")
        self.send.assert_called_once()

    def test_ambiguous_network_result_blocks_every_retry_until_reconciled(self):
        self.send.side_effect = TimeoutError("synthetic transport")
        for _ in range(2):
            with self.assertRaisesRegex(CoreBlocked, "owner_review_delivery_unconfirmed"):
                self.deliver()
        self.send.assert_called_once()
        claim = json.loads(self.store.data[MARKER])
        self.assertEqual(claim["status"], "sending")
        self.store.data[MARKER] = json_bytes({**claim, "status": "sent", "message_id": 9})
        self.assertEqual(self.deliver()["messageId"], 9)
        self.send.assert_called_once()

    def test_lost_receipt_can_retry_storage_but_never_transport(self):
        for accepted in (False, True):
            self.store = fixture()
            self.send.reset_mock()
            write = self.store.write

            def unreliable(key, data, revision):
                if json.loads(data)["status"] == "sent":
                    if accepted:
                        write(key, data, revision)
                    raise StorageUnavailable("fixture")
                return write(key, data, revision)

            with patch.object(self.store, "write", side_effect=unreliable):
                if accepted:
                    self.assertEqual(self.deliver()["status"], "sent")
                    self.assertEqual(self.deliver()["status"], "alreadySent")
                else:
                    for _ in range(2):
                        with self.assertRaisesRegex(CoreBlocked, "owner_review_delivery_unconfirmed"):
                            self.deliver()
            self.send.assert_called_once()

    def test_concurrent_attempt_cannot_send_while_first_is_waiting_for_telegram(self):
        entered, finish = Event(), Event()

        def transport(*_args):
            entered.set()
            self.assertTrue(finish.wait(5))
            return 42

        self.send.side_effect = transport
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.deliver)
            try:
                self.assertTrue(entered.wait(5))
                other = Mock(return_value=43)
                with self.assertRaisesRegex(CoreBlocked, "owner_review_delivery_unconfirmed"):
                    review.deliver(self.store, ARTICLE, VERSION, "1:fixture", "123", send=other)
                other.assert_not_called()
            finally:
                finish.set()
            self.assertEqual(first.result()["messageId"], 42)
        self.send.assert_called_once()

    def test_invalid_owner_and_id_do_not_read_private_files(self):
        with patch.object(self.store, "read", side_effect=AssertionError("unexpected read")):
            for article, owner in ((ARTICLE, "-10001"), ("invalid", "123"), (ARTICLE, "")):
                with self.assertRaises(CoreBlocked):
                    review.deliver(self.store, article, VERSION, "1:fixture", owner, send=self.send)
        self.send.assert_not_called()

    def test_cli_redacts_article_and_message_on_success_too(self):
        output = io.StringIO()
        with patch.object(review, "GitHubStore", return_value=self.store), \
                patch.object(review, "deliver", return_value=self.deliver()), redirect_stdout(output):
            self.assertEqual(review.main(), 0)
        self.assertEqual(json.loads(output.getvalue()),
                         {"status": "sent", "version": VERSION, "publicationAuthorized": False})

    def test_cli_reports_uncertainty_without_article_or_message_identifiers(self):
        output = io.StringIO()
        with patch.object(review, "GitHubStore", return_value=self.store), \
                patch.object(review, "deliver", side_effect=CoreBlocked("owner_review_delivery_unconfirmed")), \
                redirect_stdout(output):
            self.assertEqual(review.main(), 1)
        self.assertEqual(json.loads(output.getvalue()), {"blocked": "owner_review_delivery_unconfirmed"})


if __name__ == "__main__":
    unittest.main()
