"""Synthetic fixtures only: private RSS preflight is never publication approval."""
import io
import json
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile
from docx import Document

from src.editorial_dzen_transfer import transfer_zip
from src.editorial_memory import digest
from src.editorial_review import canonical
from src.editorial_rss_preflight import PreflightBlocked, inspect_private, preflight
from tests.test_editorial_zen_executor import Store
from tests.test_editorial_dzen_transfer import fixture


class PrivateRssPreflightTest(unittest.TestCase):
    def setUp(self):
        doc = Document(io.BytesIO(fixture()))
        contents = doc.paragraphs[2]
        contents.text = "Synthetic heading 1"
        for i in range(6, 1, -1):
            added = doc.add_paragraph(f"Synthetic heading {i}", "Caption")
            contents._p.addnext(added._p)
        buffer = io.BytesIO()
        doc.save(buffer)
        self.word = buffer.getvalue()
        with ZipFile(io.BytesIO(transfer_zip(self.word, 7))) as archive:
            blocks = json.loads(archive.read("manifest.json"))["blocks"]
            images = [b for b in blocks if b["kind"] == "image"]
            self.raw_images = [archive.read(b["file"]) for b in images]
        self.rows = [{"file": f"image-{i:02}.jpg", "sha256": b["sha256"],
                      "rights_status": "rights_review_pending"} for i, b in enumerate(images)]
        article = {"intro": ["Synthetic paragraph 0", "Second paragraph"], "sections": []}
        for i in range(1, 7):
            paragraphs = [f"Synthetic paragraph {i}", "Second paragraph"]
            if i == 6:
                paragraphs.append("Synthetic CTA Synthetic link")
            article["sections"].append({"heading": f"Synthetic heading {i}", "paragraphs": paragraphs})
        self.report = {"article": article, "text_sha256": digest(canonical(article)), "issues": [],
                       "grammar": {"status": "completed"}, "editorial": {"status": "completed"},
                       "model_a": {"status": "completed"}, "facts": {"status": "completed"},
                       "detectors": {**{name: {"status": "completed", "data": {"score_percent": 10}}
                                         for name in ("modernbert", "lightgbm", "transformer")},
                                     "ai_accent_detector": {"status": "completed", "data": {"ai_accent_score": 0.1}}}}
        self.id = "agent:00000000-0000-4000-8000-000000000001/science/1"

    def run_preflight(self):
        return preflight(self.id, self.word, json.dumps(self.report).encode(), self.rows, self.raw_images)

    def test_private_preview_has_namespaced_assets_and_no_public_permission(self):
        result = self.run_preflight()
        self.assertTrue(result["preview_ready"])
        self.assertFalse(result["publication_authorized"])
        self.assertEqual(result["public_release_status"], "blocked_missing_independent_release_evidence")
        self.assertTrue(all(digest(self.id) in p for p in result["rss"]["image_paths"]))
        self.assertEqual(result["rights_status"], ["rights_review_pending"] * 7)

    def test_bad_contents_is_rejected(self):
        doc = Document(io.BytesIO(self.word))
        doc.paragraphs[2].text = "Synthetic wrong heading"
        output = io.BytesIO()
        doc.save(output)
        self.word = output.getvalue()
        with self.assertRaisesRegex(PreflightBlocked, "layout_contents_invalid"):
            self.run_preflight()

    def test_title_must_match_its_own_pin_even_with_unchanged_prose(self):
        doc = Document(io.BytesIO(self.word))
        pin = digest(doc.paragraphs[0].text)
        report = json.dumps(self.report).encode()
        preflight(self.id, self.word, report, self.rows, self.raw_images, title_sha256=pin)
        doc.paragraphs[0].text = "Changed synthetic title"
        output = io.BytesIO()
        doc.save(output)
        with self.assertRaisesRegex(PreflightBlocked, "article_title_mismatch"):
            preflight(self.id, output.getvalue(), report, self.rows, self.raw_images, title_sha256=pin)

    def test_hash_and_quality_fail_closed(self):
        self.raw_images[0] = b"changed"
        with self.assertRaisesRegex(PreflightBlocked, "image_digest_mismatch"):
            self.run_preflight()
        self.report["grammar"]["status"] = "unavailable"
        with self.assertRaisesRegex(PreflightBlocked, "quality_incomplete"):
            self.run_preflight()

    def test_private_reader_checks_exact_artifacts_without_writes(self):
        store = Store()
        prefix = "articles/" + digest(self.id) + "/"
        report = json.dumps(self.report).encode()
        manifest = {"article": self.id, "sha256": digest(self.word), "images": 7,
                    "text_sha256": digest("synthetic raw source markdown"), "publication_authorized": False}
        store.data[prefix + "delivery/manifest.json"] = json.dumps(manifest).encode()
        store.data[prefix + "delivery/article.docx"] = self.word
        store.data[prefix + "quality/" + digest(report) + ".json"] = report
        for i, (row, image) in enumerate(zip(self.rows, self.raw_images)):
            store.data[prefix + f"accepted/{i}.json"] = json.dumps(row).encode()
            store.data[prefix + "science/images/" + row["file"]] = image
        before = dict(store.data)
        result = inspect_private(store, self.id, digest(report))
        self.assertFalse(result["publication_authorized"])
        self.assertEqual(before, store.data)
        self.assertEqual(result["qa_link_status"], "caller_selected_not_pinned_by_delivery_manifest")
        store.data[prefix + "science/images/" + self.rows[0]["file"]] = b"changed"
        with self.assertRaisesRegex(PreflightBlocked, "image_digest_mismatch"):
            inspect_private(store, self.id, digest(report))

    def test_unverified_identifier_rejected(self):
        self.id = "../private/science/1"
        with self.assertRaisesRegex(PreflightBlocked, "article_id_invalid"):
            self.run_preflight()

    def test_cli_rejects_unsafe_identifiers_without_touching_the_store(self):
        from unittest.mock import patch
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
        import rss_preflight
        with patch.object(rss_preflight, "GitHubStore") as store:
            for article, quality in (("../private/science/1", "a" * 64),
                                     (self.id, "not-a-sha"),
                                     (self.id, "A" * 64)):
                self.assertEqual(rss_preflight.main(["--article", article, "--quality", quality]), 1)
            store.assert_not_called()

    def test_cli_reports_only_metadata_and_never_the_article_body(self):
        from unittest.mock import patch
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
        import rss_preflight
        result = self.run_preflight()
        summary = rss_preflight.summarize(result)
        self.assertNotIn("body_html", summary)
        rendered = json.dumps(summary, ensure_ascii=False)
        self.assertNotIn("Synthetic paragraph", rendered)
        self.assertNotIn("Synthetic heading", rendered)
        self.assertFalse(summary["publication_authorized"])
        self.assertEqual(summary["images"], 7)
        self.assertEqual(summary["body_images"], 7)


if __name__ == "__main__":
    unittest.main()
