"""Offline positive and negative controls for the post-launch RSS proposal."""
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from copy import deepcopy
from xml.etree import ElementTree as ET

from src import build
from src import editorial_private_release as release
from src import editorial_private_release_record as proof
from src import editorial_release_preflight as gate
from tests.test_editorial_private_transfer import real_fixture
from tests.test_editorial_release_preflight import Store, fixture
from tests.test_editorial_publish import ARTICLE, PREFIX, packaged

NOW = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
BOUNDARY = "2026-12-07T12:00:00+00:00"


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.data = dict(packaged(original_graphics=True))
        _, self.stages, self.images = fixture()
        for slot in self.images:
            row = json.loads(self.data[PREFIX + f"accepted/{slot}.json"])
            self.images[slot] = {"sha256": row["sha256"], "original_sha256": row["sha256"]}
        self.stages["package"]["firstRecordedAt"] = int(NOW.timestamp() * 1000) - 1000
        self.site = {"site_url": "https://example.invalid", "publication_enabled": True,
                     "auto_release_enabled": True, "auto_release_active_channels": ["legends"]}
        self.policy = {"future_rss_delivery": {
            "project_launched": True, "currently_active": True,
            "automatic_rss_delivery_after_launch": True, "owner_launch_at": BOUNDARY}}
        self.plan = {"mode": "autonomous", "releaseAt": "2026-12-08T11:00:00+00:00"}

    def propose(self, existing=()):
        return release.plan_release(Store(self.data), ARTICLE, self.plan, self.stages,
                                    self.images, self.site, self.policy, existing, now=NOW)

    def _manifest(self):
        return json.loads(self.data[PREFIX + "delivery/manifest.json"])

    def _set_manifest(self, manifest):
        self.data[PREFIX + "delivery/manifest.json"] = json.dumps(manifest).encode()

    def _proof_path(self, key, pin):
        return PREFIX + (f"reports/{pin}/legends/text-qa.json" if key == "text_qa_sha256"
                         else f"quality/{pin}.json")

    def _update_image(self, changes, *, slot=0, accepted_only=False):
        for suffix in (f"accepted/{slot}.json", f"legends/images/image-{slot:02d}.json"):
            path = PREFIX + suffix
            self.data[path] = json.dumps({**json.loads(self.data[path]), **changes}).encode()
            if accepted_only:
                return

    def _licensed(self):
        self._update_image({"kind": "photo", "source": "Wikimedia Commons",
                            "license": "CC-BY-SA-4.0", "source_page": "https://example.invalid/still",
                            "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
                            "attribution": "Synthetic author", "rights_status": "license_metadata_verified",
                            "asset_url": "https://private.invalid/omitted"})

    def test_legacy_non_authorizing_fixture_cannot_be_promoted(self):
        from tests.test_editorial_release_preflight import ARTICLE as legacy
        data, stages, images = real_fixture(raw_fixture=True)
        stages["package"]["firstRecordedAt"] = self.stages["package"]["firstRecordedAt"]
        with self.assertRaisesRegex(gate.PreflightBlocked, "automatic_manifest_required"):
            release.plan_release(Store(data), legacy, self.plan, stages, images,
                                 {**self.site, "auto_release_active_channels": ["science"]},
                                 self.policy, [], now=NOW)

    def test_no_missing_or_corrupted_pin_can_fall_back_to_another_report(self):
        original = self.data.copy()
        for key in ("text_qa_sha256", "quality_sha256", "title_sha256"):
            for value in (None, "bad", "a" * 64):
                self.data = original.copy()
                manifest = self._manifest()
                if value is None:
                    del manifest[key]
                else:
                    manifest[key] = value
                self._set_manifest(manifest)
                with self.subTest(key=key, value=value), self.assertRaises(gate.PreflightBlocked):
                    self.propose()
        for key in ("quality_sha256", "text_qa_sha256"):
            self.data = original.copy()
            path = self._proof_path(key, self._manifest()[key])
            self.data[path] += b" "
            with self.subTest(digest=key), self.assertRaises(gate.PreflightBlocked):
                self.propose()

    def test_clean_report_for_other_version_or_unresolved_findings_is_not_enough(self):
        original = self.data.copy()
        for key, changes in (
            ("text_qa_sha256", {"text_sha256": "f" * 64}),
            ("text_qa_sha256", {"fact_issues": ["fixture"]}),
            ("text_qa_sha256", {"editorial_issues": ["fixture"]}),
            ("quality_sha256", {"text_sha256": "f" * 64}),
            ("quality_sha256", {"source_markdown_sha256": "f" * 64}),
            ("quality_sha256", {"image_sha256": [r["sha256"] for r in reversed(list(self.images.values()))]}),
            ("quality_sha256", {"contact_sheet": {"reviewed_set_matches": False}}),
            ("quality_sha256", {"photo_rights_review": {"status": "pending"}}),
        ):
            self.data = original.copy()
            manifest = self._manifest()
            row = json.loads(self.data[self._proof_path(key, manifest[key])])
            raw = json.dumps({**row, **changes}).encode()
            manifest[key] = gate.sha(raw)
            self.data[self._proof_path(key, manifest[key])] = raw
            self._set_manifest(manifest)
            with self.subTest(key=key, changed=list(changes)), self.assertRaises(gate.PreflightBlocked):
                self.propose()

    def test_missing_and_contradictory_evidence_block_each_image(self):
        self._licensed()
        original = self.data.copy()
        for field, value in (("source", None), ("source_page", None), ("attribution", " "),
                             ("license_url", "https://example.invalid/terms"),
                             ("license_url", None), ("license", None),
                             ("source_page", "https://example.invalid/?access=private"),
                             ("rights_status", "not_checked"), ("rights_status", "rights_review_pending"),
                             ("ai_generated", True)):
            self.data = original.copy()
            self._update_image({field: value})
            with self.subTest(field=field, value=value), self.assertRaises(gate.PreflightBlocked):
                self.propose()
        self.data = original.copy()
        self._update_image({"source": "different"}, accepted_only=True)
        with self.assertRaisesRegex(gate.PreflightBlocked, "image_provenance_mismatch"):
            self.propose()
        self.data = original.copy()
        self.images[3]["sha256"] = "0" * 64
        with self.assertRaisesRegex(gate.PreflightBlocked, "ledger_image_digest_mismatch"):
            self.propose()

    def test_sealed_proposal_keeps_safe_credits_without_listing_private_history(self):
        self._licensed()
        with patch.object(Store, "list", side_effect=AssertionError("unexpected list")):
            result = self.propose()
        row = json.loads(result["files"][result["index"]])
        self.assertNotIn("private.invalid", json.dumps(row))
        self.assertNotIn("model", row["image_sources"][0])
        self.assertEqual(row["image_sources"][0]["attribution"], "Synthetic author")
        evidence = row["private_release_record"]
        self.assertEqual(evidence["text_qa_sha256"], self._manifest()["text_qa_sha256"])
        self.assertEqual(evidence["quality_report_sha256"], [self._manifest()["quality_sha256"]])
        with TemporaryDirectory() as folder:
            release.stage_checkout(result, folder)
            self.assertTrue(proof.validate(row, folder, self.site, self.policy, NOW))
            for path, key, value in (("private_release_record", "text_qa_sha256", "a" * 64),
                                     ("private_release_record", "quality_report_sha256", ["b" * 64]),
                                     ("ai_checks", "report_ref", "private-store:wrong"),
                                     ("image_sources", "attribution", None),
                                     ("image_sources", "source", None)):
                changed = deepcopy(row)
                target = changed[path] if isinstance(changed[path], dict) else changed[path][0]
                target[key] = value
                changed["private_release_record"]["record_sha256"] = proof.record_digest(changed)
                with self.subTest(path=path, key=key):
                    self.assertFalse(proof.validate(changed, folder, self.site, self.policy, NOW))
            row["private_release_record"]["package_completed_at_ms"] -= 1
            self.assertFalse(proof.validate(row, folder, self.site, self.policy, NOW))

    def test_manual_mode_prelaunch_slots_and_fractional_boundaries_are_held_before_storage(self):
        with patch.object(Store, "read", side_effect=AssertionError("unexpected read")):
            for mode in ("manual", "semi_autonomous", None):
                self.plan["mode"] = mode
                self.assertEqual(self.propose()["status"], "manual_release_required")
            self.plan.update(mode="autonomous", releaseAt="2026-12-07T11:59:59Z")
            self.assertEqual(self.propose()["status"], "archive_requires_owner_approval")
            self.plan["releaseAt"] = "2026-12-08T12:00:00Z"
            self.policy["future_rss_delivery"]["owner_launch_at"] = "2026-12-08T11:59:59.000001Z"
            self.assertEqual(self.propose()["status"], "archive_requires_owner_approval")
        self.policy["future_rss_delivery"]["owner_launch_at"] = "2026-12-08T14:59:59+03:00"
        self.assertEqual(self.propose()["status"], "release_proposed")

    def test_existing_asset_in_other_article_stops_duplicate_release(self):
        prior = {"image_sources": [{"sha256": self.images[2]["original_sha256"]}]}
        with self.assertRaisesRegex(gate.PreflightBlocked, "duplicate_public_image"):
            self.propose([prior])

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
        self._licensed()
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
                for feed in ("all", "legends"):
                    raw = (root / f"site/feeds/{feed}.xml").read_text(encoding="utf-8")
                    self.assertIn("Synthetic author", raw)
                    self.assertIn("https://creativecommons.org/licenses/by-sa/4.0/", raw)
                    self.assertNotIn("private.invalid", raw)
                # Changes must not silently downgrade automatic to manual approval.
                path = root / result["index"]
                row = json.loads(path.read_bytes())
                for mutation in ({"title": row["title"] + " changed"}, {"release_mode": "fixture"}):
                    path.write_text(json.dumps({**row, **mutation}))
                    build.build(now=NOW)
                    self.assertEqual(len(ET.parse(root / "site/feeds/legends.xml").findall("./channel/item")), 0)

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
