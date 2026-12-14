"""Readable owner review packages with round-trip checks on text and images."""
from collections import Counter
from base64 import b64encode
from html import escape, unescape
from xml.sax.saxutils import escape as xml_escape
from html.parser import HTMLParser
import io
from zipfile import ZIP_DEFLATED, ZipFile

from .editorial_memory import digest, write, write_json
from .editorial_review import canonical
from .editorial_images import select_cover
from .editorial_layout import layout_issues
from .editorial_subscription import approved_url, channel_from_folder, split_cta


class ArticleHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside = False
        self.pending = None
        self.lines = []
        self.images = []

    def handle_starttag(self, tag, attrs):
        if tag == "main":
            self.inside = True
        if self.inside and tag in {"h2", "p"}:
            self.pending = []
        if self.inside and tag == "img":
            self.images.append(dict(attrs).get("src"))

    def handle_endtag(self, tag):
        if tag in {"h2", "p"} and self.pending is not None:
            self.lines.append("".join(self.pending))
            self.pending = None
        if tag == "main":
            self.inside = False

    def handle_data(self, text):
        if self.pending is not None:
            self.pending.append(text)


def add_word_hyperlink(paragraph, label, url):
    """Add a real clickable external link to DOCX, preserving paragraph.text."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    relation = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relation)
    run = OxmlElement("w:r")
    properties = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    properties.append(color)
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    properties.append(underline)
    run.append(properties)
    node = OxmlElement("w:t")
    node.text = label
    run.append(node)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


# Inline CSS is intentional: copying a fragment does not carry the page stylesheet.
DZEN_BLOCK_STYLE = "margin:0;padding:0;text-indent:0;line-height:1.15;text-align:left"
DZEN_IMAGE_STYLE = "display:block;max-width:100%;height:auto;margin:0;padding:0"


def _layout_paragraphs(document, pair_sections):
    paragraphs = document.paragraphs
    for index, paragraph in enumerate(paragraphs):
        # Pair only a heading immediately followed by an inline illustration.
        # In particular, do not chain the TOC, image or following prose.
        paired = bool(pair_sections and paragraph.style.name == "Heading 2"
                      and index + 1 < len(paragraphs)
                      and paragraphs[index + 1]._p.xpath(".//w:drawing/wp:inline"))
        yield paragraph, paired


def compact_word_layout(document, *, pair_sections=False):
    """Keep the legacy repair layout unless assembling a new illustrated article."""
    from docx.shared import Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    for paragraph, paired in _layout_paragraphs(document, pair_sections):
        if not paragraph.text.strip() and not paragraph._p.xpath(".//w:drawing"):
            raise ValueError("docx_empty_spacer_paragraph")
        fmt = paragraph.paragraph_format
        fmt.space_before = Pt(0)
        fmt.space_after = Pt(0)
        fmt.line_spacing = 1.15
        fmt.first_line_indent = Pt(0)
        fmt.left_indent = Pt(0)
        fmt.right_indent = Pt(0)
        fmt.keep_with_next = paired
        fmt.keep_together = paired
        fmt.page_break_before = False
        paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
    return document


def assert_compact_word_layout(document, *, pair_sections=False):
    for paragraph, paired in _layout_paragraphs(document, pair_sections):
        fmt = paragraph.paragraph_format
        if (not paragraph.text.strip() and not paragraph._p.xpath(".//w:drawing")
                or any(getattr(fmt, key) != 0 for key in ("space_before", "space_after",
                    "first_line_indent", "left_indent", "right_indent"))
                or fmt.keep_with_next is not paired or fmt.keep_together is not paired
                or fmt.page_break_before is not False or fmt.line_spacing != 1.15):
            raise ValueError("docx_layout_spacing_invalid")


def package(folder, title, version, report, images, image_folder, summary):
    from docx import Document
    from docx.shared import Inches

    folder.mkdir(parents=True, exist_ok=True)
    document = Document()
    document.add_heading(title, 0)
    article = report["article"]
    problems = layout_issues(article, images)
    cover = select_cover(images)
    hero = next((row for row in images if row["file"] == cover), None)
    ordered = ([hero] if hero else []) + sorted(
        (row for row in images if row["file"] != cover),
        key=lambda row: (row["section"], row["file"]))
    out = ['<!doctype html><html lang="ru"><meta charset="utf-8">',
           f"<title>{escape(title)}</title>",
           "<style>body{font:18px/1.6 system-ui;margin:2rem auto;max-width:760px;padding:0 1rem}"
           "img{max-width:100%;height:auto;display:block}figure{margin:0}"
           "h1,h2,p,nav,ol,li{margin-block:0}nav{margin-bottom:0}</style>",
           f"<h1>{escape(title)}</h1>",
           '<nav aria-label="Оглавление"><strong>Оглавление</strong><ol>']
    lines = ["# " + title, "**Оглавление**"]
    document.add_heading("Оглавление", 1)
    for number, section in enumerate(article["sections"], 1):
        heading = section["heading"]
        out.append(f'<li><a href="#section-{number}">{escape(heading)}</a></li>')
        document.add_paragraph(heading, "Caption")
        lines.append(f"{number}. {heading}")
    out.extend(["</ol></nav>", "<main>"])
    channel = channel_from_folder(folder)
    link = approved_url(channel) if channel else None
    linked_cta = False

    def paragraph(value, heading=False, last_cta=False, section_number=None):
        nonlocal linked_cta
        if heading:
            document.add_heading(value, 2)
            out.append(f'<h2 id="section-{section_number}">{escape(value)}</h2>')
            lines.append("**" + value + "**")
        else:
            fragments = split_cta(value, channel, link) if last_cta else None
            if fragments:
                before, label, after = fragments
                paragraph_node = document.add_paragraph()
                paragraph_node.add_run(before)
                add_word_hyperlink(paragraph_node, label, link)
                paragraph_node.add_run(after)
                out.append(f'<p>{escape(before)}<a href="{escape(link, quote=True)}">{escape(label)}</a>{escape(after)}</p>')
                lines.append(before + "[" + label + "](" + link + ")" + after)
                linked_cta = True
            else:
                document.add_paragraph(value)
                out.append(f"<p>{escape(value)}</p>")
                lines.append(value)

    def picture(picture_row):
        name = picture_row["file"]
        raw = (image_folder / name).read_bytes()
        if digest(raw) != picture_row["sha256"]:
            raise ValueError("saved_image_sha_mismatch")
        destination = folder / "images" / name
        write(destination, raw)
        document.add_picture(io.BytesIO(raw), width=Inches(5.95))
        out.append(f'<figure><img src="images/{escape(name, quote=True)}" alt=""></figure>')
        lines.append(f"![](images/{name})")

    # Dzen screenshot structure: title -> contents -> the best cover -> intro.
    # An image immediately follows every bold section heading, before its prose.
    if hero:
        picture(hero)
    for value in article["intro"]:
        paragraph(value)
    for number, section in enumerate(article["sections"], 1):
        paragraph(section["heading"], True, section_number=number)
        for row in ordered:
            if row["file"] != cover and row["section"] == number:
                picture(row)
        for index, value in enumerate(section["paragraphs"]):
            paragraph(value, last_cta=(number == len(article["sections"])
                                       and index == len(section["paragraphs"]) - 1))
    out.append("</main>")
    evidence = report["facts"]["evidence"]
    if evidence:
        out.append("<aside><h2>Научные источники</h2><ul>")
        document.add_heading("Научные источники", 1)
        for url in dict.fromkeys(x["source"] for x in evidence):
            out.append(f'<li><a href="{escape(url)}">{escape(url)}</a></li>')
            document.add_paragraph(url, "Caption")
        out.append("</ul></aside>")
    out.append("</html>")
    html = "\n".join(out)
    doc_file = io.BytesIO()
    compact_word_layout(document, pair_sections=True)
    document.save(doc_file)
    word = doc_file.getvalue()

    # Check both exports against the original canonical visible text, using the
    # Same bytes sent to QA. Illustration credits are stored with the upload files.
    original = canonical(article)
    if digest(original) != report["text_sha256"]:
        raise ValueError("qa_sha_mismatch")
    checker = ArticleHTML()
    checker.feed(html)
    reopened = Document(io.BytesIO(word))
    assert_compact_word_layout(reopened, pair_sections=True)
    doc_text = "\n".join(p.text for p in reopened.paragraphs[1:]
                         if p.text and p.style.name in {"Heading 2", "Normal"})
    image_refs = [f'images/{row["file"]}' for row in ordered]
    if (digest("\n".join(checker.lines)) != report["text_sha256"]
            or digest(doc_text) != report["text_sha256"] or image_refs != checker.images
            or len(reopened.inline_shapes) != len(images)):
        raise ValueError("document_roundtrip_failed")
    with ZipFile(io.BytesIO(word)) as archive:
        embedded = Counter(digest(archive.read(name)) for name in archive.namelist()
                           if name.startswith("word/media/"))
    if embedded != Counter(row["sha256"] for row in ordered):
        raise ValueError("docx_image_sha_mismatch")
    write(folder / "Статья.html", html.encode("utf-8"))
    write(folder / "Статья.docx", word)
    write(folder / "Статья.md", ("\n\n".join(lines) + "\n").encode("utf-8"))
    write(folder / "Текст для SHA-256.txt", original.encode("utf-8"))
    write_json(folder / "Статус и проверки.json", {**summary,
               "layout_status": "verified" if not problems else "layout_blocked",
               "layout_issues": problems,
               "layout": "toc-cover-intro-heading-image-text",
               "subscription_link_status": ("linked" if linked_cta else "channel_url_or_name_missing"),
               "subscription_url": link if linked_cta else None,
               "cover": cover,
               "text_sha256": report["text_sha256"], "document_roundtrip": "completed",
               "article_checks": {k: v for k, v in report.items() if k != "article"},
               "images": [{k: v for k, v in row.items() if k != "image_embedding"} for row in ordered]})
    versions = folder / "Версии"
    versions.mkdir(exist_ok=True)
    for row in version:
        write(versions / row.name, row.read_bytes())
    hashes = []
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.name != "SHA256SUMS.txt":
            hashes.append(f"{digest(path.read_bytes())}  {path.relative_to(folder).as_posix()}")
    write(folder / "SHA256SUMS.txt", ("\n".join(hashes) + "\n").encode("utf-8"))
    return {"text_sha256": report["text_sha256"], "cover": cover, "files": len(hashes)}


def dzen_clipboard_html(document, ordered):
    """Build a local rich-copy document from the verified Word paragraphs."""
    from docx.oxml.ns import qn
    from docx.text.hyperlink import Hyperlink
    from urllib.parse import urlsplit

    fragments = []
    images = iter(ordered)
    for paragraph in document.paragraphs:
        drawings = paragraph._p.xpath(".//a:blip")
        if drawings:
            row = next(images, None)
            if len(drawings) != 1 or row is None or paragraph.text.strip():
                raise ValueError("dzen_clipboard_image_layout_invalid")
            ref = drawings[0].get(qn("r:embed"))
            part = paragraph.part.related_parts.get(ref)
            if part is None or part.content_type != "image/jpeg" or digest(part.blob) != row["sha256"]:
                raise ValueError("dzen_clipboard_image_integrity_failed")
            encoded = b64encode(part.blob).decode("ascii")
            fragments.append(f'<p style="{DZEN_BLOCK_STYLE}"><img src="data:image/jpeg;base64,{encoded}" alt="" style="{DZEN_IMAGE_STYLE}"></p>')
            continue
        if not paragraph.text.strip():
            raise ValueError("dzen_clipboard_empty_spacer_paragraph")
        tag = {"Title": "h1", "Heading 1": "h2", "Heading 2": "h2"}.get(paragraph.style.name, "p")
        blocks = []
        for item in paragraph.iter_inner_content():
            content = escape(item.text)
            if isinstance(item, Hyperlink) and urlsplit(item.url).scheme == "https":
                content = f'<a href="{escape(item.url, quote=True)}">{content}</a>'
            elif getattr(item, "bold", False):
                content = f"<strong>{content}</strong>"
            blocks.append(content)
        fragments.append(f'<{tag} style="{DZEN_BLOCK_STYLE}">{"".join(blocks)}</{tag}>')
    if next(images, None) is not None:
        raise ValueError("dzen_clipboard_image_layout_invalid")
    return ('<!doctype html><html lang="ru"><meta charset="utf-8"><title>Вставить с иллюстрациями</title>'
            '<style>body{max-width:740px;margin:2rem auto;padding:0 1rem;font:18px/1.5 system-ui}'
            'img{max-width:100%;height:auto}main p,main h1,main h2{margin:0;padding:0}button{font:inherit}</style>'
            '<button type="button" id="copy">Скопировать текст и иллюстрации</button>'
            '<p id="result" role="status"></p><main id="article">' + "".join(fragments) + '</main>'
            '<script>const article=document.getElementById("article");'
            'const result=document.getElementById("result");'
            'document.getElementById("copy").onclick=async()=>{try{'
            'await navigator.clipboard.write([new ClipboardItem({'
            '"text/html":new Blob([article.innerHTML],{type:"text/html"}),'
            '"text/plain":new Blob([article.innerText],{type:"text/plain"})})]);'
            'result.textContent="Скопировано. Вставьте в редактор.";return;'
            '}catch{const range=document.createRange();range.selectNodeContents(article);'
            'const selection=getSelection();selection.removeAllRanges();selection.addRange(range);'
            'result.textContent="Материал выделен. Нажмите Ctrl+C или ⌘C, затем вставьте в редактор.";}};'
            '</script></html>').encode("utf-8")


_UPLOAD_HELP = (
    "Откройте «Вставить с иллюстрациями.html» в браузере и скопируйте материал целиком.\n"
    "Если редактор не принимает встроенные картинки, вставьте текст из отдельного DOCX "
    "и загрузите JPEG кнопкой редактора.\n"
    "00.jpg — обложка после оглавления, 01.jpg и далее — после соответствующих подзаголовков.\n"
    "Рядом с каждым JPEG лежит JSON с источником и сведениями о правах.\n"
)


def _upload_credit(name, row, *, sparse=False):
    fields = ("kind", "sha256", "source", "source_page", "creator", "license",
              "license_url", "attribution", "ai_generated", "rights_status")
    return {"file": name, **{key: row.get(key) for key in fields if not sparse or key in row}}


def _strip_image_paragraphs(text):
    for paragraph in text.paragraphs:
        if paragraph._p.xpath(".//w:drawing"):
            if paragraph.text.strip():
                raise ValueError("dzen_upload_mixed_image_and_text")
            paragraph._p.getparent().remove(paragraph._p)


def dzen_upload_zip(word, ordered, image_folder):
    """Preserve the approved JPEGs as local files the Dzen editor can upload."""
    import json
    from docx import Document
    from PIL import Image

    text = Document(io.BytesIO(word))
    clipboard = dzen_clipboard_html(text, ordered)
    _strip_image_paragraphs(text)
    text_file = io.BytesIO()
    text.save(text_file)
    credits = []
    compressed = io.BytesIO()
    with ZipFile(compressed, mode="w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("Статья.docx", word)
        archive.writestr("Вставить с иллюстрациями.html", clipboard)
        archive.writestr("Текст для вставки.docx", text_file.getvalue())
        for slot, row in enumerate(ordered):
            raw = (image_folder / row["file"]).read_bytes()
            if digest(raw) != row["sha256"]:
                raise ValueError("saved_image_sha_mismatch")
            with Image.open(io.BytesIO(raw)) as picture:
                if picture.format != "JPEG":
                    raise ValueError("dzen_upload_image_not_jpeg")
                picture.verify()
            name = f"images/{slot:02d}.jpg"
            archive.writestr(name, raw)
            credit = _upload_credit(name, row)
            credits.append(credit)
            archive.writestr(f"images/{slot:02d}.license.json",
                             json.dumps(credit, ensure_ascii=False, indent=2))
        archive.writestr("Источники и права.json", json.dumps(credits, ensure_ascii=False, indent=2))
        archive.writestr("Перенос в Дзен.txt", _UPLOAD_HELP)
    return compressed.getvalue()


def verify_dzen_upload_zip(cached, word, ordered):
    """Check a saved transfer in memory; no extraction, rebuilding, or writeback."""
    import json
    from docx import Document

    def expect(bundle, name, expected):
        if bundle.getinfo(name).file_size != len(expected) or bundle.read(name) != expected:
            raise ValueError("dzen_upload_member_mismatch")

    def credit_bytes(value):
        return json.dumps(value, ensure_ascii=False, indent=2).encode()

    def inventory(bundle, required):
        if len(bundle.infolist()) != len(required) or set(bundle.namelist()) != required:
            raise ValueError("dzen_upload_inventory_mismatch")

    with ZipFile(io.BytesIO(cached)) as bundle:
        expect(bundle, "Статья.docx", word)
        # Exact historical instruction documents identify the two older
        # layouts. A missing modern member must not silently downgrade a ZIP.
        guide = "Перенос в Дзен.txt"
        if bundle.getinfo(guide).file_size > 2048:
            raise ValueError("dzen_upload_guide_invalid")
        help_text = bundle.read(guide)
        version = "html" if help_text == _UPLOAD_HELP.encode() else {
            "69a04527d63664a2ac7d68c57e12d9ad6c41a5b9c0f9c572c06ddbfbeedebb6f": "jpeg",
            "b3196736a5a4d46bd246fb59e60cfa12fa18f13db35e37c9473bf1e19556e098": "licenses",
        }.get(digest(help_text))
        if version is None:
            raise ValueError("dzen_upload_guide_invalid")
        text_name = "Текст для вставки.docx"
        html_name = "Вставить с иллюстрациями.html"
        required = {guide, "Статья.docx", text_name, "Источники и права.json"}
        if version == "html":
            required.add(html_name)
        for i in range(len(ordered)):
            required.add(f"images/{i:02d}.jpg")
            if version != "jpeg":
                required.add(f"images/{i:02d}.license.json")
        inventory(bundle, required)

        document = Document(io.BytesIO(word))
        pictures = {digest(p.blob): p.blob for p in document.part.related_parts.values()
                    if p.content_type == "image/jpeg"}
        credits = []
        for slot, row in enumerate(ordered):
            name = f"images/{slot:02d}.jpg"
            expect(bundle, name, pictures[row["sha256"]])
            credit = _upload_credit(name, row, sparse=version == "jpeg")
            credits.append(credit)
            if version != "jpeg":
                expect(bundle, f"images/{slot:02d}.license.json", credit_bytes(credit))
        expect(bundle, "Источники и права.json", credit_bytes(credits))
        if version == "html":
            html = dzen_clipboard_html(document, ordered)
            if bundle.getinfo(html_name).file_size < len(html):
                # Before compact layout the same paragraphs had no inline styles.
                html = (html.replace(f' style="{DZEN_BLOCK_STYLE}"'.encode(), b"")
                        .replace(f' style="{DZEN_IMAGE_STYLE}"'.encode(), b"")
                        .replace(b"main p,main h1,main h2{margin:0;padding:0}", b""))
            expect(bundle, html_name, html)

        # Word rewrites ZIP timestamps. Compare all actual OPC parts instead;
        # only the text document's main XML has its image paragraphs removed.
        _strip_image_paragraphs(document)
        with ZipFile(io.BytesIO(word)) as source:
            limit = len(word) + sum(part.file_size for part in source.infolist())
            if bundle.getinfo(text_name).file_size > limit:
                raise ValueError("dzen_upload_text_docx_invalid")
            with ZipFile(io.BytesIO(bundle.read(text_name))) as text:
                inventory(text, set(source.namelist()))
                for name in source.namelist():
                    expect(text, name, document.part.blob if name == "word/document.xml" else source.read(name))


def zip_packet(root, destination):
    with ZipFile(destination, mode="w", compression=ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(root))
    with ZipFile(destination) as archive:
        if archive.testzip() is not None:
            raise ValueError("review_zip_integrity_failure")
    return digest(destination.read_bytes())
