"""Regression tests for publication provenance and visible license credits."""
import hashlib
import json
from pathlib import Path
import unittest

from src.editorial_image_provenance import with_attribution, ProvenanceError

ROOT = Path(__file__).resolve().parents[1]

class ImageProvenanceTest(unittest.TestCase):
    def row(self):
        return {"path": "/assets/science/example.jpg", "license": "CC-BY-SA-4.0",
                "attribution": "Example & author", "source": "Wikimedia Commons",
                "source_page": "https://commons.wikimedia.org/wiki/File:Example.jpg",
                "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
                "sha256": "a" * 64, "original_sha256": "b" * 64}

    def test_credit_preserves_original_content_and_escapes_author(self):
        raw = '<figure><img src="/assets/science/example.jpg"><figcaption>Example caption</figcaption></figure><p>Example body</p>'
        result = with_attribution(raw, [self.row()])
        self.assertIn("Example caption; ", result)
        self.assertIn("Example &amp; author", result)
        self.assertIn("CC-BY-SA-4.0", result)
        self.assertIn("файл отличается от оригинала", result)
        self.assertTrue(result.endswith("<p>Example body</p>"))
        self.assertEqual(result.count("<figcaption>"), 1)

    def test_missing_author_and_unsafe_link_fail_closed(self):
        body = '<figure><img src="/assets/science/example.jpg"></figure>'
        for change in ({"attribution": None}, {"license_url": "javascript:alert(1)"}, {"path": "/assets/another.jpg"}):
            with self.subTest(change=change), self.assertRaises(ProvenanceError):
                with_attribution(body, [{**self.row(), **change}])

    def test_non_attribution_license_does_not_change_article(self):
        body = '<figure><img src="/assets/science/example.jpg"></figure>'
        for license_name in (None, "CC0-1.0", "Editorial use only"):
            self.assertEqual(with_attribution(body, [{**self.row(), "license": license_name}]), body)

    def test_backfilled_records_match_actual_repository_bytes(self):
        checked = 0
        for path in sorted((ROOT / "content" / "articles").glob("*.json")):
            post = json.loads(path.read_text(encoding="utf-8"))
            if not post.get("image_rights_audit"):
                continue
            with self.subTest(article=path.name):
                rows = post["image_sources"]
                self.assertEqual([x["file"] for x in rows], post["image_files"])
                self.assertEqual(len(rows), len({x["file"] for x in rows}))
                self.assertEqual(len(rows), post["image_rights_audit"]["images"])
                for row in rows:
                    self.assertEqual(row["path"], "/" + row["file"].removeprefix("content/"))
                    self.assertEqual(hashlib.sha256((ROOT / row["file"]).read_bytes()).hexdigest(), row["sha256"])
                    self.assertIn("rights_status", row)
                    self.assertIn("license", row)
                with_attribution(post["body_html"], rows)
                checked += 1
        self.assertGreaterEqual(checked, 13)

if __name__ == "__main__":
    unittest.main()
