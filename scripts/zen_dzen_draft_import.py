"""Local, owner-confirmed Dzen draft import. Never publishes or uses private APIs.

Input: one existing article-v4.html. No article HTML/JS is executed. Text is
pasted as clean HTML; JPEGs are sent through the editor's visible file chooser.
The owner selects the actual blank draft and calibrates selectors once.
"""
import argparse
import base64
from dataclasses import dataclass
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
import io
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit


if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.editorial_dzen_feed import MIN_IMAGE_WIDTH, jpeg_size
from src.editorial_review import WORKING_HEADING, CTA
from src.editorial_subscription import CHANNELS, approved_url


class Blocked(RuntimeError):
    pass


@dataclass(frozen=True)
class Text:
    text: str
    html: str
    links: tuple
    bold: bool
    title: bool = False


@dataclass(frozen=True)
class Picture:
    data: bytes


class Article(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside = False
        self.done = False
        self.stack = []
        self.blocks = []
        self.seen = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if not self.inside:
            if tag == "main" and attrs.get("id") == "article":
                if self.done:
                    raise Blocked("multiple_article_roots")
                self.inside = True
            return
        if tag in ("p", "h1") and not self.stack and not attrs:
            self.stack = [tag]
            self.parts = []
            self.markup = ["<p>"]
            self.links = []
            self.link = None
            self.bold_chars = 0
            return
        if tag == "img" and not self.stack and set(attrs) <= {"src", "alt"}:
            src = attrs.get("src", "")
            if not src.startswith("data:image/jpeg;base64,"):
                raise Blocked("image_source_not_embedded_jpeg")
            from PIL import Image
            try:
                raw = base64.b64decode(src.split(",", 1)[1], validate=True)
                if not 0 < len(raw) <= 15_000_000:
                    raise ValueError()
                with Image.open(io.BytesIO(raw)) as im:
                    if im.format != "JPEG" or im.width * im.height > 22_000_000:
                        raise ValueError()
                    im.verify()
                with Image.open(io.BytesIO(raw)) as im:
                    im.load()
            except Exception:
                raise Blocked("invalid_jpeg") from None
            h = sha256(raw).hexdigest()
            if h in self.seen:
                raise Blocked("duplicate_image")
            self.seen.add(h)
            self.blocks.append(Picture(raw))
            return
        if self.stack and tag == "strong" and not attrs:
            self.stack.append(tag)
            self.markup.append("<strong>")
            return
        if self.stack and tag == "a" and set(attrs) == {"href"} and self.link is None:
            href = attrs["href"]
            url = urlsplit(href)
            if url.scheme != "https" or not url.netloc or url.username or url.password:
                raise Blocked("unsafe_link")
            self.link = [href, []]
            self.stack.append(tag)
            self.markup.append('<a href="' + escape(href, quote=True) + '">')
            return
        raise Blocked("unsupported_article_markup")

    def handle_data(self, data):
        if not self.inside:
            return
        if not self.stack:
            if data.strip():
                raise Blocked("text_outside_paragraph")
            return
        self.parts.append(data)
        self.markup.append(escape(data))
        if self.link is not None:
            self.link[1].append(data)
        if "strong" in self.stack:
            self.bold_chars += len(data.strip())

    def handle_endtag(self, tag):
        if not self.inside:
            return
        if tag == "main" and not self.stack:
            self.inside, self.done = False, True
            return
        if not self.stack or self.stack.pop() != tag:
            raise Blocked("unbalanced_article_markup")
        if tag == "a":
            self.links.append(("".join(self.link[1]), self.link[0]))
            self.link = None
        if tag in ("strong", "a"):
            self.markup.append("</" + tag + ">")
            return
        value = "".join(self.parts)
        if not value.strip() or "\n" in value or "\r" in value or "\t" in value:
            raise Blocked("invalid_paragraph")
        self.blocks.append(Text(value, "".join(self.markup) + "</p>", tuple(self.links),
                                self.bold_chars >= len(value.strip()), tag == "h1"))

    def handle_comment(self, data):
        if self.inside:
            raise Blocked("unsupported_article_markup")


def parse_article(raw):
    if len(raw) > 40_000_000:
        raise Blocked("article_file_too_large")
    p = Article()
    p.feed(raw.decode("utf-8"))
    p.close()
    if (not p.done or p.inside or not p.blocks or not isinstance(p.blocks[0], Text)
            or not p.blocks[0].title or sum(isinstance(b, Text) and b.title for b in p.blocks) != 1
            or len(p.seen) not in (7, 8)):
        raise Blocked("article_structure_invalid")
    return p.blocks


def check_layout(blocks, channel=None):
    """Check article-v4 structure offline, before starting Chromium or touching any draft."""
    pictures = [i for i, block in enumerate(blocks) if isinstance(block, Picture)]
    if not pictures or any((jpeg_size(blocks[i].data) or (0,))[0] < MIN_IMAGE_WIDTH for i in pictures):
        raise Blocked("image_too_narrow")
    cover = pictures[0]
    if (cover != len(pictures) + 1 or not blocks[1].bold or blocks[1].text != "Оглавление"
            or any(b.bold or b.links for b in blocks[2:cover])):
        raise Blocked("contents_layout_invalid")
    headings = [b.text for b in blocks[2:cover]]
    if len(set(h.casefold() for h in headings)) != len(headings):
        raise Blocked("contents_ambiguous")
    if any(WORKING_HEADING.fullmatch(h.strip()) for h in [blocks[0].text, *headings]):
        raise Blocked("working_heading_present")
    for n, index in enumerate(pictures[1:]):
        heading = blocks[index - 1]
        if (index - pictures[n] < 3 or not isinstance(heading, Text)
                or not heading.bold or heading.text != headings[n]):
            raise Blocked("heading_image_order_invalid")
        prose = blocks[pictures[n] + 1:index - 1]
        if any(b.bold for b in prose) or n == 0 and len(prose) > 2:
            raise Blocked("section_prose_invalid")
    tail = blocks[pictures[-1] + 1:]
    appendix = next((i for i, b in enumerate(tail) if b.bold), len(tail))
    if (not appendix or appendix < len(tail) and (
            tail[appendix].text != "Научные источники" or appendix + 1 == len(tail)
            or any(b.bold or urlsplit(b.text).scheme != "https" or not urlsplit(b.text).hostname
                   for b in tail[appendix + 1:]))):
        raise Blocked("source_appendix_invalid")
    cta = tail[appendix - 1]
    if (not CTA.search(cta.text) or len(cta.links) != 1
            or sum(len(b.links) for b in blocks if isinstance(b, Text)) != 1):
        raise Blocked("subscription_link_invalid")
    label, url = cta.links[0]
    matched = [key for key, name in CHANNELS.items() if name.casefold() == label.casefold()
               and approved_url(key) == url]
    if len(matched) != 1 or channel and matched[0] != channel:
        raise Blocked("subscription_channel_mismatch")
    return {"status": "local_layout_verified", "channel": matched[0], "images": len(pictures),
            "sections": len(headings), "links": 1, "live_dzen_verified": False,
            "native_headings_verified": False, "clickable_contents_verified": False,
            "publication_authorized": False}


DZEN_HOSTS = ("dzen.ru", "www.dzen.ru", "studio.dzen.ru")


def trusted_page(url, *, fixture=False):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and not parsed.username and not parsed.password
            and parsed.port in (None, 443) and (parsed.hostname in DZEN_HOSTS
            or fixture and parsed.hostname == "dzen-fixture.invalid"))


