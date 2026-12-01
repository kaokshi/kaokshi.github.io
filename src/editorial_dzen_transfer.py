"""Native Dzen transfer bundle: separate JPEG uploads from clean text fragments.

This is a lossless export of already approved Word content, not a Dzen import
claim. No Word styles or embedded images are sent to the clipboard.
"""
from html import escape
from hashlib import sha256
import io
import json
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
from docx.oxml.ns import qn
from docx.text.hyperlink import Hyperlink
from PIL import Image

from .editorial_memory import digest


def transfer_zip(word, image_count):
    doc = Document(io.BytesIO(word))
    if type(image_count) is not int or image_count not in (7, 8):
        raise ValueError("dzen_transfer_image_count_invalid")
    blocks, files, seen = [], {}, set()
    for p in doc.paragraphs:
        drawings = p._p.xpath(".//a:blip")
        if drawings:
            if len(drawings) != 1 or p.text.strip():
                raise ValueError("dzen_transfer_mixed_block")
            part = p.part.related_parts.get(drawings[0].get(qn("r:embed")))
            if part is None or part.content_type != "image/jpeg":
                raise ValueError("dzen_transfer_image_not_jpeg")
            raw = part.blob
            sha = digest(raw)
            if sha in seen:
                raise ValueError("dzen_transfer_duplicate_image")
            with Image.open(io.BytesIO(raw)) as im:
                if im.format != "JPEG" or min(im.size) < 1:
                    raise ValueError("dzen_transfer_image_not_jpeg")
                im.verify()
            with Image.open(io.BytesIO(raw)) as im:
                im.load()
            name = f"images/{len(seen):02d}.jpg"
            files[name] = raw
            seen.add(sha)
            blocks.append({"kind": "image", "file": name, "sha256": sha})
            continue
        if not p.text.strip():
            raise ValueError("dzen_transfer_empty_paragraph")
        if p._p.xpath(".//w:br|.//w:tab") or any(c in p.text for c in "\r\n\t"):
            # Never silently collapse meaningful breaks in old approved text.
            raise ValueError("dzen_transfer_internal_break")
        kind = {"Title": "title", "Heading 1": "heading", "Heading 2": "heading"}.get(p.style.name, "paragraph")
        html, reconstructed, links = [], [], []
        for item in p.iter_inner_content():
            value = item.text
            reconstructed.append(value)
            fragment = escape(value)
            if isinstance(item, Hyperlink):
                if urlsplit(item.url).scheme != "https":
                    raise ValueError("dzen_transfer_unsupported_link")
                links.append({"text": value, "url": item.url})
                fragment = f'<a href="{escape(item.url, quote=True)}">{fragment}</a>'
            elif item.bold:
                fragment = "<strong>" + fragment + "</strong>"
            html.append(fragment)
        if "".join(reconstructed) != p.text:
            raise ValueError("dzen_transfer_text_mismatch")
        content = "".join(html)
        # Native paragraphs and bold headings, without Word's styles, margins,
        # empty paragraphs, media, nonbreaking layout or nested block elements.
        if kind == "heading":
            content = "<strong>" + content + "</strong>"
        blocks.append({"kind": kind, "text": p.text, "html": "<p>" + content + "</p>", "links": links})
    if len(seen) != image_count or len(doc.inline_shapes) != image_count or not blocks or blocks[0]["kind"] != "title":
        raise ValueError("dzen_transfer_block_count_invalid")
    # Keep every original paragraph and image in its exact position, with a
    # separate title field and consecutive text chunks interrupted by uploads.
    groups, pending = [], []
    def flush():
        if pending:
            groups.append({"kind": "text", "paragraphs": pending[:]})
            pending.clear()
    for i, block in enumerate(blocks):
        if i == 0:
            groups.append({"kind": "title", "paragraphs": [block]})
        elif block["kind"] == "image":
            flush()
            groups.append(block)
        else:
            pending.append(block)
    flush()
    cards, text_file = [], []
    for i, group in enumerate(groups, 1):
        if group["kind"] == "image":
            name = group["file"]
            cards.append(f'<section><h2>{i}. Загрузить {name}</h2><img src="{name}" alt="">'
                         f'<p><a href="{name}" download>Сохранить JPEG</a> · Вставьте через кнопку изображения в Дзене.</p></section>')
            continue
        fragment = "".join(p["html"] for p in group["paragraphs"])
        plain = "\n\n".join(p["text"] for p in group["paragraphs"])
        text_file.append(plain)
        label = "Заголовок в отдельное поле" if group["kind"] == "title" else "Вставить текстовый блок"
        cards.append(f'<section><h2>{i}. {label}</h2><button type="button" class="copy" data-plain="{escape(plain, quote=True)}">'
                     f'Скопировать блок {i}</button><div class="fragment">{fragment}</div></section>')
    page = ('<!doctype html><html lang="ru"><meta charset="utf-8"><title>Перенос в Дзен</title>'
            '<style>body{max-width:760px;margin:2rem auto;padding:0 1rem;font:17px/1.5 system-ui}'
            'section{border-bottom:1px solid #bbb;padding:1rem 0}img{max-width:100%;height:auto}'
            '.fragment p{margin:0 0 .65em}button{font:inherit}</style>'
            '<h1>Перенос в Дзен без Word</h1><p>Вставляйте блоки по порядку. Заголовок — в отдельное поле. '
            'Изображения загружайте кнопкой редактора из папки images. Не копируйте страницу целиком.</p>'
            '<p id="status" role="status"></p>' + "".join(cards) +
            '<script>document.querySelectorAll("button.copy").forEach(b=>b.onclick=async()=>{'
            'const f=b.nextElementSibling,s=document.getElementById("status");'
            'try{await navigator.clipboard.write([new ClipboardItem({"text/html":new Blob([f.innerHTML],{type:"text/html"}),'
            '"text/plain":new Blob([b.dataset.plain],{type:"text/plain"})})]);'
            's.textContent="Текстовый блок скопирован.";return;}catch{}'
            'const range=document.createRange();range.selectNodeContents(f);const sel=getSelection();'
            'sel.removeAllRanges();sel.addRange(range);s.textContent="Блок выделен. Нажмите Ctrl+C."});</script></html>')
    files["Перенос в Дзен.html"] = page.encode()
    files["Текст.txt"] = ("\n\n".join(text_file)+"\n").encode()
    files["Статья для просмотра.docx"] = word
    files["manifest.json"] = json.dumps({"schema": "dzen-transfer-v3", "source_docx_sha256": digest(word),
        "images": image_count, "blocks": blocks, "live_dzen_verified": False,
        "publication_authorized": False, "transfer": "native_image_upload_and_clean_text_fragments"},
        ensure_ascii=False, sort_keys=True).encode()
    out = io.BytesIO()
    with ZipFile(out, "w", compression=ZIP_DEFLATED) as z:
        for name, raw in sorted(files.items()):
            # Fixed ZIP timestamps make retries byte-identical.
            info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            z.writestr(info, raw)
    return out.getvalue()
