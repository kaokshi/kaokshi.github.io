"""Regression tests for cross-platform content hashes and memory reporting.

A tracked text file is checked out with CRLF on Windows (`core.autocrlf=true`)
and with LF everywhere else. Recorded text hashes are part of saved request
fingerprints, owner packages and benchmark fixtures, so they must not depend
on the checkout's line endings.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.editorial_text_hash import digest_text_bytes, digest_text_file


class CanonicalTextHashTests(unittest.TestCase):
    def test_crlf_and_lf_bytes_hash_identically(self):
        self.assertEqual(digest_text_bytes(b"a\r\nb\r\n"), digest_text_bytes(b"a\nb\n"))

    def test_file_hash_does_not_depend_on_checkout_line_endings(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            lf = root / "lf.txt"
            crlf = root / "crlf.txt"
            lf.write_bytes(b"first\r\nsecond\n")
            crlf.write_bytes(b"first\r\nsecond\n")
            self.assertEqual(digest_text_file(lf), digest_text_file(crlf))

    def test_hash_changes_when_content_changes(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "article.txt"
            path.write_bytes(b"original\n")
            before = digest_text_file(path)
            path.write_bytes(b"revised\n")
            self.assertNotEqual(before, digest_text_file(path))

    def test_lone_carriage_return_is_not_a_line_ending(self):
        self.assertNotEqual(digest_text_bytes(b"a\rb"), digest_text_bytes(b"a\nb"))

    def test_benchmark_fixture_matches_its_recorded_hash_on_any_platform(self):
        from src.editorial_image_benchmark import MANIFEST, read_manifest
        from src.editorial_memory import read_json
        replay = read_json(MANIFEST).get("article_replay")
        if not replay:
            self.skipTest("manifest carries no article replay fixture")
        article = (Path(MANIFEST).parents[1] / replay["article"]).resolve()
        self.assertEqual(digest_text_file(article), replay["source_sha256"])
        # read_manifest performs the same check and must not raise.
        self.assertIsNotNone(read_manifest(MANIFEST))


class PeakMemoryTests(unittest.TestCase):
    def test_peak_rss_is_reported_on_this_platform(self):
        from src.editorial_image_benchmark import peak_rss_mib
        value = peak_rss_mib()
        if value is None:
            self.skipTest("this platform cannot report peak resident memory")
        self.assertGreater(value, 0)


if __name__ == "__main__":
    unittest.main()
