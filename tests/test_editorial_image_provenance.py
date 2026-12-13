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

    def test_bad_metadata_yields_a_typed_error_not_a_partially_rendered_credit(self):
        body = '<figure><img src="/assets/science/example.jpg"></figure>'
        for change in ({"source_page": "https://[bad-url"}, {"license_url": "https://example.invalid:bad/"},
                       {"source_page": "https://example.invalid:65536/"}, {"source_page": "https://a b.invalid/"},
                       {"source": 17}, {"license": ["CC-BY"]}, {"path": None},
                       {"license": "  CC BY 4.0", "attribution": ""}):
            with self.subTest(field=next(iter(change))), self.assertRaises(ProvenanceError):
                with_attribution(body, [{**self.row(), **change}])

    def test_a_bad_credit_does_not_remove_other_articles_from_a_site_build(self):
        from datetime import datetime, timezone
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from src import build

        now = datetime.max.replace(tzinfo=timezone.utc)
        settings, url = build.config()
        records = [json.loads(f.read_text(encoding="utf-8"))
                   for f in sorted((ROOT / "content" / "articles").glob("*.json"))]
        approved = [r for r in records if r.get("image_rights_audit") and r.get("status") == "approved"]
        credited = next(post for post in approved if any(
            (row.get("license") or "").upper().startswith("CC-BY") for row in post["image_sources"]))
        control = next(post for post in approved if post["slug"] != credited["slug"])
        with TemporaryDirectory() as folder:
            target = Path(folder)
            (target / "good.json").write_text(json.dumps(control), encoding="utf-8")
            candidate = target / "candidate.json"
            candidate.write_text(json.dumps(credited), encoding="utf-8")
            with patch.object(build, "ARTICLES", target), \
                    patch.object(build, "config", return_value=({**settings, "publication_enabled": True}, url)):
                self.assertEqual(len(build.read_posts(now)), 2)
                for change in ({"source_page": "https://[bad-url"}, {"license_url": "https://example.invalid:bad/"},
                               {"license": ["malformed"]}, {"source": 42}, {"attribution": None}):
                    record = json.loads(json.dumps(credited))
                    row = next(r for r in record["image_sources"] if (r.get("license") or "").upper().startswith("CC-BY"))
                    row.update(change)
                    candidate.write_text(json.dumps(record), encoding="utf-8")
                    with self.subTest(field=next(iter(change))):
                        self.assertEqual([post["slug"] for post in build.read_posts(now)], [control["slug"]])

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

    def test_isolated_website_and_rss_include_exact_cc_credits(self):
        from datetime import datetime, timezone
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from xml.etree import ElementTree as ET
        from src import build
        from src.rss_verify import item_problems, CONTENT_NS

        with TemporaryDirectory() as temporary:
            output = Path(temporary)
            article_dir = output / "input"
            article_dir.mkdir()
            expected = {"all": 0, "cinema": 0, "legends": 0, "science": 0}
            credits = {}
            for file in sorted((ROOT / "content" / "articles").glob("*.json")):
                record = json.loads(file.read_text(encoding="utf-8"))
                if not record.get("image_rights_audit") or record.get("status") != "approved":
                    continue
                (article_dir / file.name).write_text(file.read_text(encoding="utf-8"), encoding="utf-8")
                expected[record["channel"]] += 1
                expected["all"] += 1
                credits[record["slug"]] = sum(
                    (row.get("license") or "").upper().startswith("CC-BY")
                    for row in record["image_sources"])
            settings, url = build.config()
            with patch.object(build, "OUT", output), patch.object(build, "ARTICLES", article_dir), \
                    patch.object(build, "config", return_value=({**settings, "publication_enabled": True}, url)):
                build.build(now=datetime.max.replace(tzinfo=timezone.utc))
            feeds = {}
            for channel in ("all", "cinema", "legends", "science"):
                items = ET.parse(output / "feeds" / (channel + ".xml")).getroot().findall("channel/item")
                feeds[channel] = items
                for item in items:
                    self.assertEqual(item_problems(item), [])
                    self.assertIn("native-draft", [c.text for c in item.findall("category")])
            self.assertEqual({k: len(v) for k, v in feeds.items()}, expected)
            self.assertGreaterEqual(sum(credits.values()), 6)
            for channel in ("cinema", "legends", "science"):
                for item in feeds[channel]:
                    slug = item.findtext("link").rstrip("/").rsplit("/", 1)[-1]
                    text = item.findtext(CONTENT_NS + "encoded")
                    self.assertEqual(text.count("Источник изображения:"), credits[slug])
                    page = (output / channel / slug / "index.html").read_text(encoding="utf-8")
                    self.assertEqual(page.count("Источник изображения:"), credits[slug])


if __name__ == "__main__":
    unittest.main()
