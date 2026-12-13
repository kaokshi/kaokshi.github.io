"""Offline synthetic fixtures only. No provider or GitHub network calls."""
import json
import unittest
from datetime import datetime, timezone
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

    def list(self, prefix):
        return [path for path in self.data if path.startswith(prefix)]


def fixture(count=7):
    stages = {name: {"status": "passed", "checks": {}} for name in gate.STAGES}
    stages["qa"]["checks"] = dict.fromkeys(gate.REQUIRED_QA, "passed")
    images = {}
    manifest = {"article": ARTICLE, "publication_authorized": False,
                "images": count, "text_sha256": "a" * 64, "sha256": gate.sha(WORD)}
    data = {PREFIX + "delivery/manifest.json": json.dumps(manifest).encode(),
            PREFIX + "delivery/article.docx": WORD,
            PREFIX + "delivery/rss-article.json": json.dumps({
                **BODY, "article": ARTICLE, "source_docx_sha256": gate.sha(WORD)
            }).encode()}
    report = {"text_sha256": "a" * 64, "issues": [],
              "detectors": {k: {"status": "completed"} for k in gate.REQUIRED_DETECTORS},
              "grammar": {"status": "completed"},
              "editorial": {"status": "completed", "issues": []},
              "model_a": {"status": "completed"},
              "facts": {"status": "completed", "issues": []}}
    add_report(data, report)
    for slot in range(count):
        raw = ("fixture jpeg %d" % slot).encode()
        images[slot] = {"sha256": gate.sha(raw)}
        data[PREFIX + f"science/images/image-{slot:02d}.jpg"] = raw
    return data, stages, images


def add_report(data, report):
    raw = json.dumps(report).encode()
    data[PREFIX + "quality/" + gate.sha(raw) + ".json"] = raw


def pop_report(data):
    path = next(p for p in data if p.startswith(PREFIX + "quality/"))
    return json.loads(data.pop(path))


class PreflightTest(unittest.TestCase):
    def run_audit(self, data, stages, images):
        with patch("src.editorial_dzen_feed.jpeg_size", return_value=(1440, 810)):
            return gate.audit(Store(data), ARTICLE, stages, images,
                              render=lambda *args, **kw: BODY, text_hash=lambda word: "a" * 64)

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

    def test_eight_images_supported(self):
        self.assertEqual(self.run_audit(*fixture(8))["images"], 8)

    def test_current_qa_required(self):
        data, stages, images = fixture()
        row = pop_report(data)
        row["text_sha256"] = "b" * 64
        add_report(data, row)
        with self.assertRaisesRegex(gate.PreflightBlocked, "current_quality_evidence_missing"):
            self.run_audit(data, stages, images)

    def test_unavailable_detector_is_not_approval(self):
        data, stages, images = fixture()
        row = pop_report(data)
        row["detectors"]["modernbert"]["status"] = "unavailable"
        add_report(data, row)
        with self.assertRaisesRegex(gate.PreflightBlocked, "current_quality_evidence_missing"):
            self.run_audit(data, stages, images)

    def test_unresolved_issues_and_pending_rights(self):
        for key, value, reason in (
                ("issues", ["fixture issue"], "quality_issues_unresolved"),
                ("photo_rights_review", {"status": "pending"}, "image_rights_review_pending")):
            data, stages, images = fixture()
            row = pop_report(data)
            row[key] = value
            add_report(data, row)
            with self.assertRaisesRegex(gate.PreflightBlocked, reason):
                self.run_audit(data, stages, images)

    def test_qa_digest_tampering(self):
        data, stages, images = fixture()
        path = next(p for p in data if p.startswith(PREFIX + "quality/"))
        data[path] += b" "
        with self.assertRaisesRegex(gate.PreflightBlocked, "quality_report_digest_mismatch"):
            self.run_audit(data, stages, images)

    def test_missing_rights_gate_blocks_auto(self):
        data, stages, images = fixture()
        del stages["qa"]["checks"]["rights"]
        with self.assertRaisesRegex(gate.PreflightBlocked, "required_release_checks_missing"):
            self.run_audit(data, stages, images)

    def test_package_text_digest_mismatch(self):
        data, stages, images = fixture()
        with self.assertRaisesRegex(gate.PreflightBlocked, "package_text_digest_mismatch"):
            gate.audit(Store(data), ARTICLE, stages, images, text_hash=lambda word: "b" * 64)

    def test_candidate_archive_and_duplicate(self):
        data, stages, images = fixture()
        result = self.run_audit(data, stages, images)
        site = {"publication_enabled": True, "auto_release_enabled": True,
                "auto_release_active_channels": ["science"]}
        delivery = {"project_launched": True, "currently_active": True,
                    "automatic_rss_delivery_after_launch": True,
                    "owner_launch_at": "2026-12-01T00:00:00Z"}
        policy = {"future_rss_delivery": delivery}
        now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        stages["package"]["firstRecordedAt"] = int(datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp()*1000)
        def classify(records=()):
            return gate.candidate_status(site, policy, "science", result, stages, records, now=now)
        self.assertEqual(classify(), "candidate_only")
        source = {key: result[key] for key in ("article", "package_sha256", "text_sha256")}
        self.assertEqual(classify([{"publish_source": source}]), "already_transferred")
        with self.assertRaisesRegex(gate.PreflightBlocked, "public_article_version_conflict"):
            classify([{"publish_source": {**source, "text_sha256": "b" * 64}}])
        with self.assertRaisesRegex(gate.PreflightBlocked, "duplicate_public_content"):
            classify([{"publish_source": {**source, "article": "other"}}])
        stages["package"]["firstRecordedAt"] = 0
        self.assertEqual(classify(), "archive_requires_owner_approval")
        del delivery["owner_launch_at"]
        with self.assertRaisesRegex(gate.PreflightBlocked, "launch_boundary_missing"):
            classify()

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