def selected_draft(pages, expected=None):
    candidates = [p for p in pages if trusted_page(p.url) and (not expected or p.url == expected)]
    if len(candidates) > 1 and not expected:
        candidates = [p for p in candidates if p.evaluate("document.visibilityState === 'visible'")]
    if len(candidates) != 1:
        raise Blocked("select_one_draft_or_pass_draft_url")
    return candidates[0]


def groups(blocks):
    pending = []
    for block in blocks:
        if isinstance(block, Picture):
            if pending:
                yield pending
                pending = []
            yield block
        else:
            pending.append(block)
    if pending:
        yield pending


# Inspect only the selected editor root, not the rest of the account.
# Empty trailing editing placeholders are allowed; internal spacers are not.
SNAPSHOT = """(root, selector) => {
 const rows=[];
 for(const node of root.querySelectorAll(selector+',img')){
   if(node.tagName==='IMG'){
     rows.push({kind:'image',src:node.currentSrc||node.src,loaded:node.complete&&node.naturalWidth>0});
     continue;
   }
   if(node.querySelector(selector))continue;
   if(node.querySelector('img')){
     if(node.textContent.trim())rows.push({kind:'unsupported'});
     continue;
   }
   const text=node.textContent;
   const links=Array.from(node.querySelectorAll('a')).map(a=>[a.textContent,a.getAttribute('href')]);
   const walker=document.createTreeWalker(node,NodeFilter.SHOW_TEXT);
   let t, bold=true;
   while(t=walker.nextNode()){
     if(!t.textContent.trim())continue;
     const w=getComputedStyle(t.parentElement).fontWeight;
     if(!(w==='bold'||Number(w)>=600))bold=false;
   }
   rows.push({kind:'text',text,links,bold});
 }
 while(rows.length&&rows.at(-1).kind==='text'&&!rows.at(-1).text.trim())rows.pop();
 return {rows, trailingEmpty:!!root.lastElementChild &&
       root.lastElementChild.matches(selector) &&
       !root.lastElementChild.textContent.trim() && !root.lastElementChild.querySelector('img'),
       unknownText:rows.filter(r=>r.kind==='text').map(r=>r.text).join('').replace(/\\s/g,'') !==
         root.textContent.replace(/\\s/g,''),
       error:/Загружено с ошибкой|Ошибка загрузки|Upload failed/i.test(root.innerText)};
}"""


