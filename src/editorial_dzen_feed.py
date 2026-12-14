#!/usr/bin/env python3
"""Dzen-compatible RSS 2.0 item and feed construction.

Dzen converts an RSS item into a publication only when the item carries the
elements of its own specification (https://dzen.ru/help/ru/website/rss-modify.html):

* ``title`` is mandatory but ignored during conversion, so the headline must be
  duplicated inside ``content:encoded`` as an ``h1``.
* ``category`` carries the publication method (``native-draft``), the publication
  type (``format-article``), the indexing mode (``index`` / ``noindex``) and the
  commenting mode (``comment-all`` / ``comment-subscribers`` / ``comment-none``).
* ``guid``, ``link``, ``pubDate`` (RFC 822) and ``enclosure`` (the cover image)
  are mandatory; the URL must be human-readable and free of UTM parameters.
* The text of ``content:encoded`` may only use the elements Dzen renders:
  ``p``, ``a``, ``b``, ``i``, ``u``, ``s``, ``h1``-``h4``, ``blockquote``,
  ``ul``/``li``, ``ol``/``li``, ``figure`` and ``img``. Every image must be at
  least 700 pixels wide.

This module builds such an item and verifies it. It never publishes anything
and never authorizes a release: the caller still owns the release decision.
"""
from __future__ import annotations

from datetime import datetime
from email.utils import format_datetime
from html import unescape
from html.parser import HTMLParser
import re
import unicodedata

# Elements Dzen renders inside content:encoded. The figure caption is part of
# the figure element of Dzen's own example of a marked-up feed.
ALLOWED_TAGS = frozenset({
    "p", "a", "b", "i", "u", "s", "h1", "h2", "h3", "h4",
    "blockquote", "ul", "ol", "li", "figure", "figcaption", "img",
})
# Elements that carry no meaning of their own: their text stays, the tag goes.
UNWRAPPED_TAGS = frozenset({"span", "div", "section", "article", "font", "small", "sup", "sub"})
# Elements replaced by their Dzen-supported equivalent.
RENAMED_TAGS = {"strong": "b", "em": "i", "ins": "u", "del": "s", "mark": "b"}
VOID_TAGS = frozenset({"img", "br"})
MIN_IMAGE_WIDTH = 700
MAX_ITEMS_PER_SUBMISSION = 500
# Dzen asks for the material of the last two or three days only.
RECENT_DAYS = 3


class FeedContractError(ValueError):
    """The item does not satisfy the Dzen feed contract."""


def publication_time(value):
    """Parse the dated release contract before replay or rendering an RSS item.

    fromisoformat alone also accepts naive times and normalizes offsets
    such as +03:60, silently moving the intended publication by an hour.
    """
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?"
            r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value, re.ASCII):
        raise FeedContractError("publish_at_invalid")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise FeedContractError("publish_at_invalid") from None


def _escape(value):
    return (value.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _escape_text(value):
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


def anchor_id(text, taken=()):
    """A Latin anchor for a heading, as Dzen's own example uses."""
    slug = ""
    for char in (text or "").lower():
        char = _TRANSLIT.get(char, char)
        if char.isalnum() and char.isascii():
            slug += char
        elif slug and not slug.endswith("_"):
            slug += "_"
    slug = slug.strip("_") or "section"
    candidate, index = slug, 1
    while candidate in taken:
        index += 1
        candidate = f"{slug}_{index}"
    return candidate


def non_reader_element(tag, attrs):
    """Markup whose contents must not be exposed by dropping the wrapper."""
    if tag in {"script", "style", "template"}:
        return True
    for name, value in attrs:
        if name in {"hidden", "data-private"}:
            return True
        if name == "style" and re.search(
                r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!\s*important\s*)?(?:;|$)",
                value or "", re.I):
            return True
    return False


class _ReaderOnly(HTMLParser):
    def handle_starttag(self, tag, attrs):
        if non_reader_element(tag, attrs):
            # Never silently change reviewed prose or the order of its images.
            raise FeedContractError("non_reader_markup")


