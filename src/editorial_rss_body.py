"""RSS-ready article body: the full text of one approved article with its images.

The RSS feed of a channel must carry the complete material, including every
illustration, so that an external editor receives the article as a whole
instead of text with a picture list next to it.

The body is derived from the same verified Word package that the owner
receives, so the feed and the delivered file cannot drift apart. Image
references are site-relative paths under ``/assets/``; the static build
rewrites them to absolute URLs.

This module never publishes anything: it only renders HTML.
"""
from html import escape
import io
import json
import re
from zipfile import ZipFile

from .editorial_dzen_transfer import transfer_zip


def rss_body_html(word, image_count, assets):
    """Full article HTML with the images inline at their exact positions.

    `assets` maps the SHA-256 of every image to its published path, for
    example ``"/assets/science/image-00.jpg"``. A missing or unknown image
    is an error: a feed item must never show a broken or missing picture.
    """
    if not isinstance(assets, dict):
        raise ValueError("rss_body_assets_invalid")
    with ZipFile(io.BytesIO(transfer_zip(word, image_count))) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        blocks = manifest["blocks"]
        parts, titles, seen = [], [], set()
        for block in blocks:
            if block["kind"] == "image":
                sha = block["sha256"]
                path = assets.get(sha)
                if not isinstance(path, str) or not path.startswith("/assets/") or ".." in path:
                    raise ValueError("rss_body_image_path_invalid")
                if sha in seen:
                    raise ValueError("rss_body_duplicate_image")
                seen.add(sha)
                parts.append('<figure><img src="' + escape(path, quote=True) + '" alt=""></figure>')
                continue
            if block["kind"] == "title":
                title = block["text"]
                titles.append(title)
                parts.append("<h1>" + escape(title) + "</h1>")
                continue
            if block["kind"] == "heading":
                parts.append("<h2>" + escape(block["text"]) + "</h2>")
                continue
            parts.append(block["html"])
    if len(seen) != image_count or len(titles) != 1:
        raise ValueError("rss_body_incomplete")
    return "".join(parts)


def image_paths(body_html):
    """Every image path used by a rendered body, in order."""
    import re
    return re.findall(r'<img\s+src="([^"]+)"', body_html or "")


def asset_path(channel, name):
    """Published path of one accepted image of a channel."""
    if (not isinstance(channel, str) or not re.fullmatch(r"[a-z]{4,20}", channel)
            or not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]+\.jpg", name)
            or ".." in name):
        raise ValueError("rss_body_asset_name_invalid")
    return "/assets/" + channel + "/" + name


def rss_article(word, image_count, channel, rows):
    """RSS-ready body plus the asset list it references.

    `rows` are the accepted image records of the article; each one must
    correspond to an image of the package. The returned body carries every
    illustration of the article inline, so a feed reader receives the whole
    material at once.
    """
    if not isinstance(rows, list) or len(rows) != image_count:
        raise ValueError("rss_body_rows_invalid")
    assets = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("sha256"), str):
            raise ValueError("rss_body_rows_invalid")
        assets[row["sha256"]] = asset_path(channel, row["file"])
    body = rss_body_html(word, image_count, assets)
    return {"body_html": body, "image_paths": image_paths(body),
            "image_files": [f"content/assets/{channel}/{row['file']}" for row in rows]}