def expected_row(block):
    if isinstance(block, Picture):
        return {"kind": "image"}
    return {"kind": "text", "text": block.text, "links": [list(x) for x in block.links], "bold": block.bold}


def matches(rows, blocks):
    if len(rows) != len(blocks):
        return False
    urls = []
    for row, block in zip(rows, blocks):
        target = expected_row(block)
        if row.get("kind") != target["kind"]:
            return False
        if isinstance(block, Picture):
            src = row.get("src", "")
            if not row.get("loaded") or urlsplit(src).scheme != "https" or src in urls:
                return False
            urls.append(src)
        elif any(row.get(k) != target[k] for k in ("text", "links", "bold")):
            return False
    return True


def import_article(editor, blocks):
    """Stop at the first discrepancy; never auto-retry a partial upload."""
    editor.require_empty()
    editor.set_title(blocks[0].text)
    prefix = []
    for group in groups(blocks[1:]):
        if isinstance(group, Picture):
            editor.upload(group.data, sum(isinstance(x, Picture) for x in prefix), prefix)
            prefix.append(group)
        else:
            editor.paste(group, prefix)
            prefix.extend(group)
        editor.check(prefix)
    editor.check_title(blocks[0].text)
    return sum(isinstance(x, Picture) for x in prefix)


class BrowserEditor:
    def __init__(self, page, title, body, upload, paragraph, upload_file=None, *, fixture=False):
        self.page = page
        self.url = page.url
        if not trusted_page(self.url, fixture=fixture):
            raise Blocked("open_dzen_draft_first")
        self.title = page.locator(title)
        self.body = page.locator(body)
        self.upload_selector = upload
        self.upload_file = upload_file
        self.paragraph = paragraph
        self.uploaded = []
        self.guard()
        if (self.title.count() != 1 or self.body.count() != 1 or not self.title.is_visible()
                or not self.body.is_visible() or not self.body.evaluate("e=>e.isContentEditable")
                or self.body.evaluate("(e,s)=>e.contains(document.querySelector(s))", title)):
            raise Blocked("editor_fields_not_unique")

    def guard(self):
        if self.page.url != self.url:
            raise Blocked("draft_navigation_changed")

    def snapshot(self):
        self.guard()
        state = self.body.evaluate(SNAPSHOT, self.paragraph)
        if state["error"]:
            raise Blocked("editor_reports_upload_error")
        return state

    def title_text(self):
        return self.title.evaluate("e=>('value' in e?e.value:e.textContent)")

    def require_empty(self):
        state = self.snapshot()
        if self.title_text().strip() or state["rows"] or state["unknownText"]:
            raise Blocked("draft_not_empty_no_overwrite")

    def set_title(self, text):
        self.guard()
        self.title.fill(text)
        self.check_title(text)

    def check_title(self, text):
        self.guard()
        if self.title_text() != text:
            raise Blocked("title_changed")

    def check(self, prefix, *, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            s = self.snapshot()
            if not s["unknownText"] and matches(s["rows"], prefix):
                urls = [x["src"] for x in s["rows"] if x["kind"] == "image"]
                if self.uploaded and urls[:len(self.uploaded)] != self.uploaded:
                    raise Blocked("previous_image_changed")
                self.uploaded = urls
                return
            self.page.wait_for_timeout(250)
        raise Blocked("editor_layout_or_upload_not_verified")

    def end(self, prefix):
        self.guard()
        s = self.snapshot()
        if s["unknownText"] or not matches(s["rows"], prefix):
            raise Blocked("editor_changed_since_last_step")
        self.body.evaluate("""e=>{
          e.focus();const r=document.createRange();r.selectNodeContents(e);
          r.collapse(false);const s=getSelection();s.removeAllRanges();s.addRange(r);
        }""")
        if prefix and isinstance(prefix[-1], Text) and not s["trailingEmpty"]:
            self.page.keyboard.press("Enter")
        if not self.body.evaluate("e=>e.contains(getSelection().anchorNode)"):
            raise Blocked("caret_outside_editor")

    def paste(self, blocks, prefix):
        self.end(prefix)
        html = "".join(b.html for b in blocks)
        plain = "\n\n".join(b.text for b in blocks)
        # Native browser clipboard, with only clean text HTML (no image URLs).
        self.page.evaluate("""async ([h,t])=>navigator.clipboard.write([new ClipboardItem({
          'text/html':new Blob([h],{type:'text/html'}),
          'text/plain':new Blob([t],{type:'text/plain'})
        })])""", [html, plain])
        self.guard()
        self.page.keyboard.press("Control+V")

    def button(self, selector, pattern):
        if not selector:
            raise Blocked("upload_control_not_configured")
        loc = self.page.locator(selector)
        if loc.count() != 1 or not loc.is_visible():
            raise Blocked("upload_control_not_unique")
        label = loc.evaluate("""e=>[e.getAttribute('aria-label'),e.getAttribute('title'),
          e.getAttribute('data-testid'),e.getAttribute('id'),e.innerText].filter(Boolean).join(' ')""")
        if re.search(r"publish|опубликов|публикац|release|schedule|отлож", label, re.I) or not re.search(pattern, label, re.I):
            raise Blocked("unsafe_or_unidentified_upload_control")
        return loc

    def upload(self, data, slot, prefix):
        self.end(prefix)
        self.guard()
        button = self.button(self.upload_selector, r"image|photo|picture|media|фото|картин|изображ|медиа")
        if self.upload_file:
            button.click()
            button = self.button(self.upload_file, r"upload|file|загруз|выбрать|с компьютера")
        self.guard()
        with self.page.expect_file_chooser(timeout=8000) as pending:
            button.click()
        self.guard()
        pending.value.set_files({"name": f"{slot:02d}.jpg", "mimeType": "image/jpeg", "buffer": data})


def inspect(page):
    # Attribute-only discovery; no cookies, body text or credentials.
    return page.evaluate("""()=>Array.from(document.querySelectorAll(
      'input:not([type=password]),textarea,[contenteditable=true],button,[role=button]'))
      .filter(e=>e.getBoundingClientRect().width>0&&e.getBoundingClientRect().height>0)
      .map(e=>({tag:e.tagName,id:e.id||null,testid:e.getAttribute('data-testid'),
        label:e.getAttribute('aria-label'),title:e.getAttribute('title'),
        role:e.getAttribute('role'),editable:e.isContentEditable,type:e.getAttribute('type')}))
      .filter(e=>e.editable||e.tag==='TEXTAREA'||e.type==='text'||
         /image|photo|picture|media|фото|картин|изображ|медиа|upload|загруз/i.test(JSON.stringify(e)))
      .slice(0,60)""")


def main():
    parser = argparse.ArgumentParser(description="Local Dzen draft-only native image import")
    parser.add_argument("article", nargs="?", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inspect", action="store_true")
    mode.add_argument("--check-only", action="store_true", help="Validate the single HTML file without a browser")
    parser.add_argument("--channel", choices=sorted(CHANNELS))
    parser.add_argument("--draft-url", help="Exact URL of the already-open draft, never navigated to automatically")
    parser.add_argument("--title")
    parser.add_argument("--body")
    parser.add_argument("--upload")
    parser.add_argument("--upload-file")
    parser.add_argument("--paragraph", default="p,h2,h3,h4,h5,h6")
    parser.add_argument("--profile", type=Path, default=Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "ZenDraftImporter")
    args = parser.parse_args()
    try:
        if not args.inspect and (not args.article or not args.check_only and not all(
                (args.title, args.body, args.upload))):
            raise Blocked("article_and_editor_selectors_required_use_inspect")
        blocks = None if args.inspect else parse_article(args.article.read_bytes())
        if blocks:
            local = check_layout(blocks, args.channel)
            print(json.dumps(local))
            if args.check_only:
                return 0
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            context = pw.chromium.launch_persistent_context(str(args.profile), headless=False)
            try:
                page = next((p for p in context.pages if p.url == "about:blank"), None) or context.new_page()
                page.goto("https://dzen.ru/studio", wait_until="domcontentloaded")
                input("Войдите самостоятельно, откройте нужный пустой черновик. Щёлкните в теле статьи. Enter: ")
                page = selected_draft(context.pages, args.draft_url)
                if args.inspect:
                    print(json.dumps(inspect(page), ensure_ascii=False, indent=2))
                    return 0
                editor = BrowserEditor(page, args.title, args.body, args.upload, args.paragraph, args.upload_file)
                editor.require_empty()
                print("Проверьте пустой черновик канала «" + CHANNELS[local["channel"]] + "».")
                if input("Введите IMPORT для начала импорта только в черновик: ").strip() != "IMPORT":
                    return 1
                editor.guard()
                u = urlsplit(editor.url)
                context.grant_permissions(["clipboard-read", "clipboard-write"], origin=u.scheme + "://" + u.netloc)
                count = import_article(editor, blocks)
                print(json.dumps({"status": "draft_dom_verified", "images": count, "live_dzen_verified": False,
                                  "publication_authorized": False, "persisted_verified": False}))
                if input("Введите VERIFY для повторной проверки редактора после перезагрузки: ").strip() == "VERIFY":
                    editor.guard()
                    page.reload(wait_until="domcontentloaded")
                    # Keep both the original URL and every already verified upload.
                    editor.guard()
                    editor.check(blocks[1:], timeout=30)
                    editor.check_title(blocks[0].text)
                    # The editor may recover from local browser state. Reloading
                    # the same profile is not an independent server save receipt.
                    print(json.dumps({"status": "draft_reopen_observed", "images": count, "live_dzen_verified": False,
                                      "publication_authorized": False, "persisted_verified": False}))
                input("Проверьте черновик глазами. Enter для закрытия браузера: ")
            except Exception:
                # The existing partial draft is left untouched for inspection.
                input("Импорт остановлен. Проверьте черновик. Не запускайте поверх него повторно. Enter для выхода: ")
                raise
            finally:
                context.close()
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Blocked) else "local_browser_or_file_error"
        print("DZEN_NATIVE_IMPORT_BLOCKED_" + reason, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
