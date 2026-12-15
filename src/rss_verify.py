#!/usr/bin/env python3
"""Verify built RSS feeds for each channel against the Dzen contract.

Never populates or publishes a feed. The checks follow the Dzen specification
for a publisher feed: the mandatory elements of an item, the category values
that carry the publication method, the format, the indexing and the
commenting mode, and the element set of the article text. Referenced JPEGs
and the cover's metadata must match the files in the local build.
"""
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
import io
import json
import re
import sys
import stat


if __package__:
    from .editorial_dzen_feed import MIN_IMAGE_WIDTH, has_non_reader_markup, headline_problem
else:
    from editorial_dzen_feed import MIN_IMAGE_WIDTH, has_non_reader_markup, headline_problem

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
FEEDS = {"cinema", "legends", "science", "all"}
CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"
REQUIRED_CATEGORIES = ("native-draft", "format-article", "index", "comment-all")
MAX_JPEG_BYTES = 15_000_000
MAX_JPEG_PIXELS = 22_000_000
ASSET_PATH = re.compile(r"/assets/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+\.jpg", re.ASCII)
ALLOWED_TAGS = frozenset({
    "p", "a", "b", "i", "u", "s", "h1", "h2", "h3", "h4",
    "blockquote", "ul", "ol", "li", "figure", "figcaption", "img",
})


class FeedImages(HTMLParser):
    """Use the reader's image order and reject missing/ambiguous src attributes."""

    def __init__(self):
        super().__init__()
        self.sources = []

    def handle_starttag(self, tag, attrs):
        if tag != "img":
            return
        sources = [value for key, value in attrs if key == "src"]
        if len(sources) != 1 or not sources[0]:
            raise ValueError("rss_image_url_invalid")
        self.sources.append(sources[0])


def site_image(url, origin, site):
    """Resolve only a canonical path inside this build, with no external reads."""
    try:
        parts = urlsplit(url)
        path = parts.path
        if (url != f"https://{origin}{path}" or parts.netloc != origin
                or not ASSET_PATH.fullmatch(path)
                or any(segment in (".", "..") for segment in path.split("/"))):
            raise ValueError()
        asset = site / path[1:]
        if asset.resolve() != asset:
            raise ValueError()
        return asset
    except (ValueError, RuntimeError, TypeError):
        raise ValueError("rss_image_url_invalid") from None


def image_result(path):
    """Return file length and a fixed diagnostic, decoding the actual JPEG."""
    # The deploy CLI already installs Pillow; the existing XML-only API does not require it.
    from PIL import Image

    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return None, "rss_image_unreadable"
        with path.open("rb") as stream:
            raw = stream.read(MAX_JPEG_BYTES + 1)
    except FileNotFoundError:
        return None, "rss_image_missing"
    except OSError:
        return None, "rss_image_unreadable"
    if not raw or len(raw) > MAX_JPEG_BYTES:
        return None, "rss_image_invalid_jpeg"
    try:
        with Image.open(io.BytesIO(raw), formats=("JPEG",)) as image:
            if image.width * image.height > MAX_JPEG_PIXELS:
                return None, "rss_image_invalid_jpeg"
            if image.width < MIN_IMAGE_WIDTH:
                return None, "rss_image_too_narrow"
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None, "rss_image_invalid_jpeg"
    return len(raw), None


def verify_images(item, channel_link, site, checked):
    """Prove local cover and body assets, not remote reachability or Dzen import."""
    try:
        channel_url = urlsplit(channel_link or "")
        if (channel_url.scheme != "https" or not channel_url.hostname
                or channel_url.username or channel_url.password
                or channel_url.query or channel_url.fragment):
            raise ValueError()
    except ValueError:
        raise ValueError("rss_image_origin_invalid") from None
    cover = item.findall("enclosure")
    if len(cover) != 1:
        raise ValueError("rss_cover_ambiguous")
    cover = cover[0]
    if cover.get("type") != "image/jpeg":
        raise ValueError("rss_cover_type_invalid")
    if not re.fullmatch(r"[1-9][0-9]{0,7}", cover.get("length", "")):
        raise ValueError("rss_cover_length_invalid")
    parser = FeedImages()
    parser.feed(item.findtext(CONTENT_NS + "encoded"))
    parser.close()
    if not parser.sources:
        raise ValueError("rss_images_missing")
    if cover.get("url") != parser.sources[0]:
        raise ValueError("rss_cover_not_first_image")
    for index, src in enumerate(parser.sources):
        path = site_image(src, channel_url.netloc, site)
        if path not in checked:
            checked[path] = image_result(path)
        length, reason = checked[path]
        if reason is not None:
            raise ValueError(reason)
        if index == 0 and length != int(cover.get("length")):
            raise ValueError("rss_cover_length_mismatch")


def validate(*, verify_assets=False):
    """Existing XML checks, with mandatory asset validation at the deploy CLI."""
    result = {}
    site = SITE.resolve()
    checked = {}
    for channel in sorted(FEEDS):
        path = SITE / "feeds" / (channel + ".xml")
        if not path.is_file():
            result[channel] = {"valid": False, "reason": "missing_feed"}
            continue
        try:
            root = ET.parse(path).getroot()
            target = root.find("channel")
            if root.tag != "rss" or target is None or not target.findtext("title"):
                raise ValueError("Not a valid RSS 2.0 channel")
            items = target.findall("item")
            # An article appears in both its channel and the combined feed;
            # only an identity repeated within one feed is a collision.
            identities = {"guid": set(), "link": set()}
            for item in items:
                problems = item_problems(item)
                if problems:
                    raise ValueError(",".join(problems))
                for name, seen in identities.items():
                    value = item.findtext(name).strip()
                    if value in seen:
                        raise ValueError(f"{name}_duplicate")
                    seen.add(value)
                if verify_assets:
                    verify_images(item, target.findtext("link"), site, checked)
            result[channel] = {"valid": True, "item_count": len(items)}
        except (ET.ParseError, OSError, ValueError) as exc:
            result[channel] = {"valid": False, "reason": str(exc)}
    return result


def item_problems(item):
    """The fixed codes of the problems of one item of a Dzen feed."""
    problems = []
    for name in ("title", "link", "guid", "pubDate"):
        if not (item.findtext(name) or "").strip():
            problems.append(f"{name}_missing")
        elif name in ("guid", "link") and len(item.findall(name)) != 1:
            problems.append(f"{name}_ambiguous")
    categories = [row.text for row in item.findall("category")]
    for value in REQUIRED_CATEGORIES:
        if value not in categories:
            problems.append(f"category_{value}_missing")
    whole = item.findtext(CONTENT_NS + "encoded")
    if not whole:
        problems.append("content_encoded_missing")
        return problems
    issue = headline_problem(item.findtext("title"), whole)
    if issue:
        problems.append(issue)
    for tag in re.findall(r"<\s*/?\s*([a-zA-Z0-9]+)", whole):
        if tag.lower() not in ALLOWED_TAGS:
            problems.append(f"tag_{tag.lower()}_not_allowed")
            break
    else:
        if has_non_reader_markup(whole):
            problems.append("non_reader_markup")
    if item.find("enclosure") is None:
        problems.append("enclosure_missing")
    return problems


if __name__ == "__main__":
    checks = validate(verify_assets=True)
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    if not all(row["valid"] for row in checks.values()):
        sys.exit(1)
