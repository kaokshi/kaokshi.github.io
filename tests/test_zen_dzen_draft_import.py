"""Synthetic fixtures only. No account, external site, or paid model call."""
import base64
import io
import unittest
from PIL import Image
from scripts.zen_dzen_draft_import import Blocked, Picture, parse_article, import_article, matches


def fixture():
    body = '<h1>Synthetic title</h1><p>Synthetic contents</p>'
    for i in range(7):
        raw = io.BytesIO()
        Image.new("RGB", (80, 60), (i*20, 40, 90)).save(raw, "JPEG")
        body += f'<p><strong>Synthetic heading {i}</strong></p><img src="data:image/jpeg;base64,{base64.b64encode(raw.getvalue()).decode()}" alt=""><p>Synthetic paragraph {i}</p>'
    body += '<p><a href="https://example.com/">Synthetic link</a></p>'
    return ('<html><body><main id="article">'+body+'</main><script>throw 1</script></body></html>').encode()


class ImportTest(unittest.TestCase):
    def test_strict_source_and_no_execution(self):
        blocks = parse_article(fixture())
        self.assertEqual(sum(isinstance(b, Picture) for b in blocks), 7)
        self.assertTrue(blocks[0].title)
        self.assertEqual(blocks[-1].links, (("Synthetic link", "https://example.com/"),))
        for bad in (fixture().replace(b"<p>Synthetic contents</p>", b"<script>bad()</script>"),
                    fixture().replace(b"https://example.com/", b"javascript:bad()"),
                    fixture().replace(b"data:image/jpeg;base64,", b"https://example.com/")):
            with self.assertRaises(Blocked):
                parse_article(bad)

    def test_order_and_stop_on_failed_upload(self):
        blocks = parse_article(fixture())
        class Adapter:
            def __init__(self, fail=False):
                self.rows, self.fail, self.n = [], fail, 0
            def require_empty(self):
                pass
            def set_title(self, title):
                self.title = title
            def check_title(self, title):
                self.assert_title = title
            def paste(self, group, prefix):
                self.rows.extend(group)
            def upload(self, data, slot, prefix):
                if self.fail and slot == 1:
                    raise Blocked("editor_reports_upload_error")
                self.n += 1
                self.rows.append(Picture(data))
            def check(self, prefix):
                if self.rows != prefix:
                    raise AssertionError("order changed")
        a = Adapter()
        self.assertEqual(import_article(a, blocks), 7)
        self.assertEqual(a.rows, blocks[1:])
        b = Adapter(True)
        with self.assertRaisesRegex(Blocked, "upload_error"):
            import_article(b, blocks)
        self.assertEqual(b.n, 1)

    def test_media_verification_rejects_data_uri_and_duplicate(self):
        b = Picture(b"fixture")
        one = {"kind": "image", "src": "https://fixture.invalid/a.jpg", "loaded": True}
        self.assertTrue(matches([one], [b]))
        self.assertFalse(matches([one,one],[b,b]))
        self.assertFalse(matches([{**one,"src":"data:image/jpeg;base64,AA=="}],[b]))
        self.assertFalse(matches([{**one,"loaded":False}],[b]))
