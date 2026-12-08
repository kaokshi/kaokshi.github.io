"""Offline synthetic fixtures only. No provider or GitHub network calls."""
import json
import unittest
from unittest.mock import patch
from src import editorial_release_preflight as gate

ARTICLE = "agent:11111111-2222-3333-4444-555555555555/science/1"
PREFIX = "articles/" + gate.sha(ARTICLE.encode()) + "/"
WORD = b"synthetic docx"
BODY = {"body_html": "<h1>fixture</h1>", "image_paths": [], "image_files": []}


class Store:
    def __init__(self, data):
        self.data = data

    def read(self, path):
        return self.data.get(path), None


def fixture():
    stages = {name: {"status": "passed", "checks": {}} for name in gate.STAGES}
    images = {}
    manifest = {"article": ARTICLE, "publication_authorized": False,
                "images": 7, "text_sha256": "a" * 64, "sha256": gate.sha(WORD)}
    data = {PREFIX + "delivery/manifest.json": json.dumps(manifest).encode(),
            PREFIX + "delivery/article.docx": WORD,
            PREFIX + "delivery/rss-article.json": json.dumps({
                **BODY, "article": ARTICLE, "source_docx_sha256": gate.sha(WORD)
            }).encode()}
    for slot in range(7):
        raw = ("fixture jpeg %d" % slot).encode()
        images[slot] = {"sha256": gate.sha(raw)}
        data[PREFIX + f"science/images/image-{slot:02d}.jpg"] = raw
    return data, stages, images


class PreflightTest(unittest.TestCase):
    def run_audit(self, data, stages, images):
        with patch("src.editorial_dzen_feed.jpeg_size", return_value=(1440, 810)):
            return gate.audit(Store(data), ARTICLE, stages, images,
                              render=lambda *args, **kw: BODY)

    def test_valid_is_not_publication_authorization(self):
        result = self.run_audit(*fixture())
        self.assertEqual(result["status"], "integrity_verified")
        self.assertIs(result["publication_authorized"], False)

    def test_missing_stage_or_pending_check(self):
        for state in ({"status": "blocked"}, {"status": "passed", "checks": {"x": "pending"}}):
            data, stages, images = fixture()
            stages["qa"] = state
            with self.assertRaisesRegex(gate.PreflightBlocked, "production_stage_incomplete"):
                self.run_audit(data, stages, images)

    def test_package_digest(self):
        data, stages, images = fixture()
        data[PREFIX + "delivery/article.docx"] = b"changed"
        with self.assertRaisesRegex(gate.PreflightBlocked, "package_digest_mismatch"):
            self.run_audit(data, stages, images)

    def test_image_digest_and_missing_slot(self):
        data, stages, images = fixture()
        data[PREFIX + "science/images/image-02.jpg"] = b"changed"
        with self.assertRaisesRegex(gate.PreflightBlocked, "ledger_image_digest_mismatch"):
            self.run_audit(data, stages, images)
        del images[2]
        with self.assertRaisesRegex(gate.PreflightBlocked, "ledger_image_slots_incomplete"):
            self.run_audit(data, stages, images)

    def test_cached_html_must_match_rebuilt_package(self):
        data, stages, images = fixture()
        path = PREFIX + "delivery/rss-article.json"
        row = json.loads(data[path])
        row["body_html"] = "changed"
        data[path] = json.dumps(row).encode()
        with self.assertRaisesRegex(gate.PreflightBlocked, "rss_body_package_mismatch"):
            self.run_audit(data, stages, images)

    def test_global_gate_requires_all_flags_and_active_channel(self):
        site = {"publication_enabled": True, "auto_release_enabled": True,
                "auto_release_active_channels": ["science"]}
        delivery = {"project_launched": True, "currently_active": True,
                    "automatic_rss_delivery_after_launch": True}
        policy = {"future_rss_delivery": delivery}
        self.assertTrue(gate.release_enabled(site, policy, "science"))
        self.assertFalse(gate.release_enabled(site, policy, "cinema"))
        for key in ("publication_enabled", "auto_release_enabled"):
            self.assertFalse(gate.release_enabled({**site, key: False}, policy, "science"))
        for key in delivery:
            self.assertFalse(gate.release_enabled(site, {"future_rss_delivery": {
                **delivery, key: False}}, "science"))
        self.assertFalse(gate.release_enabled(site, {}, "science"))


if __name__ == "__main__":
    unittest.main()
