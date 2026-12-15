"""The offline, built-feed command must also check the files it claims to ship."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

from PIL import Image

from src.editorial_dzen_feed import build_feed, build_item


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://dzen-fixture.invalid"
ASSET = "/assets/science/sample/"
COVER = ASSET + "cover.jpg"
BODY_IMAGE = ASSET + "scene.jpg"
CHANNELS = ("all", "cinema", "legends", "science")


class BuiltRssAssetsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.site = self.root / "site"
        src = self.root / "src"
        src.mkdir()
        (self.site / "feeds").mkdir(parents=True)
        for name in ("rss_verify.py", "editorial_dzen_feed.py"):
            shutil.copyfile(ROOT / "src" / name, src / name)
        self.image(COVER, 700)
        self.image(BODY_IMAGE, 701)
        self.item = self.make_item()
        for channel in CHANNELS:
            self.feed(channel, self.item if channel in ("all", "science") else None)

    def image(self, src, width):
        path = self.site / src[1:]
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (width, 12), "white").save(path, "JPEG")
        return path

    def make_item(self, *, images=(COVER, BODY_IMAGE), enclosure=COVER, length=None):
        body = "<p>Body</p>" + "".join(
            f'<figure><img src="{ORIGIN}{url}" alt="Photo"></figure>' if url.startswith("/")
            else f'<figure><img src="{url}" alt="Photo"></figure>'
            for url in images)
        size = (self.site / COVER[1:]).stat().st_size
        return "<item>" + build_item(
            title="Fixture", link=ORIGIN + "/science/sample/", guid="fixture",
            date=datetime(2026, 12, 12, tzinfo=timezone.utc), description="Fixture",
            body_html=body, cover_url=ORIGIN + enclosure,
            cover_length=size if length is None else length) + "</item>"

    def feed(self, channel, item):
        text = build_feed(title="Fixture", description="Fixture", link=ORIGIN + "/" + (
            "" if channel == "all" else channel + "/"), items=[item] if item else [])
        (self.site / "feeds" / (channel + ".xml")).write_text(text, encoding="utf-8")

    def verify(self):
        result = subprocess.run([sys.executable, "-B", str(self.root / "src/rss_verify.py")],
                                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                                cwd=self.root, timeout=15, text=True, capture_output=True)
        return result, json.loads(result.stdout)

    def assert_invalid(self, reason, channels=("science",)):
        result, rows = self.verify()
        self.assertEqual(result.returncode, 1, result.stdout)
        for channel in CHANNELS:
            if channel in channels:
                self.assertEqual(rows[channel], {"valid": False, "reason": reason})
            else:
                self.assertTrue(rows[channel]["valid"], rows)

    def test_build_verifier_accepts_correct_files_and_empty_channels(self):
        result, rows = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual({key: row["item_count"] for key, row in rows.items()},
                         {"all": 1, "cinema": 0, "legends": 0, "science": 1})

    def test_missing_image_rejected_in_each_feed_that_uses_it(self):
        for path in (COVER, BODY_IMAGE):
            with self.subTest(path=path):
                path = self.site / path[1:]
                before = path.read_bytes()
                path.unlink()
                try:
                    self.assert_invalid("rss_image_missing", ("all", "science"))
                finally:
                    path.write_bytes(before)

    def test_rejects_oversize_jpeg_metadata_before_decoding(self):
        path = self.site / BODY_IMAGE[1:]
        raw = path.read_bytes()
        marker = raw.index(b"\xff\xc0")
        path.write_bytes(raw[:marker + 5] + (32768).to_bytes(2, "big") + raw[marker + 7:])
        self.assert_invalid("rss_image_invalid_jpeg", ("all", "science"))

    def test_rejects_jpeg_narrower_than_700(self):
        self.image(BODY_IMAGE, 699)
        self.assert_invalid("rss_image_too_narrow", ("all", "science"))

    def test_rejects_a_truncated_jpeg_with_a_plausible_width_header(self):
        path = self.site / BODY_IMAGE[1:]
        path.write_bytes(path.read_bytes()[:-2])
        self.assert_invalid("rss_image_invalid_jpeg", ("all", "science"))

    def test_rejects_cover_metadata_that_disagrees_with_body_or_staged_bytes(self):
        for item, reason in (
                (self.make_item(enclosure=BODY_IMAGE), "rss_cover_not_first_image"),
                (self.item.replace('length="', 'length="00'), "rss_cover_length_invalid"),
                (self.make_item(length=1), "rss_cover_length_mismatch"),
                (self.item.replace('type="image/jpeg"', 'type="image/png"'), "rss_cover_type_invalid"),
                (self.item.replace("</item>", '<enclosure url="duplicate"/></item>'), "rss_cover_ambiguous"),
                (self.make_item(images=()), "rss_images_missing")):
            with self.subTest(reason=reason):
                self.feed("science", item)
                self.assert_invalid(reason)

    def test_rejects_foreign_or_noncanonical_image_paths_even_when_file_exists(self):
        for url in ("https://foreign.invalid" + BODY_IMAGE,
                    ORIGIN + ASSET + "../sample/scene.jpg",
                    ORIGIN + ASSET + "%2e%2e/sample/scene.jpg",
                    ORIGIN + BODY_IMAGE + "?v=1",
                    ORIGIN + BODY_IMAGE + "#crop"):
            with self.subTest(url=url):
                self.feed("science", self.make_item(images=(COVER, url)))
                self.assert_invalid("rss_image_url_invalid")

    def test_wrong_format_even_with_jpg_extension_never_passes(self):
        Image.new("RGB", (700, 12)).save(self.site / BODY_IMAGE[1:], "PNG")
        self.assert_invalid("rss_image_invalid_jpeg", ("all", "science"))

    def test_non_file_image_path_is_not_opened(self):
        path = self.site / BODY_IMAGE[1:]
        path.unlink()
        path.mkdir()
        self.assert_invalid("rss_image_unreadable", ("all", "science"))

    def test_never_reads_an_image_outside_the_build(self):
        path = self.site / BODY_IMAGE[1:]
        outside = self.root / "outside.jpg"
        path.rename(outside)
        path.symlink_to(outside)
        self.assert_invalid("rss_image_url_invalid", ("all", "science"))


if __name__ == "__main__":
    unittest.main()
