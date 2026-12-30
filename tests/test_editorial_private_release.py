"""Offline positive and negative controls for the post-launch RSS proposal."""
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from src import build
from src import editorial_private_release as release
from src import editorial_private_release_record as proof
from src import editorial_release_preflight as gate
from tests.test_editorial_private_transfer import real_fixture
from tests.test_editorial_release_preflight import ARTICLE, Store

NOW = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
BOUNDARY = "2026-12-07T12:00:00+00:00"


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.data, self.stages, self.images = real_fixture(raw_fixture=True)
        self.stages["package"]["firstRecordedAt"] = int(NOW.timestamp() * 1000) - 1000
        self.site = {"site_url": "https://example.invalid", "publication_enabled": True,
                     "auto_release_enabled": True, "auto_release_active_channels": ["science"]}
        self.policy = {"future_rss_delivery": {
            "project_launched": True, "currently_active": True,
            "automatic_rss_delivery_after_launch": True, "owner_launch_at": BOUNDARY}}
        self.plan = {"releaseAt": "2026-12-08T11:00:00+00:00"}

    def propose(self, existing=()):
        return release.plan_release(Store(self.data), ARTICLE, self.plan, self.stages,
                                    self.images, self.site, self.policy, existing, now=NOW)

    def test_disabled_does_not_read_store(self):
        self.site["publication_enabled"] = False
        with patch.object(Store, "read", side_effect=AssertionError("unexpected read")):
            self.assertEqual(self.propose()["status"], "launch_disabled")

    def test_archive_and_future_schedule_are_held(self):
        self.plan["releaseAt"] = "2026-12-08T13:00:00+00:00"
        self.assertEqual(self.propose()["status"], "release_not_due")
        self.stages["package"]["firstRecordedAt"] = 0
        self.assertEqual(self.propose()["status"], "archive_requires_owner_approval")

    def test_missing_launch_timestamp_blocks(self):
        del self.policy["future_rss_delivery"]["owner_launch_at"]
        with self.assertRaisesRegex(gate.PreflightBlocked, "launch_boundary_missing"):
            self.propose()

    def test_duplicate_and_conflicting_public_record(self):
        result = self.propose()
        row = json.loads(result["files"][result["index"]])
        self.assertEqual(self.propose([row])["status"], "already_transferred")
        row["publish_source"]["package_sha256"] = "f" * 64
        with self.assertRaisesRegex(gate.PreflightBlocked, "public_article_version_conflict"):
            self.propose([row])

    def test_real_proposal_through_final_site_gate_and_exact_feed(self):
        result = self.propose()
        self.assertEqual(result["status"], "release_proposed")
        with TemporaryDirectory() as folder:
            root = Path(folder)
            release.stage_checkout(result, root)
            cfg = root / "config"
            cfg.mkdir()
            (cfg / "site.json").write_text(json.dumps(self.site))
            (cfg / "ai_revision_policy.json").write_text(json.dumps(self.policy))
            with patch.object(build, "BASE", root), patch.object(build, "ARTICLES", root / "content/articles"), patch.object(build, "OUT", root / "site"):
                build.build(now=NOW)
                self.assertEqual(release.verify_built_release(result, root, self.site,
                                                               self.policy, NOW)["status"],
                                 "local_build_verified")
                # Mutating the actual record after verification must remove it from RSS.
                path = root / result["index"]
                row = json.loads(path.read_bytes())
                row["title"] += " changed"
                path.write_text(json.dumps(row))
                build.build(now=NOW)
                self.assertEqual(len(ET.parse(root / "site/feeds/science.xml").findall("./channel/item")), 0)

    def test_changed_asset_blocks_final_guard(self):
        result = self.propose()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            release.stage_checkout(result, root)
            row = json.loads(result["files"][result["index"]])
            self.assertTrue(proof.validate(row, root, self.site, self.policy, NOW))
            (root / row["image_files"][0]).write_bytes(b"fixture corruption")
            self.assertFalse(proof.validate(row, root, self.site, self.policy, NOW))

    def test_existing_release_recovery_never_changes_bytes_or_publication_date(self):
        result = self.propose()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            release.stage_checkout(result, root)
            cfg = root / "config"
            cfg.mkdir()
            (cfg / "site.json").write_text(json.dumps(self.site))
            (cfg / "ai_revision_policy.json").write_text(json.dumps(self.policy))
            later = datetime(2026, 12, 8, 14, tzinfo=timezone.utc)
            existing = release.load_index(root)
            recovered = release.recovery_proposal(root, ARTICLE, existing, self.site, self.policy, later)
            self.assertEqual(recovered["status"], "already_transferred")
            self.assertEqual(recovered["files"], result["files"])
            with patch.object(build, "BASE", root), patch.object(build, "ARTICLES", root / "content/articles"), patch.object(build, "OUT", root / "site"):
                build.build(now=later)
                self.assertEqual(release.verify_built_release(recovered, root, self.site,
                                                               self.policy, later)["status"],
                                 "local_build_verified")
            self.assertEqual(json.loads((root / result["index"]).read_bytes())["publish_at"],
                             NOW.isoformat())
            asset = next(k for k in recovered["files"] if k.endswith(".jpg"))
            (root / asset).write_bytes(b"fixture corruption")
            with self.assertRaisesRegex(gate.PreflightBlocked, "existing_release_not_verified"):
                release.recovery_proposal(root, ARTICLE, existing, self.site, self.policy, later)

    def test_conflict_never_overwrites_or_partially_stages(self):
        result = self.propose()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / result["index"]
            path.parent.mkdir(parents=True)
            path.write_bytes(b"existing")
            with self.assertRaisesRegex(gate.PreflightBlocked, "release_checkout_conflict"):
                release.stage_checkout(result, root)
            self.assertEqual(path.read_bytes(), b"existing")
            self.assertFalse((root / "content/assets").exists())


if __name__ == "__main__":
    unittest.main()
