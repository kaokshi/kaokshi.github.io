"""Synthetic layout-only regression fixtures; never use production content."""
import io
import json
from unittest.mock import patch
from pathlib import Path
import sys
import unittest
from docx import Document
from docx.shared import Pt
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
from layout_repair import repair_word, visible_signature, process, REQUEST
from src.editorial_memory import digest, json_bytes
from src.editorial_zen_core import STAGES, CoreBlocked
from src.editorial_package import assert_compact_word_layout, add_word_hyperlink


class RepairTest(unittest.TestCase):
    def test_legacy_word_only_delivery_is_repaired_and_not_resent(self):
        job = "agent:00000000-0000-4000-8000-000000000001"
        article = job + "/legends/1"
        prefix = "articles/" + digest(article) + "/delivery/"
        now = 1796000000000
        doc = Document()
        doc.add_heading("Synthetic fixture", 0)
        for i in range(7):
            picture = io.BytesIO()
            Image.new("RGB", (80, 60), (i * 20, 40, 90)).save(picture, "JPEG")
            picture.seek(0)
            doc.add_picture(picture)
            doc.add_paragraph("Synthetic text " + str(i))
        raw = io.BytesIO()
        doc.save(raw)
        old = raw.getvalue()
        class Store:
            def __init__(self):
                self.data = {}
            def read(self, key):
                value = self.data.get(key)
                return value, digest(value) if value is not None else None
            def write(self, key, value, revision):
                self.data[key] = value
            def immutable(self, key, value):
                if key in self.data:
                    if self.data[key] != value:
                        raise AssertionError("immutable conflict")
                else:
                    self.data[key] = value
        store = Store()
        store.data.update({
            REQUEST: json_bytes({"schema": "zen-core/layout-repair-v1", "jobId": job,
                                 "confirm": True, "issuedAt": now, "expiresAt": now + 60000}),
            prefix + "article.docx": old,
            prefix + "manifest.json": json_bytes({"article": article, "sha256": digest(old),
                                                   "images": 7, "publication_authorized": False}),
            prefix + "telegram.json": json_bytes({"status": "sent", "sha256": digest(old), "message_id": 1}),
        })
        calls = []
        def send(token, owner, filename, data):
            calls.append(filename)
            self.assertEqual(visible_signature(Document(io.BytesIO(data))), visible_signature(doc))
            return 2
        with patch("layout_repair.CloudCore") as cloud:
            cloud.return_value.access.return_value = [{"id": article, "stages": [
                {"id": stage, "status": "passed"} for stage in STAGES]}]
            result = process(store, "123:fixture", "123", clock=lambda: now, send=send)
            self.assertEqual((result["sent"], result["legacyWordOnly"], result["archivesRepaired"]), (1, 1, 0))
            repaired = json.loads(store.data[prefix + "layout-v2/manifest.json"])
            self.assertEqual(repaired["dzen_zip_status"], "legacy_source_not_present")
            self.assertNotIn("dzen_zip_sha256", repaired)
            self.assertEqual(store.data[prefix + "article.docx"], old)
            again = process(store, "123:fixture", "123", clock=lambda: now, send=send)
            self.assertEqual((again["sent"], again["alreadySent"]), (0, 1))
            self.assertEqual(len(calls), 1)
            store.data[prefix + "manifest.json"] = json_bytes({"article": article, "sha256": digest(old),
                                                                "images": 8, "publication_authorized": False})
            with self.assertRaisesRegex(CoreBlocked, "layout_repair_source_image_count_invalid"):
                process(store, "123:fixture", "123", clock=lambda: now, send=send)

    def test_existing_word_retains_text_links_images_and_style(self):
        doc = Document()
        doc.add_heading("Synthetic fixture title", 0)
        doc.add_heading("Synthetic heading", 2)
        pic = io.BytesIO()
        Image.new("RGB", (80, 60), (30, 50, 80)).save(pic, "JPEG")
        pic.seek(0)
        doc.add_picture(pic)
        p = doc.add_paragraph("Synthetic text. ")
        p.paragraph_format.space_after = Pt(24)
        p.paragraph_format.first_line_indent = Pt(10)
        add_word_hyperlink(p, "Synthetic link", "https://example.com/")
        initial = visible_signature(doc)
        raw = io.BytesIO()
        doc.save(raw)
        fixed = Document(io.BytesIO(repair_word(raw.getvalue())))
        self.assertEqual(visible_signature(fixed), initial)
        assert_compact_word_layout(fixed)


if __name__ == "__main__":
    unittest.main()
