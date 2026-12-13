"""Synthetic-only tests through the dormant worker and real local DOCX/RSS build."""
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from src import editorial_private_release as release, editorial_release_preflight as gate
from src.editorial_zen_core import Core, STAGES
from src.editorial_zen_cloud import STATE
from tests.test_editorial_publish import packaged, PREFIX as OLD
from tests.test_editorial_private_release import NOW, BOUNDARY

ARTICLE = "scheduled:legends:2026-12-08:14:00:prepare/legends/1"
PREFIX = "articles/" + gate.sha(ARTICLE.encode()) + "/"
DUE = "2026-12-08T11:00:00Z"


class SyntheticLedger:
    def __init__(self, *, additional_bad=False, images=7):
        self.reads = 0
        self.change_at = None
        self.data = {}
        for key, raw in packaged(images=images, original_graphics=True).items():
            self.data[key.replace(OLD, PREFIX)] = raw
        for name in ("manifest.json", "rss-article.json"):
            path = PREFIX + "delivery/" + name
            row = json.loads(self.data[path].replace(OLD.split("/")[1].encode(),
                                                     PREFIX.split("/")[1].encode()))
            row["article"] = ARTICLE
            self.data[path] = json.dumps(row).encode()
        core = Core(":memory:", clock=lambda: NOW)
        try:
            for article in ([ARTICLE.replace("14:00", "13:00"), ARTICLE] if additional_bad else [ARTICLE]):
                core.submit({"id": article.split("/")[0], "mode": "autonomous",
                             "releaseAt": DUE if article == ARTICLE else "2026-12-08T10:00:00Z",
                             "plan": {"items": [{"channel": "legends", "count": 1}],
                                      "day": None, "instructions": ""}})
                for stage in STAGES:
                    if stage == "images" and article == ARTICLE:
                        for slot in range(images):
                            row = json.loads(self.data[PREFIX + f"accepted/{slot}.json"])
                            core.register_image(article, slot, {
                                **row, "original_sha256": row["sha256"], "match_model": "fixture",
                                "perceptual_hash": row["sha256"][:16], "image_embedding": []})
                    checks = dict.fromkeys(gate.REQUIRED_QA, "passed") if stage == "qa" else {}
                    core.stage_result(article, stage, {"status": "passed", "checks": checks})
            self.ledger = core.db.serialize()
        finally:
            core.db.close()

    def read(self, path):
        if path == STATE:
            self.reads += 1
            changed = self.change_at is not None and self.reads >= self.change_at
            return self.ledger, "changed" if changed else "fixture"
        return self.data.get(path), None


class RunnerTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.repo, self.out = Path(work.name) / "repo", Path(work.name) / "checkout"
        self.site = {"site_url": "https://example.invalid", "publication_enabled": True,
                     "auto_release_enabled": True, "auto_release_active_channels": ["legends"]}
        self.policy = {"future_rss_delivery": {
            "project_launched": True, "currently_active": True,
            "automatic_rss_delivery_after_launch": True, "owner_launch_at": BOUNDARY}}
        for root in (self.repo, self.out):
            (root / "config").mkdir(parents=True)
            (root / "config/site.json").write_text(json.dumps(self.site))
            (root / "config/ai_revision_policy.json").write_text(json.dumps(self.policy))
        shutil.copy(gate.ROOT / "config/editorial_channels.json", self.out / "config")
        shutil.copytree(gate.ROOT / "src", self.out / "src", ignore=shutil.ignore_patterns("__pycache__"))

    def invoke(self, store, args=("--due",)):
        result = StringIO()
        with patch.object(gate, "ROOT", self.repo), \
                patch("src.editorial_zen_cloud.GitHubStore", return_value=store), \
                patch.object(sys, "argv", ["worker", *args, "--checkout", str(self.out)]), \
                redirect_stdout(result), tempfile.TemporaryFile(mode="w+") as log, redirect_stderr(log):
            code = release.main()
        return code, json.loads(result.getvalue())

    def test_scheduled_eight_images_and_recovery_with_real_build(self):
        store = SyntheticLedger(additional_bad=True, images=8)
        code, result = self.invoke(store)
        self.assertEqual((code, result["status"]), (0, "local_build_verified"), result)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["blocked_count"], 1)
        self.assertEqual(result["blocked_reasons"], ["manifest_missing"])
        self.assertFalse(result["publication_authorized"])
        self.assertEqual(len(result["files"]), 9)
        before = {name: (self.out / name).read_bytes() for name in result["files"]}
        self.assertEqual(result["file_sha256"], {name: gate.sha(raw) for name, raw in before.items()})
        code, replay = self.invoke(store, ("--article", ARTICLE))
        self.assertEqual((code, replay["status"]), (0, "existing_release_build_verified"), replay)
        self.assertEqual(replay["files"], [])
        self.assertEqual(replay["file_sha256"], {})
        self.assertEqual(before, {name: (self.out / name).read_bytes() for name in result["files"]})
        code, retry = self.invoke(store)
        self.assertEqual((code, retry["status"]), (0, "no_due_release"))
        self.assertEqual(retry["blocked_count"], 1)

    def test_mode_or_ledger_changed_before_staging_or_after_build(self):
        for change_at in (3, 4):
            store = SyntheticLedger()
            store.change_at = change_at
            code, result = self.invoke(store)
            self.assertEqual((code, result.get("reason")), (2, "release_ledger_changed"), result)
            self.assertNotIn("files", result)
            if change_at == 3:
                self.assertFalse((self.out / "content").exists())

    def test_scheduler_identity_cannot_diverge_from_plan(self):
        stages = {"package": {"firstRecordedAt": int(NOW.timestamp() * 1000)}}
        for article in (ARTICLE.replace("14:00", "14:01"), ARTICLE.replace("14:00", "24:00"),
                        ARTICLE.replace(":legends:", ":science:"), ARTICLE.replace("/1", "/2")):
            with self.subTest(article=article), self.assertRaisesRegex(gate.PreflightBlocked, "scheduled_"):
                release.plan_release(None, article, {"mode": "autonomous", "releaseAt": DUE},
                                     stages, {}, self.site, self.policy, [], now=NOW)

    def test_changed_feed_text_draft_cover_or_site_copy_is_not_verified(self):
        code, result = self.invoke(SyntheticLedger())
        self.assertEqual(code, 0, result)
        now = datetime.now(timezone.utc)
        record = release.load_index(self.out)[0]
        proposal = release.recovery_proposal(self.out, ARTICLE, [record], self.site, self.policy, now)
        for file, old, new in (("feeds/all.xml", "Тестовый абзац", "Изменённый абзац"),
                               ("feeds/legends.xml", "native-draft", "native"),
                               ("feeds/legends.xml", "image-00.jpg", "image-01.jpg"),
                               (f"legends/{record['slug']}/index.html", "Тестовый абзац", "Изменённый абзац")):
            path = self.out / "site" / file
            body = path.read_text(encoding="utf-8")
            self.assertIn(old, body)
            path.write_text(body.replace(old, new, 1), encoding="utf-8")
            with self.subTest(file=file, old=old), self.assertRaises(gate.PreflightBlocked):
                release.verify_built_release(proposal, self.out, self.site, self.policy, now)
            path.write_text(body, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
