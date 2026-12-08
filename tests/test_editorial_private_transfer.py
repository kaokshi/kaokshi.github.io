"""Synthetic release transfer tests: no production storage or model access."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src import editorial_private_transfer as transfer
from src import editorial_release_preflight as gate
from tests.test_editorial_release_preflight import ARTICLE, PREFIX, Store, fixture


def prepared():
    data, stages, images = fixture()
    namespace = gate.sha(ARTICLE.encode())
    files = [f"content/assets/science/{namespace}/image-{i:02d}.jpg" for i in range(7)]
    paths = ["/" + name.removeprefix("content/") for name in files]
    body = "<h1>Fixture</h1><p>" + "x" * 4200 + "</p>" + "".join(
        f'<figure><img src="{path}" alt=""></figure>' for path in paths)
    rebuilt = {"body_html": body, "image_paths": paths, "image_files": files}
    path = PREFIX + "delivery/rss-article.json"
    data[path] = json.dumps({**json.loads(data[path]), **rebuilt}).encode()
    path = PREFIX + "delivery/manifest.json"
    data[path] = json.dumps({**json.loads(data[path]), "chars_without_spaces": 4200}).encode()
    with patch("src.editorial_dzen_feed.jpeg_size", return_value=(1440, 810)), \
         patch("src.editorial_private_transfer.jpeg_size", return_value=(1440, 810)):
        return transfer.prepare(Store(data), ARTICLE, stages, images,
                                render=lambda *a, **k: rebuilt,
                                text_hash=lambda word: "a" * 64)


def real_fixture(*, raw_fixture=False):
    # Entirely synthetic DOCX and JPEG bytes, never channel content.
    from io import BytesIO
    from docx import Document
    from PIL import Image
    from src.editorial_rss_body import rss_article
    data, stages, images = fixture()
    doc = Document()
    doc.add_heading("Fixture", 0)
    doc.add_heading("Оглавление", 1)
    headings = [f"Fixture heading {i}" for i in range(6)]
    for heading in headings:
        doc.add_paragraph(heading, "Caption")
    rows = []
    for i in range(7):
        output = BytesIO()
        Image.new("RGB", (800, 700), (i * 31, 40, 100)).save(output, format="JPEG")
        raw = output.getvalue()
        if i:
            doc.add_heading(headings[i - 1], 2)
        doc.add_picture(BytesIO(raw))
        doc.add_paragraph("x" * 600)
        filename = f"image-{i:02d}.jpg"
        data[PREFIX + "science/images/" + filename] = raw
        images[i] = {"sha256": gate.sha(raw)}
        rows.append({"file": filename, "sha256": gate.sha(raw)})
    output = BytesIO()
    doc.save(output)
    word = output.getvalue()
    text_hash = gate.document_text_hash(word)
    rebuilt = rss_article(word, 7, "science", rows, namespace=gate.sha(ARTICLE.encode()))
    length, issue = transfer.check_article_length(rebuilt["body_html"])
    assert issue is None
    data[PREFIX + "delivery/article.docx"] = word
    data[PREFIX + "delivery/manifest.json"] = json.dumps({
        "article": ARTICLE, "publication_authorized": False, "images": 7,
        "text_sha256": text_hash, "sha256": gate.sha(word),
        "chars_without_spaces": length}).encode()
    data[PREFIX + "delivery/rss-article.json"] = json.dumps({
        **rebuilt, "article": ARTICLE, "source_docx_sha256": gate.sha(word)}).encode()
    for path in list(data):
        if path.startswith(PREFIX + "quality/"):
            row = json.loads(data.pop(path))
            row["text_sha256"] = text_hash
            raw = json.dumps(row).encode()
            data[PREFIX + "quality/" + gate.sha(raw) + ".json"] = raw
    if raw_fixture:
        return data, stages, images
    return transfer.prepare(Store(data), ARTICLE, stages, images)


class PrivateTransferTest(unittest.TestCase):
    def test_prepared_record_is_held_and_cannot_publish(self):
        receipt, files = prepared()
        transfer.verify_bundle(receipt, files)
        key = next(k for k in files if k.startswith("content/articles/"))
        record = json.loads(files[key])
        self.assertEqual(record["status"], "review_pending")
        self.assertTrue(record["release_hold"])
        self.assertIs(record["publication_authorized"], False)
        self.assertEqual(len(record["image_files"]), 7)
        self.assertEqual(len(receipt["files"]), 8)

    def test_real_docx_jpeg_to_isolated_site_and_rss(self):
        from datetime import datetime, timezone
        from xml.etree import ElementTree as ET
        from src import build
        receipt, files = real_fixture()
        with TemporaryDirectory() as folder:
            result = transfer.stage_bundle(folder, receipt, files)
            root = Path(folder) / result["bundle_id"]
            config = root / "config"
            config.mkdir()
            (config / "site.json").write_text(json.dumps({
                "publication_enabled": True, "site_url": "https://example.invalid"
            }))
            now = datetime(2026, 12, 8, tzinfo=timezone.utc)
            with patch.object(build, "BASE", root), \
                 patch.object(build, "ARTICLES", root / "content/articles"), \
                 patch.object(build, "OUT", root / "site"):
                build.build(now=now)
                feed = root / "site/feeds/science.xml"
                self.assertEqual(len(ET.parse(feed).findall("./channel/item")), 0)
                # Synthetic positive control in scratch ONLY. No actual authorization.
                record_path = next((root / "content/articles").glob("*.json"))
                row = json.loads(record_path.read_text())
                row.update(status="approved", publication_authorized=True,
                           release_hold=False, publish_at=now.isoformat(),
                           release_mode="fixture_only")
                record_path.write_text(json.dumps(row))
                build.build(now=now)
                items = ET.parse(feed).findall("./channel/item")
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0].findtext("category"), "native-draft")
                self.assertEqual(len(ET.parse(root / "site/feeds/all.xml").findall("./channel/item")), 1)
                self.assertEqual(len(list((root / "site/assets").rglob("*.jpg"))), 7)

    def test_retry_is_idempotent(self):
        receipt, files = prepared()
        with TemporaryDirectory() as folder:
            first = transfer.stage_bundle(folder, receipt, files)
            second = transfer.stage_bundle(folder, receipt, files)
            self.assertEqual(first["status"], "staged")
            self.assertEqual(second["status"], "already_staged")
            self.assertEqual(first["bundle_id"], second["bundle_id"])

    def test_concurrent_retry_creates_one_bundle(self):
        receipt, files = prepared()
        with TemporaryDirectory() as folder:
            with ThreadPoolExecutor(max_workers=4) as executor:
                results = list(executor.map(
                    lambda _: transfer.stage_bundle(folder, receipt, files), range(4)))
            self.assertEqual(sorted(r["status"] for r in results),
                             ["already_staged"] * 3 + ["staged"])
            self.assertEqual(len(list(Path(folder).iterdir())), 1)

    def test_failure_before_commit_leaves_no_ready_bundle(self):
        receipt, files = prepared()
        with TemporaryDirectory() as folder:
            with patch("src.editorial_private_transfer.os.rename", side_effect=OSError("fixture")):
                with self.assertRaises(OSError):
                    transfer.stage_bundle(folder, receipt, files)
            self.assertEqual(list(Path(folder).iterdir()), [])
            self.assertEqual(transfer.stage_bundle(folder, receipt, files)["status"], "staged")

    def test_corrupted_existing_bundle_is_never_overwritten(self):
        receipt, files = prepared()
        with TemporaryDirectory() as folder:
            first = transfer.stage_bundle(folder, receipt, files)
            target = Path(folder) / first["bundle_id"] / "receipt.json"
            target.write_bytes(b"fixture corruption")
            with self.assertRaisesRegex(gate.PreflightBlocked, "transfer_target_conflict"):
                transfer.stage_bundle(folder, receipt, files)
            self.assertEqual(target.read_bytes(), b"fixture corruption")

    def test_digest_change_and_path_traversal_are_rejected(self):
        receipt, files = prepared()
        key = next(k for k in files if k.endswith(".jpg"))
        with self.assertRaisesRegex(gate.PreflightBlocked, "transfer_bundle_integrity_mismatch"):
            transfer.verify_bundle(receipt, {**files, key: b"changed"})
        changed = {**files, "../outside": b"fixture"}
        forged = {**receipt, "files": {k: gate.sha(v) for k, v in changed.items()}}
        with self.assertRaisesRegex(gate.PreflightBlocked, "transfer_record_invalid"):
            transfer.verify_bundle(forged, changed)

    def test_repository_is_not_a_scratch_target(self):
        receipt, files = prepared()
        with self.assertRaisesRegex(gate.PreflightBlocked, "scratch_inside_repository"):
            transfer.stage_bundle(gate.ROOT / "content", receipt, files)

    def test_forged_authorization_is_rejected(self):
        receipt, files = prepared()
        key = next(k for k in files if k.endswith(".json"))
        record = json.loads(files[key])
        record["publication_authorized"] = True
        changed = {**files, key: transfer.canonical_json(record)}
        forged = {**receipt, "files": {k: gate.sha(v) for k, v in changed.items()}}
        with self.assertRaisesRegex(gate.PreflightBlocked, "transfer_record_invalid"):
            transfer.verify_bundle(forged, changed)


if __name__ == "__main__":
    unittest.main()
