"""Private RSS preflight. This module neither publishes nor authorizes release."""
from html import escape
import io
import json
import re
from zipfile import ZipFile, BadZipFile
from urllib.parse import urlsplit

from .editorial_ai_check import threshold_review
from .editorial_dzen_transfer import transfer_zip
from .editorial_memory import digest
from .editorial_image_provenance import image_record, metadata_matches
from .editorial_manifest import delivery_hashes
from .editorial_plan_contract import checkpoint_record
from .editorial_review import canonical, working_heading_issues, CTA
from .editorial_subscription import approved_url, split_cta
from .editorial_rss_body import rss_article
from .editorial_channels import LEGENDS_CHANNELS


class PreflightBlocked(ValueError):
    pass


def _subscription_link_matches(last, channel, *, require_invitation=True):
    target = approved_url(channel)
    split = split_cta(last["text"], channel, target)
    if not split or (require_invitation and not CTA.search(last["text"])):
        return False
    before, name, after = split
    # Checking just the label and URL would accept the wrong occurrence
    # when the author also mentioned the channel before the actual CTA.
    expected = f'<p>{escape(before)}<a href="{escape(target, quote=True)}">{escape(name)}</a>{escape(after)}</p>'
    rendered = last["html"].replace("<strong>", "").replace("</strong>", "")
    return last["links"] == [{"url": target, "text": name}] and rendered == expected


def reviewed_layout(blocks, rows, channel, article, facts, *, release=False, expected_title=None):
    """Match the transfer's ordered blocks to the reviewed article, without authorizing release."""
    sections, intro = article["sections"], article["intro"]
    if expected_title is not None and (not blocks or blocks[0].get("text") != expected_title):
        raise PreflightBlocked("article_title_mismatch")
    kinds = [block["kind"] for block in blocks]
    first_image = kinds.index("image")
    if (first_image < 2 or kinds[0] != "title" or
            kinds[1] != "heading" or blocks[1].get("text") != "Оглавление"
            or any(k != "paragraph" for k in kinds[2:first_image])):
        raise PreflightBlocked("layout_contents_invalid")
    headings = [section["heading"] for section in sections]
    if [b.get("text") for b in blocks[2:first_image]] != headings:
        raise PreflightBlocked("layout_contents_invalid")
    position = first_image + 1
    for paragraph in intro:
        if (position >= len(blocks) or kinds[position] != "paragraph"
                or blocks[position].get("text") != paragraph):
            raise PreflightBlocked("layout_intro_invalid")
        position += 1
    for section in sections:
        if (position + 1 >= len(blocks) or blocks[position].get("kind") != "heading"
                or blocks[position].get("text") != section["heading"]
                or blocks[position + 1].get("kind") != "image"):
            raise PreflightBlocked("layout_section_invalid")
        position += 2
        for paragraph in section["paragraphs"]:
            if (position >= len(blocks) or kinds[position] != "paragraph"
                    or blocks[position].get("text") != paragraph):
                raise PreflightBlocked("layout_prose_invalid")
            position += 1
    # A sources appendix is derived from the exact QA evidence, never
    # arbitrary extra paragraphs appended after the reviewed prose.
    urls = list(dict.fromkeys(r["source"] for r in facts.get("evidence", [])))
    if release and channel not in LEGENDS_CHANNELS and (
            not urls or any(urlsplit(url).scheme != "https" or not urlsplit(url).hostname for url in urls)):
        raise PreflightBlocked("fact_sources_missing")
    expected = ([("heading", "Научные источники")] + [("paragraph", u) for u in urls]
                if urls else [])
    if [(b["kind"], b.get("text")) for b in blocks[position:]] != expected:
        raise PreflightBlocked("layout_appendix_invalid")
    if release or expected_title is not None:
        last = blocks[position - 1]
        # Restoration checks that the original named link is still in place.
        # The editorial wording requirement remains mandatory for release.
        if (not _subscription_link_matches(last, channel, require_invitation=release)
                or any(b.get("links") for b in blocks if b is not last)):
            raise PreflightBlocked("article_subscription_link_invalid")
    image_blocks = [block for block in blocks if block["kind"] == "image"]
    if [b["sha256"] for b in image_blocks] != [r["sha256"] for r in rows]:
        raise PreflightBlocked("image_order_mismatch")
    return image_blocks


