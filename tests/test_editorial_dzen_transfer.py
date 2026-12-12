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
from src.editorial_dzen_transfer import transfer_zip, single_article_html
from src.editorial_memory import digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
from dzen_transfer_delivery import deliver_transfer_documents, deliver_single_articles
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
    def test_table_cannot_be_silently_dropped(self):
        doc = Document(io.BytesIO(fixture()))
        doc.add_table(rows=1, cols=1)
        raw = io.BytesIO()
        doc.save(raw)
        with self.assertRaisesRegex(ValueError, "unsupported_table"):
            single_article_html(raw.getvalue(), 7)

    def test_legends_html_omits_only_decorative_word_image_labels(self):
        doc = Document(io.BytesIO(fixture()))
        image = next(p for p in doc.paragraphs if p._p.xpath(".//a:blip"))
        optional = doc.add_paragraph("ИИ-иллюстрация", "Caption")
        image._p.addnext(optional._p)
        required = doc.add_paragraph("Обязательная маркировка теста", "Caption")
        optional._p.addnext(required._p)
        raw = io.BytesIO()
        doc.save(raw)
        word = raw.getvalue()
        html = single_article_html(word, 7, channel="legends").decode()
        self.assertNotIn("ИИ-иллюстрация", html)
        self.assertIn("Обязательная маркировка теста", html)
        self.assertEqual(html.count("data:image/jpeg;base64,"), 7)
        self.assertIn("ИИ-иллюстрация", single_article_html(word, 7, channel="cinema").decode())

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

    def test_single_article_retains_all_content_and_images_in_one_file(self):
        from base64 import b64decode
        import re
        word = fixture()
        html = single_article_html(word, 7)
        self.assertEqual(html, single_article_html(word, 7))
        text = html.decode()
        body = text.split('<main id="article">', 1)[1].split("</main>", 1)[0]
        self.assertEqual(body.count("<img "), 7)
        self.assertIn("<h1>Synthetic fixture title</h1>", body)
        self.assertIn('<p><strong>Synthetic heading 1</strong></p><img ', body)
        self.assertIn('<p>Synthetic paragraph 1</p><p>Second paragraph</p>', body)
        self.assertIn('href="https://example.com/"', body)
        self.assertNotIn("style=", body)
        self.assertNotIn("<p></p>", body)
        with ZipFile(io.BytesIO(transfer_zip(word, 7))) as z:
            self.assertEqual([digest(b64decode(v)) for v in re.findall(r'data:image/jpeg;base64,([A-Za-z0-9+/=]+)', body)],
                             [digest(z.read(f"images/{i:02d}.jpg")) for i in range(7)])
        self.assertIn("range.selectNodeContents(article)", text)
        self.assertIn("content.innerHTML", text)
        self.assertIn("Скопировать всю статью", text)

    def test_single_article_offers_the_same_jpegs_for_the_editor_button(self):
        word = fixture()
        text = single_article_html(word, 7).decode()
        # The single file must still let the owner upload the very same JPEGs
        # with the editor's image button when it refuses embedded images.
        self.assertIn("Файлы JPEG", text)
        self.assertIn('id="imageList"', text)
        self.assertIn('a.download=name', text)
        self.assertIn('String(i).padStart(2,"0")+".jpg"', text)
        # The download list lives outside the copied article, so the clipboard
        # payload stays a clean Dzen fragment.
        self.assertLess(text.index('<main id="article">'), text.index('<section id="images">'))
        self.assertLess(text.index('</main>'), text.index('<section id="images">'))
        with ZipFile(io.BytesIO(transfer_zip(word, 7))) as z:
            names = sorted(n for n in z.namelist() if n.startswith("images/"))
            self.assertEqual(len(names), 7)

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

    def test_nine_articles_are_delivered_once_each(self):
        job = "agent:00000000-0000-4000-8000-000000000009"
        word = fixture()
        class Store:
            def __init__(self):
                self.data = {}
                for n in range(1, 10):
                    aid = job + f"/legends/{n}"
                    prefix = "articles/"+digest(aid)+"/delivery/"
                    self.data[prefix+"article.docx"] = word
                    self.data[prefix+"manifest.json"] = json.dumps({
                        "article": aid, "sha256": digest(word), "images": 7,
                        "publication_authorized": False}).encode()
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
            calls.append(name)
            return 1
        articles = [{"id": job+f"/legends/{n}", "stages": [{"id": s, "status": "passed"} for s in STAGES]}
                    for n in range(1, 10)]
        result = deliver_single_articles(store, articles, job, "123:fixture", "123", send=send)
        self.assertEqual(result["sent"], 9)
        self.assertEqual(len(calls), 9)
        self.assertEqual(calls[-1], "legends-9-article-v4.html")
        again = deliver_single_articles(store, articles, job, "123:fixture", "123", send=send)
        self.assertEqual(again["alreadySent"], 9)
        self.assertEqual(len(calls), 9)

    def test_one_file_delivery_is_independently_deduplicated(self):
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
            self.assertEqual(name, "legends-1-article-v4.html")
            self.assertEqual(data, single_article_html(word, 7))
            calls.append(name)
            return 1
        articles = [{"id": article, "stages": [{"id": s, "status": "passed"} for s in STAGES]}]
        self.assertEqual(deliver_single_articles(store, articles, job, "123:fixture", "123", send=send)["sent"], 1)
        self.assertEqual(deliver_single_articles(store, articles, job, "123:fixture", "123", send=send)["alreadySent"], 1)
        self.assertEqual(len(calls), 1)
        receipt = json.loads(store.data[prefix+"article-v4/telegram.json"])
        self.assertEqual(receipt["status"], "sent")
        manifest = json.loads(store.data[prefix+"article-v4/manifest.json"])
        self.assertFalse(manifest["live_dzen_verified"])