def has_non_reader_markup(body):
    parser = _ReaderOnly()
    try:
        parser.feed(body)
        parser.close()
    except FeedContractError:
        return True
    return False


class _Sanitizer(_ReaderOnly):
    """Rebuilds an article body with the elements Dzen accepts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.stack = []
        self.images = []
        self.headings = []
        self.title = None

    # -- helpers ------------------------------------------------------
    def _open(self, tag, attrs):
        if tag in UNWRAPPED_TAGS or tag in VOID_TAGS and tag != "img":
            return
        tag = RENAMED_TAGS.get(tag, tag)
        if tag not in ALLOWED_TAGS:
            return
        allowed = {"a": ("href",), "img": ("src", "alt"), "h1": ("id",), "h2": ("id",),
                   "h3": ("id",), "h4": ("id",)}
        kept = []
        for name, value in attrs:
            if name in allowed.get(tag, ()):
                kept.append((name, value))
        if tag == "img":
            src = dict(kept).get("src") or ""
            alt = dict(kept).get("alt") or ""
            self.images.append(src)
            self.parts.append(f'<img src="{_escape(src)}" alt="{_escape(alt)}">')
            return
        rendered = "".join(f' {name}="{_escape(value)}"' for name, value in kept)
        self.parts.append(f"<{tag}{rendered}>")
        self.stack.append(tag)

    def _close(self, tag):
        tag = RENAMED_TAGS.get(tag, tag)
        if tag in UNWRAPPED_TAGS or tag in VOID_TAGS:
            return
        if tag not in ALLOWED_TAGS:
            return
        if tag not in self.stack:
            return
        while self.stack:
            open_tag = self.stack.pop()
            self.parts.append(f"</{open_tag}>")
            if open_tag == tag:
                break

    # -- HTMLParser interface ----------------------------------------
    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag == "h1":
            self.headings.append("open")
        if tag in VOID_TAGS:
            if tag == "img":
                self._open(tag, attrs)
            else:
                self.parts.append(" ")
            return
        self._open(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "h1":
            self.headings.append("close")
        self._close(tag)

    def handle_data(self, data):
        if not data:
            return
        self.parts.append(_escape_text(data))

    def result(self):
        while self.stack:
            self.parts.append(f"</{self.stack.pop()}>")
        return "".join(self.parts)


def _parse_body(body_html):
    if not isinstance(body_html, str) or not body_html.strip():
        raise FeedContractError("body_empty")
    parser = _Sanitizer()
    parser.feed(body_html)
    parser.close()
    return parser


def sanitize_body(body_html):
    """Return the rendered body and image references in display order."""
    parser = _parse_body(body_html)
    return parser.result(), parser.images


def _paragraphs_of(fragment):
    """The plain text of every paragraph of a sanitized fragment."""
    return [re.sub(r"<[^>]+>", "", part).strip()
            for part in re.findall(r"<p>(.*?)</p>", fragment, re.S)]


def add_contents_anchors(body):
    """Turn the table of contents into a linked list and anchor the headings.

    Dzen renders a table of contents when a heading carries an ``id`` and the
    text links to it. The article body carries the contents as plain
    paragraphs right after the «Оглавление» heading; this turns those
    paragraphs into a list of links and gives every matching section heading
    the anchor it points to.
    """
    marker = re.search(r"<h2>Оглавление</h2>", body)
    if not marker:
        return body, {}
    tail = body[marker.end():]
    listed = []
    position = 0
    for match in re.finditer(r"\s*<p>(.*?)</p>", tail, re.S):
        if match.start() != position:
            break
        text = re.sub(r"<[^>]+>", "", match.group(1)).strip()
        if not text:
            break
        listed.append((match.group(1), text))
        position = match.end()
    if not listed:
        return body, {}
    # A contents entry becomes a link only when a heading of the body carries
    # the same text; an entry without a heading stays plain, so the feed never
    # contains an anchor that points nowhere.
    # Resolve each entry only against the sections AFTER the contents.
    # Never discard an unmatched item or produce ambiguous duplicate IDs.
    remainder = tail[position:]
    heading = re.compile(r"<(h[234])>(.*?)</\1>", re.S)
    available = [m[2] for m in heading.finditer(remainder)]
    anchors, taken = {}, set(re.findall(r'\bid="([^"]+)"', body))
    for _, text in listed:
        if available.count(text) == 1 and text not in anchors:
            anchor = anchor_id(text, taken)
            taken.add(anchor)
            anchors[text] = anchor
    if not anchors:
        return body, {}
    items = "".join(f'<li><a href="#{anchors[text]}">{text}</a></li>'
                    if text in anchors else f"<li>{html}</li>" for html, text in listed)

    def anchor_heading(match):
        tag, text = match.groups()
        if text not in anchors:
            return match.group()
        return f'<{tag} id="{anchors[text]}">{text}</{tag}>'

    body = body[:marker.end()] + "<ul>" + items + "</ul>" + heading.sub(anchor_heading, remainder)
    return body, anchors


def headline_problem(title, body):
    """The editor and the exported article must carry one identical headline."""
    first = re.match(r"<h1>(.*?)</h1>", body, re.S)
    if not first:
        return "title_not_duplicated"
    if len(re.findall(r"<\s*/?\s*h1(?=[\s/>])", body, re.I)) != 2:
        return "headline_count_invalid"
    if not title or not title.strip() or first[1] != _escape_text(title):
        return "headline_conflict"
    return None


def split_source_headline(title, body_html):
    """Return whether the page already carries its title and the sanitized RSS remainder."""
    if not isinstance(title, str) or not title.strip():
        raise FeedContractError("title_missing")
    parser = _parse_body(body_html)
    # Auto-closing the sanitized feed must not disguise a broken source page.
    if parser.headings not in ([], ["open", "close"]):
        raise FeedContractError("headline_count_invalid")
    sanitized = parser.result()
    # Legacy bodies have no embedded headline. Remove a leading one only
    # when its visible text agrees and no image, link or target would vanish.
    sanitized = sanitized.strip()
    heading = re.match(r'<h1(?: id="([^"]*)")?>(.*?)</h1>', sanitized, re.S)
    if heading:
        visible = re.sub(r"</?(?:b|i|u|s)>", "", heading[2])
        if "<" in visible or unescape(visible).split() != title.split():
            raise FeedContractError("headline_conflict")
        sanitized = sanitized[heading.end():].strip()
        if heading[1] and f'href="#{heading[1]}"' in sanitized:
            raise FeedContractError("headline_anchor_referenced")
    if re.search(r"<h1(?=[\s/>])", sanitized):
        raise FeedContractError("headline_count_invalid")
    return bool(heading), sanitized


def item_body(title, body_html):
    """The `content:encoded` body of one item.

    The headline is the first element of the body, because Dzen ignores the
    `title` element of the item during conversion.
    """
    _, sanitized = split_source_headline(title, body_html)
    sanitized, _ = add_contents_anchors(sanitized)
    if not sanitized:
        raise FeedContractError("body_empty")
    return f"<h1>{_escape_text(title)}</h1>{sanitized}"


def image_widths_ok(paths, widths):
    """True when every image of the item is at least 700 pixels wide."""
    for path in paths:
        width = widths.get(path)
        if not isinstance(width, int) or width < MIN_IMAGE_WIDTH:
            return False
    return True


def jpeg_size(raw):
    """The pixel size of a JPEG, read from its header.

    The site build must know the real width of every published image, because
    Dzen rejects an image narrower than 700 pixels. Reading the header keeps
    the check independent of an image library.
    """
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 4:
        return None
    data = bytes(raw)
    if data[:2] != b"\xff\xd8":
        return None
    index = 2
    while index < len(data) - 9:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if index + 4 > len(data):
            return None
        length = int.from_bytes(data[index + 2:index + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            height = int.from_bytes(data[index + 5:index + 7], "big")
            width = int.from_bytes(data[index + 7:index + 9], "big")
            return (width, height)
        index += 2 + length
    return None


def human_readable_url(url):
    """A URL Dzen accepts: readable path, no tracking parameters."""
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    if re.search(r"[?&](utm_|yclid|ymclid|_openstat|fbclid|gclid)=", url, re.I):
        return False
    if "?" in url or "#" in url:
        return False
    return True


def build_item(*, title, link, guid, date, description, body_html, cover_url,
               cover_type="image/jpeg", cover_length=None,
               publication="native-draft", format_type="format-article",
               indexing="index", comments="comment-all"):
    """One Dzen item as an XML fragment."""
    if publication not in ("native-draft",):
        raise FeedContractError("publication_method_invalid")
    if format_type not in ("format-article", "format-post"):
        raise FeedContractError("publication_format_invalid")
    if indexing not in ("index", "noindex"):
        raise FeedContractError("indexing_invalid")
    if comments not in ("comment-all", "comment-subscribers", "comment-none"):
        raise FeedContractError("comments_invalid")
    if not human_readable_url(link):
        raise FeedContractError("link_not_human_readable")
    if not isinstance(guid, str) or not guid.strip():
        raise FeedContractError("guid_missing")
    if not isinstance(date, datetime):
        raise FeedContractError("pubdate_invalid")
    body = item_body(title, body_html)
    parts = [
        f"<title>{_escape_text(title)}</title>",
        f"<link>{_escape_text(link)}</link>",
        f"<guid>{_escape_text(guid)}</guid>",
        f"<pubDate>{format_datetime(date)}</pubDate>",
        f"<description>{_escape_text(description or '')}</description>",
        f"<category>{publication}</category>",
        f"<category>{format_type}</category>",
        f"<category>{indexing}</category>",
        f"<category>{comments}</category>",
    ]
    if cover_url:
        length = f' length="{int(cover_length)}"' if isinstance(cover_length, int) and cover_length > 0 else ""
        parts.append(f'<enclosure url="{_escape(cover_url)}" type="{_escape(cover_type)}"{length}/>')
    parts.append(f"<content:encoded><![CDATA[{body}]]></content:encoded>")
    return "".join(parts)


def build_feed(*, title, link, description, items, language="ru",
               last_build=None, extra_namespaces=()):
    """A complete RSS 2.0 feed with Dzen's item structure."""
    namespaces = ['xmlns:content="http://purl.org/rss/1.0/modules/content/"']
    namespaces.extend(extra_namespaces)
    head = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<rss version="2.0" {" ".join(namespaces)}>'
        "<channel>"
        f"<title>{_escape_text(title)}</title>"
        f"<link>{_escape_text(link)}</link>"
        f"<description>{_escape_text(description)}</description>"
        f"<language>{_escape_text(language)}</language>"
    )
    if last_build:
        head += f"<lastBuildDate>{format_datetime(last_build)}</lastBuildDate>"
    tail = "</channel></rss>"
    return head + "".join(items) + tail


