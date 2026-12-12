"""Native Dzen transfer bundle: separate JPEG uploads from clean text fragments.

This is a lossless export of already approved Word content, not a Dzen import
claim. No Word styles or embedded images are sent to the clipboard.
"""
from html import escape
import io
import json
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

try:
    from .editorial_memory import digest
    from .editorial_channels import LEGENDS_CHANNELS
except ImportError:  # imported flat from src/
    from editorial_memory import digest
    from editorial_channels import LEGENDS_CHANNELS


def transfer_zip(word, image_count, *, channel=None):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.text.hyperlink import Hyperlink
    from PIL import Image

    doc = Document(io.BytesIO(word))
    if type(image_count) is not int or image_count not in (7, 8):
        raise ValueError("dzen_transfer_image_count_invalid")
    if doc.tables:
        raise ValueError("dzen_transfer_unsupported_table")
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
        if (channel in LEGENDS_CHANNELS and p.style.name == "Caption" and p.text.strip() == "ИИ-иллюстрация"
                and blocks and blocks[-1]["kind"] == "image"):
            # A legacy decorative Word paragraph. Preserve the source DOCX and
            # its image metadata, plus any other caption or marking.
            continue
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
                if urlsplit(item.url).scheme != "https" or not urlsplit(item.url).hostname:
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


def single_article_html(word, image_count, *, channel=None):
    """One offline article, with a clean whole-body clipboard payload.

    This validates source fidelity, not acceptance by an external editor.
    Images are embedded in the only file and are never hosted publicly.
    """
    from base64 import b64encode
    from html.parser import HTMLParser

    with ZipFile(io.BytesIO(transfer_zip(word, image_count, channel=channel))) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        blocks = manifest["blocks"]
        fragments, expected = [], []
        slot = 0
        for b in blocks:
            if b["kind"] == "image":
                raw = archive.read(b["file"])
                if digest(raw) != b["sha256"]:
                    raise ValueError("dzen_single_image_integrity")
                src = "data:image/jpeg;base64," + b64encode(raw).decode("ascii")
                # No extra attributes here: the clipboard payload must stay a
                # clean Dzen fragment. The download list below numbers the
                # images by their position, which matches the JPEG names in
                # the transfer ZIP.
                fragments.append(f'<img src="{src}" alt="">')
                expected.append(("image", b["sha256"]))
                slot += 1
            else:
                value = b["html"]
                if b["kind"] == "title":
                    value = "<h1>" + value[3:-4] + "</h1>"
                fragments.append(value)
                expected.append(("text", b["text"]))

    # Explicit block boundaries, no Office XML/CSS or spacer nodes.
    body = "".join(fragments)

    class Verify(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.rows = []
            self.pending = None
        def handle_starttag(self, tag, attrs):
            if tag in ("p", "h1"):
                if self.pending is not None:
                    raise ValueError("dzen_single_nested_paragraph")
                self.pending = []
            elif tag == "img":
                from base64 import b64decode
                src = dict(attrs).get("src", "")
                if not src.startswith("data:image/jpeg;base64,") or self.pending is not None:
                    raise ValueError("dzen_single_image_layout")
                self.rows.append(("image", digest(b64decode(src.split(",", 1)[1], validate=True))))
            elif tag not in ("strong", "a"):
                raise ValueError("dzen_single_unexpected_markup")
        def handle_data(self, data):
            if self.pending is not None:
                self.pending.append(data)
        def handle_endtag(self, tag):
            if tag in ("p", "h1"):
                self.rows.append(("text", "".join(self.pending)))
                self.pending = None

    check = Verify()
    check.feed(body)
    if check.rows != expected or check.pending is not None:
        raise ValueError("dzen_single_roundtrip_failed")
    title = blocks[0]["text"]
    return ('<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>' + escape(title) + '</title>'
            '<style>body{max-width:760px;margin:1.5rem auto;padding:0 1rem;font:18px/1.5 system-ui}'
            'main h1{font-size:1.7em;line-height:1.2;margin:.6em 0}main p{margin:0 0 .55em}'
            'main img{display:block;max-width:100%;height:auto;margin:.45em 0}'
            'nav{padding:.75em 0;border-bottom:1px solid #bbb}button{font:inherit;margin:.25em .4em .25em 0}'
            '#status{font-size:.85em}</style></head><body>'
            '<nav><button id="copyAll" type="button">Скопировать всю статью с картинками</button>'
            '<button id="copyBody" type="button">Скопировать тело без заголовка</button>'
            '<button id="copyText" type="button">Скопировать только текст</button>'
            '<span id="status" role="status">Откройте в браузере. Вставьте в черновик Дзена.</span></nav>'
            '<main id="article">' + body + '</main>'
            '<section id="images"><h2>Файлы JPEG</h2>'
            '<p>Если редактор не принимает встроенные картинки, сохраните JPEG ниже и загрузите их '
            'кнопкой изображения в Дзене. Нумерация файлов совпадает с порядком картинок в статье; '
            'первый файл — обложка.</p>'
            '<ul id="imageList"></ul></section>'
            '<script>const article=document.getElementById("article"),status=document.getElementById("status");'
            'const list=document.getElementById("imageList");'
            'article.querySelectorAll("img").forEach((img,i)=>{'
            'const name=String(i).padStart(2,"0")+".jpg";'
            'const li=document.createElement("li");const a=document.createElement("a");'
            'a.href=img.src;a.download=name;a.textContent=name;li.appendChild(a);list.appendChild(li);});'
            'async function copyArticle(withTitle){'
            'const range=document.createRange();range.selectNodeContents(article);'
            'if(!withTitle){range.setStartAfter(article.firstElementChild)}'
            'const content=document.createElement("div");content.append(range.cloneContents());'
            'const html=content.innerHTML;'
            'const plain=Array.from(content.children).filter(el=>el.tagName!=="IMG").map(el=>el.textContent).join("\\n\\n");'
            'try{await navigator.clipboard.write([new ClipboardItem({"text/html":new Blob([html],{type:"text/html"}),'
            '"text/plain":new Blob([plain],{type:"text/plain"})})]);'
            'status.textContent="Статья скопирована. Вставьте в черновик; проверьте все изображения и абзацы.";return;}catch{}'
            'const selection=getSelection();selection.removeAllRanges();selection.addRange(range);'
            'let ok=false;try{ok=document.execCommand("copy")}catch{}'
            'status.textContent=ok?"Статья скопирована. Проверьте результат в Дзене.":"Статья выделена. Нажмите Ctrl+C.";'
            '}document.getElementById("copyAll").onclick=()=>copyArticle(true);'
            'document.getElementById("copyBody").onclick=()=>copyArticle(false);'
            'document.getElementById("copyText").onclick=async()=>{'
            'const plain=Array.from(article.children).filter(el=>el.tagName!=="IMG").map(el=>el.textContent).join("\\n\\n");'
            'try{await navigator.clipboard.write([new ClipboardItem({"text/plain":new Blob([plain],{type:"text/plain"})})]);'
            'status.textContent="Текст скопирован. Картинки загрузите отдельно из списка JPEG ниже.";return;}catch{}'
            'status.textContent="Не удалось скопировать текст. Выделите статью и нажмите Ctrl+C.";};'
            '</script></body></html>').encode("utf-8")
