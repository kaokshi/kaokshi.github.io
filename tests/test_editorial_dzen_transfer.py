"""Synthetic fixtures only: verify no Word layout or embedded media leaks into copy."""
import io
import json
from html.parser import HTMLParser
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile
from docx import Document
from PIL import Image
from src.editorial_package import add_word_hyperlink
from src.editorial_dzen_transfer import transfer_zip
from src.editorial_memory import digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
from dzen_transfer_delivery import deliver_transfer_documents
from src.editorial_zen_core import STAGES


def fixture():
    doc = Document()
    doc.add_heading("Synthetic fixture title", 0)
    doc.add_heading("Оглавление", 1)
    doc.add_paragraph("Synthetic contents", "Caption")
    for slot in range(7):
        if slot:
            doc.add_heading(f"Synthetic heading {slot}", 2)
        pic = io.BytesIO()
        Image.new("RGB", (80, 60), (slot*20, 40, 90)).save(pic, "JPEG")
        pic.seek(0)
        doc.add_picture(pic)
        doc.add_paragraph(f"Synthetic paragraph {slot}")
        doc.add_paragraph("Second paragraph")
    p = doc.add_paragraph("Synthetic CTA ")
    add_word_hyperlink(p, "Synthetic link", "https://example.com/")
    raw = io.BytesIO()
    doc.save(raw)
    return raw.getvalue()


class TransferTest(unittest.TestCase):
    def test_exact_paragraphs_and_original_jpegs_separate_from_clipboard(self):
        word = fixture()
        data = transfer_zip(word, 7)
        self.assertEqual(data, transfer_zip(word, 7))
        with ZipFile(io.BytesIO(data)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.read("Статья для просмотра.docx"), word)
            m = json.loads(z.read("manifest.json"))
            doc = Document(io.BytesIO(word))
            self.assertEqual([b["text"] for b in m["blocks"] if b["kind"] != "image"],
                             [p.text for p in doc.paragraphs if p.text])
            self.assertEqual(len([b for b in m["blocks"] if b["kind"] == "image"]), 7)
            for b in m["blocks"]:
                if b["kind"] == "image":
                    self.assertEqual(digest(z.read(b["file"])), b["sha256"])
                else:
                    self.assertNotIn("<img", b["html"])
                    self.assertNotIn("style=", b["html"])
            html = z.read("Перенос в Дзен.html").decode()
            self.assertNotIn("data:image", html)
            self.assertIn('href="https://example.com/"', html)
            self.assertIn('<p><strong>Synthetic heading 1</strong></p>', html)
            self.assertIn('<p>Synthetic paragraph 1</p><p>Second paragraph</p>', html)
            self.assertFalse(m["live_dzen_verified"])
        with self.assertRaisesRegex(ValueError, "block_count_invalid"):
            transfer_zip(word, 8)

    def test_legacy_verified_docx_delivered_as_zip_only_once(self):
        job = "agent:00000000-0000-4000-8000-000000000001"
        article = job+"/legends/1"
        prefix = "articles/"+digest(article)+"/delivery/"
        word = fixture()
        class Store:
            def __init__(self):
                self.data = {prefix+"article.docx": word, prefix+"manifest.json": json.dumps({
                    "article": article, "sha256": digest(word), "images": 7,
                    "publication_authorized": False}).encode()}
            def read(self, key):
                v = self.data.get(key)
                return v, digest(v) if v is not None else None
            def immutable(self, key, value):
                if key in self.data and self.data[key] != value:
                    raise AssertionError("immutable conflict")
                self.data[key] = value
            def write(self, key, value, revision):
                self.data[key] = value
        store = Store()
        calls = []
        def send(token, owner, name, data):
            self.assertEqual(name, "legends-1-dzen-v3.zip")
            with ZipFile(io.BytesIO(data)) as z:
                self.assertIsNone(z.testzip())
            calls.append(name)
            return 1
        articles = [{"id": article, "stages": [{"id": s, "status": "passed"} for s in STAGES]}]
        self.assertEqual(deliver_transfer_documents(store, articles, job, "123:fixture", "123", send=send)["sent"], 1)
        self.assertEqual(deliver_transfer_documents(store, articles, job, "123:fixture", "123", send=send)["alreadySent"], 1)
        self.assertEqual(len(calls), 1)