def check_item(fragment):
    """Verify one rendered item against the Dzen contract.

    Returns a list of fixed codes; an empty list means the item is acceptable.
    """
    problems = []
    for name in ("title", "link", "guid", "pubDate", "description"):
        if not re.search(rf"<{name}>.*?</{name}>", fragment, re.S):
            problems.append(f"{name}_missing")
    for value in ("native-draft", "format-article", "index", "comment-all"):
        if f"<category>{value}</category>" not in fragment:
            problems.append(f"category_{value}_missing")
    if "<enclosure " not in fragment:
        problems.append("enclosure_missing")
    match = re.search(r"<content:encoded><!\[CDATA\[(.*?)\]\]></content:encoded>", fragment, re.S)
    if not match:
        problems.append("content_encoded_missing")
        return problems
    body = match.group(1)
    title = re.search(r"<title>(.*?)</title>", fragment, re.S)
    issue = headline_problem(unescape(title[1]) if title else "", body)
    if issue:
        problems.append(issue)
    for tag in re.findall(r"<\s*/?\s*([a-zA-Z0-9]+)", body):
        if tag.lower() not in ALLOWED_TAGS:
            problems.append(f"tag_{tag.lower()}_not_allowed")
            break
    else:
        if has_non_reader_markup(body):
            problems.append("non_reader_markup")
    if "media:content" in fragment:
        problems.append("media_content_rejected")
    return problems
