"""Synthetic layout-only regression fixtures; never use production content."""
import io
from pathlib import Path
import sys
import unittest
from docx import Document
from docx.shared import Pt
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
from layout_repair import repair_word, visible_signature
from src.editorial_package import assert_compact_word_layout, add_word_hyperlink


class RepairTest(unittest.TestCase):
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