def preflight(article_id, word, report_bytes, rows, image_bytes, *, release=False, title_sha256=None):
    """Validate a single fresh package; callers must obtain all bytes privately.

    The result is a non-authorizing preview and an integrity record, not proof
    of the truth of QA findings or permission to reuse any image.
    """
    if not isinstance(article_id, str) or not re.fullmatch(
            r"agent:[a-f0-9-]{36}/(?:science|legends|cinema)/[1-9]", article_id):
        raise PreflightBlocked("article_id_invalid")
    channel = article_id.split("/")[1]
    if not isinstance(word, bytes) or not isinstance(report_bytes, bytes):
        raise PreflightBlocked("artifact_invalid")
    try:
        report = checkpoint_record(report_bytes, "package_invalid")
        article = report["article"]
        text_hash = digest(canonical(article))
        sections = article["sections"]
        intro = article["intro"]
        if (report["text_sha256"] != text_hash or not 6 <= len(sections) <= 7
                or not 1 <= len(intro) <= 2 or not all(s["paragraphs"] for s in sections)
                or len({s["heading"].strip().casefold() for s in sections}) != len(sections)
                or working_heading_issues(article) or len(rows) != len(sections) + 1
                or len(image_bytes) != len(rows)):
            raise PreflightBlocked("article_or_images_invalid")
        if (report.get("issues") != [] or threshold_review(report.get("detectors", {}))["status"] != "completed"
                or any(report.get(k, {}).get("status") != "completed"
                for k in ("grammar", "editorial", "model_a"))
                or report.get("editorial", {}).get("issues")
                or report.get("facts", {}).get("issues")
                or report.get("facts", {}).get("status") not in
                ({"not_applicable"} if channel in LEGENDS_CHANNELS else {"completed"})):
            raise PreflightBlocked("quality_incomplete")
        hashes = [row["sha256"] for row in rows]
        if ("image_sha256" in report and report["image_sha256"] != hashes
                or not metadata_matches(report, rows)
                or release and report.get("contact_sheet", {}).get("reviewed_set_matches") is not True):
            raise PreflightBlocked("image_review_mismatch")
        for row, raw in zip(rows, image_bytes):
            if not isinstance(raw, bytes) or digest(raw) != row["sha256"]:
                raise PreflightBlocked("image_digest_mismatch")
        with ZipFile(io.BytesIO(transfer_zip(word, len(rows), channel=channel))) as archive:
            blocks = json.loads(archive.read("manifest.json"))["blocks"]
            image_blocks = reviewed_layout(blocks, rows, channel, article, report["facts"], release=release)
            # The canonical prose digest excludes the headline.
            if title_sha256 is not None and digest(blocks[0]["text"]) != title_sha256:
                raise PreflightBlocked("article_title_mismatch")
            if any(digest(archive.read(b["file"])) != b["sha256"] for b in image_blocks):
                raise PreflightBlocked("embedded_image_mismatch")
        feed = rss_article(word, len(rows), channel, rows, namespace=digest(article_id))
    except PreflightBlocked:
        raise
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, BadZipFile) as exc:
        raise PreflightBlocked("package_invalid") from exc
    return {"schema": "zen-rss-private-preflight-v1", "article": article_id,
            "text_sha256": text_hash, "docx_sha256": digest(word),
            "quality_sha256": digest(report_bytes),
            "image_sha256": [r["sha256"] for r in rows],
            "rights_status": [r.get("rights_status", "unknown") for r in rows],
            "preview_ready": True, "publication_authorized": False,
            "public_release_status": "blocked_missing_independent_release_evidence",
            "rss": feed}


def inspect_private(store, article_id, quality_sha256):
    """Read one private package by explicit IDs; never write or change its status."""
    if not isinstance(article_id, str) or not re.fullmatch(
            r"agent:[a-f0-9-]{36}/(?:science|legends|cinema)/[1-9]", article_id):
        raise PreflightBlocked("article_id_invalid")
    if not isinstance(quality_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", quality_sha256):
        raise PreflightBlocked("quality_id_invalid")
    prefix = "articles/" + digest(article_id) + "/"
    channel = article_id.split("/")[1]

    def read(name):
        raw, _ = store.read(prefix + name)
        if not isinstance(raw, bytes):
            raise PreflightBlocked("private_artifact_missing")
        return raw

    try:
        manifest = checkpoint_record(read("delivery/manifest.json"), "private_manifest_mismatch")
        count = manifest.get("images")
        if (manifest.get("article") != article_id or manifest.get("publication_authorized") is not False
                or manifest.get("quality_sha256", quality_sha256) != quality_sha256
                or type(count) is not int or count not in (7, 8)):
            raise PreflightBlocked("private_manifest_mismatch")
        source_hash, visible = delivery_hashes(manifest)
        word = read("delivery/article.docx")
        report = read("quality/" + quality_sha256 + ".json")
        if manifest.get("sha256") != digest(word) or digest(report) != quality_sha256:
            raise PreflightBlocked("private_manifest_mismatch")
        rows = [image_record(read(f"accepted/{i}.json")) for i in range(count)]
        names = [row["file"] for row in rows]
        if any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.jpg", name)
               for name in names) or len(set(names)) != count:
            raise PreflightBlocked("image_filename_invalid")
        images = [read(f"{channel}/images/{name}") for name in names]
        result = preflight(article_id, word, report, rows, images, title_sha256=manifest.get("title_sha256"))
        if visible is not None and visible != result["text_sha256"]:
            raise PreflightBlocked("private_manifest_mismatch")
        result["source_markdown_sha256"] = source_hash
        if "quality_sha256" in manifest:
            if json.loads(report).get("source_markdown_sha256") != source_hash:
                raise PreflightBlocked("private_manifest_mismatch")
            result["qa_link_status"] = "delivery_manifest_pinned"
        else:
            result["qa_link_status"] = "caller_selected_not_pinned_by_delivery_manifest"
        return result
    except PreflightBlocked:
        raise
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise PreflightBlocked("private_artifact_invalid") from exc
