"""Synthetic fixtures only: the RSS body must carry the whole article."""
import io
import json
import sys
import unittest
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))

from test_editorial_dzen_transfer import fixture
from src.editorial_dzen_transfer import transfer_zip
from src.editorial_rss_body import asset_path, image_paths, rss_article, rss_body_html


def image_shas(word, count=7):
    with ZipFile(io.BytesIO(transfer_zip(word, count))) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        return [b["sha256"] for b in manifest["blocks"] if b["kind"] == "image"]


class RssBodyTest(unittest.TestCase):
    def test_body_carries_every_image_of_the_package(self):
        word = fixture()
        shas = image_shas(word)
        assets = {sha: "/assets/science/image-%02d.jpg" % n for n, sha in enumerate(shas)}
        body = rss_body_html(word, 7, assets)
        self.assertEqual(len(image_paths(body)), 7)
        self.assertEqual(image_paths(body), [assets[s] for s in shas])
        self.assertIn("<h1>", body)
        self.assertIn("<h2>", body)
        # Every paragraph of the source document is present in the feed body.
        self.assertIn("Synthetic paragraph 1", body)
        self.assertIn("Synthetic paragraph 6", body)
        self.assertIn('href="https://example.com/"', body)

    def test_unknown_image_blocks_the_body(self):
        word = fixture()
        with self.assertRaises(ValueError):
            rss_body_html(word, 7, {})
        with self.assertRaises(ValueError):
            rss_body_html(word, 7, {"a" * 64: "/assets/science/image-00.jpg"})

    def test_article_lists_assets_and_paths(self):
        word = fixture()
        rows = [{"file": "image-%02d.jpg" % n, "sha256": sha}
                for n, sha in enumerate(image_shas(word))]
        result = rss_article(word, 7, "science", rows)
        self.assertEqual(len(result["image_paths"]), 7)
        self.assertEqual(result["image_files"][0], "content/assets/science/image-00.jpg")
        self.assertTrue(result["body_html"].startswith("<h1>"))

    def test_asset_path_rejects_unsafe_names(self):
        self.assertEqual(asset_path("science", "image-00.jpg"), "/assets/science/image-00.jpg")
        with self.assertRaises(ValueError):
            asset_path("science", "../secret.jpg")
        with self.assertRaises(ValueError):
            asset_path("science", "image-00.png")
        with self.assertRaises(ValueError):
            asset_path("../x", "image-00.jpg")

    def test_namespace_keeps_two_articles_of_one_channel_apart(self):
        # Every article names its images image-00.jpg..image-06.jpg. Without an
        # article-specific namespace two articles would publish to one path.
        first = asset_path("legends", "image-00.jpg", "a" * 64)
        second = asset_path("legends", "image-00.jpg", "b" * 64)
        self.assertNotEqual(first, second)
        self.assertEqual(first, "/assets/legends/" + "a" * 64 + "/image-00.jpg")
        with self.assertRaises(ValueError):
            asset_path("legends", "image-00.jpg", "not-a-sha")
        with self.assertRaises(ValueError):
            asset_path("legends", "image-00.jpg", "A" * 64)

    def test_legends_feed_body_never_exposes_the_internal_image_label(self):
        # The legacy Word caption is a working marking, not reader content.
        from docx import Document
        doc = Document(io.BytesIO(fixture()))
        image = next(p for p in doc.paragraphs if p._p.xpath(".//a:blip"))
        image._p.addnext(doc.add_paragraph("ИИ-иллюстрация", "Caption")._p)
        buffer = io.BytesIO()
        doc.save(buffer)
        word = buffer.getvalue()
        rows = [{"file": "image-%02d.jpg" % n, "sha256": sha}
                for n, sha in enumerate(image_shas(word))]
        result = rss_article(word, 7, "legends", rows)
        self.assertNotIn("ИИ-иллюстрация", result["body_html"])
        # A channel without that legacy caption keeps every paragraph.
        science = rss_article(fixture(), 7, "science", rows)
        self.assertIn("Synthetic paragraph 1", science["body_html"])

    def test_two_articles_of_one_channel_publish_to_different_asset_paths(self):
        # Every article names its images image-00.jpg..image-06.jpg, so the
        # published path must carry the article's own namespace.
        from src.editorial_memory import digest
        word = fixture()
        rows = [{"file": "image-%02d.jpg" % n, "sha256": sha}
                for n, sha in enumerate(image_shas(word))]
        first = "agent:00000000-0000-4000-8000-000000000001/legends/1"
        second = "agent:00000000-0000-4000-8000-000000000002/legends/1"
        one = rss_article(word, 7, "legends", rows, namespace=digest(first))
        two = rss_article(word, 7, "legends", rows, namespace=digest(second))
        self.assertNotEqual(one["image_paths"], two["image_paths"])
        self.assertNotEqual(one["image_files"], two["image_files"])
        self.assertTrue(one["image_paths"][0].startswith("/assets/legends/" + digest(first) + "/"))
        self.assertTrue(two["image_files"][0].startswith(
            "content/assets/legends/" + digest(second) + "/"))


if __name__ == "__main__":
    unittest.main()
