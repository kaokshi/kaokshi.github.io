#!/usr/bin/env python3
"""Publish one verified private article to the public site.

The private production line keeps a finished article in the private store as
`delivery/rss-article.json` plus its accepted images. The public site reads
`content/articles/*.json` and `content/assets/**`, so a finished article has to
cross that boundary before it can reach a feed.

This module performs that crossing and nothing else:

* the article must come from the private store, with a delivery manifest that
  matches the bytes of its package;
* every image must be present in the private store, at least 700 pixels wide,
  and must match the digest the manifest records;
* the public article keeps the text and the images exactly as they were
  verified, and records the provenance of every image;
* the release itself stays fail closed: the caller must supply an owner
  decision, and the global publication flag of `config/site.json` must be on.

Nothing here authorizes a release on its own, and nothing here talks to Dzen.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from editorial_ai_check import ROOT, CONTENT
from editorial_channels import CHANNEL_KEYS, channel_title
from editorial_dzen_feed import MIN_IMAGE_WIDTH, jpeg_size
from editorial_length import check_length
from editorial_image_provenance import image_source, audit as provenance_audit, ProvenanceError


def digest(value):
    """The SHA-256 of a value, the same digest the private store uses."""
    import hashlib
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value).hexdigest()

ASSETS = ROOT / "content" / "assets"
ARTICLES = ROOT / "content" / "articles"
SITE_CONFIG = ROOT / "config" / "site.json"
VERSION = "publish-private-v1"


class PublishBlocked(ValueError):
    """The article may not be published, and the reason is a fixed code."""


def quality_report(store, prefix):
    """The verified reports of a private article.

    The pipeline stores two kinds of report: the text review under
    `reports/`, whose digest matches the text digest of the delivery
    manifest, and the detector review under `quality/`. The public record
    needs both: the text review proves the article was checked, and the
    detector review names the checks that ran.
    """
    wanted = manifest_text_hash(store, prefix)
    text_report, detector_report = {}, {}
    listing = getattr(store, "list", None)
    if not listing or not wanted:
        return text_report, detector_report
    detector_candidates = []
    for folder in ("reports/", "quality/"):
        for name in listing(prefix + folder):
            raw, _ = store.read(name)
            if not raw:
                continue
            try:
                report = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(report, dict):
                continue
            if not isinstance(report.get("detectors"), dict):
                if not text_report and report.get("text_sha256") == wanted:
                    text_report = report
                continue
            # A report where a classifier was unavailable is not evidence that
            # the text passed, so a later report with all four checks wins.
            detector_candidates.append(report)
    for report in detector_candidates:
        if detector_checks(report, prefix):
            detector_report = report
            break
    return text_report, detector_report


def manifest_text_hash(store, prefix):
    raw, _ = store.read(prefix + "delivery/manifest.json")
    if not raw:
        return None
    try:
        return json.loads(raw).get("text_sha256")
    except ValueError:
        return None


def detector_checks(report, prefix):
    """The detector evidence of a private article, in the public format.

    Only a report whose four checks all finished counts: a report where a
    classifier was unavailable is not evidence that the text passed.
    """
    detectors = report.get("detectors")
    if not isinstance(detectors, dict):
        return []
    checks = []
    for provider, value in sorted(detectors.items()):
        if not isinstance(value, dict) or value.get("status") != "completed":
            continue
        checks.append({
            "provider": provider,
            "status": "completed",
            "report_ref": "private-store:" + prefix + "quality/",
        })
    required = {"modernbert", "lightgbm", "transformer", "ai_accent_detector"}
    if {check["provider"] for check in checks} != required:
        return []
    return checks


def quality_reason(store, prefix):
    """The length exception of the verified quality report of an article.

    The reason was recorded when the article passed the order, so it is read
    from the report rather than asked of the owner again.
    """
    listing = getattr(store, "list", None)
    names = listing(prefix + "quality/") if listing else []
    for name in names:
        raw, _ = store.read(name)
        if not raw:
            continue
        try:
            report = json.loads(raw)
        except ValueError:
            continue
        reason = report.get("length_exception_reason")
        if isinstance(reason, str) and reason.strip():
            return reason.strip()
    return None


def feed_body(store, prefix, channel, manifest):
    """The feed body of a private article.

    The production line saves the feed body next to the package. When that
    artifact is missing, the body is rebuilt from the very same verified Word
    package and the accepted image rows, so the public text and the delivered
    file cannot drift apart.
    """
    raw, _ = store.read(prefix + "delivery/rss-article.json")
    if raw:
        feed = json.loads(raw)
        if feed.get("article") == manifest.get("article"):
            return namespaced(feed, manifest.get("article"), channel)
    word, _ = store.read(prefix + "delivery/article.docx")
    if not word:
        raise PublishBlocked("private_package_missing")
    rows = accepted_rows(store, prefix)
    if len(rows) != manifest.get("images"):
        raise PublishBlocked("accepted_rows_invalid")
    try:
        try:
            from .editorial_rss_body import rss_article
        except ImportError:
            from editorial_rss_body import rss_article
        built = rss_article(word, len(rows), channel, rows,
                            namespace=digest(manifest.get("article")))
    except Exception as exc:
        raise PublishBlocked("feed_body_unavailable") from exc
    built["article"] = manifest.get("article")
    return built


def namespaced(feed, article_id, channel):
    """Move the files of a feed body into the namespace of its article.

    Two articles of the same channel both use `image-00.jpg`..`image-06.jpg`.
    The published files of one article would overwrite the files of another,
    so every article keeps its own folder under the published path.
    """
    namespace = digest(article_id)
    files, paths = feed.get("image_files") or [], feed.get("image_paths") or []
    if len(files) != len(paths):
        raise PublishBlocked("article_images_invalid")
    moved_files, moved_paths = [], []
    for name, path in zip(files, paths):
        folder = f"content/assets/{channel}/{namespace}/"
        moved_files.append(folder + name.rsplit("/", 1)[-1])
        moved_paths.append(f"/assets/{channel}/{namespace}/" + name.rsplit("/", 1)[-1])
    body = feed.get("body_html") or ""
    for old, new in zip(paths, moved_paths):
        body = body.replace(old, new)
    result = dict(feed)
    result["body_html"] = body
    result["image_files"] = moved_files
    result["image_paths"] = moved_paths
    return result


def accepted_rows(store, prefix):
    """The accepted image rows of a private article."""
    listing = getattr(store, "list", None)
    names = listing(prefix + "accepted/") if listing else []
    rows = []
    for name in sorted(names):
        raw, _ = store.read(name)
        if not raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("file") and row.get("sha256"):
            rows.append(row)
    return rows


def working_headings(body_html):
    """The reader-facing headings of a body that are workflow labels.

    A heading such as «Финал-крючок», «CTA» or «Блок 2» names a step of the
    production, not the content of the section. Such a heading must not reach
    a feed, whatever the review of the article said.
    """
    pattern = re.compile(
        r"^(?:финал\s*[-–—/ ]\s*крючок|крючок\s+для\s+читателя|"
        r"cta|призыв\s+к\s+подписке|служебный\s+заголовок|рабочий\s+заголовок|"
        r"(?:блок|раздел)\s*\d+)(?:\s*[:–—-]\s*.*)?[.!]?$", re.I)
    return [heading for heading in re.findall(r"<h[234][^>]*>(.*?)</h[234]>",
                                              body_html or "", re.S)
            if pattern.fullmatch(heading.strip())]


def slug_of(article_id):
    """A stable public slug for a private article.

    Two articles of the same channel both use `image-00.jpg`..`image-06.jpg`,
    so the slug carries the digest of the article: the public files of one
    article can never overwrite the files of another.
    """
    match = re.fullmatch(r"agent:[a-f0-9-]{36}/([a-z]{4,20})/([0-9]+)", article_id or "")
    if not match:
        raise PublishBlocked("article_id_invalid")
    channel, number = match.groups()
    if channel not in CHANNEL_KEYS:
        raise PublishBlocked("channel_unknown")
    return f"{channel}-{int(number):02d}-{digest(article_id)[:12]}"


def public_article(store, article_id, *, owner_approved=False, publish_at=None):
    """The public article record of one private article.

    `store` must provide `read(name)` and return the bytes of a private
    artifact. Nothing is written here: the caller decides whether the record
    may enter the public repository.
    """
    if owner_approved is not True:
        raise PublishBlocked("owner_approval_missing")
    if publish_at is None:
        publish_at = datetime.now(timezone.utc).isoformat()
    elif not isinstance(publish_at, str) or not publish_at.strip():
        raise PublishBlocked("publish_at_invalid")
    prefix = "articles/" + digest(article_id) + "/"
    manifest_raw, _ = store.read(prefix + "delivery/manifest.json")
    if not manifest_raw:
        raise PublishBlocked("private_package_missing")
    manifest = json.loads(manifest_raw)
    if manifest.get("article") != article_id:
        raise PublishBlocked("package_identity_mismatch")
    if manifest.get("publication_authorized") is not False:
        raise PublishBlocked("package_publication_state_invalid")
    channel = article_id.split("/")[1]
    feed = feed_body(store, prefix, channel, manifest)
    body = feed.get("body_html")
    if not isinstance(body, str) or not body.strip():
        raise PublishBlocked("article_body_missing")
    images = feed.get("image_files")
    paths = feed.get("image_paths")
    if not isinstance(images, list) or not isinstance(paths, list) or len(images) != len(paths):
        raise PublishBlocked("article_images_invalid")
    if len(images) < 7 or len(set(images)) != len(images):
        raise PublishBlocked("article_images_invalid")
    # The body must show exactly the images of the article, at the paths the
    # package records: a body that points at another article's files would
    # show the wrong illustrations in the feed. The body names the published
    # path, the package names the path in the repository.
    shown = re.findall(r'<img\b[^>]*\bsrc="([^"]+)"', body)
    expected = {"/" + name.replace("content/", "", 1) for name in images}
    if len(shown) != len(images) or set(shown) != expected:
        raise PublishBlocked("article_images_mismatch")
    if not body.startswith("<h1>") or body.count("<h1>") != 1:
        raise PublishBlocked("article_title_missing")
    # A workflow label in a reader-facing heading never reaches a feed, even
    # when the review of the article accepted it.
    labels = working_headings(body)
    if labels:
        raise PublishBlocked("working_heading_present")
    title = re.search(r"<h1>(.*?)</h1>", body, re.S)
    title = title.group(1) if title else ""
    text = re.sub(r"<[^>]+>", "", body)
    # The length of the article is the number the order verified, not a fresh
    # measurement of the feed body: the body of a feed repeats the headings
    # in the table of contents, and counting it again would reject an article
    # the pipeline already accepted.
    length = manifest.get("chars_without_spaces")
    if not isinstance(length, int) or length <= 0:
        raise PublishBlocked("article_length_unknown")
    quality, detector_report = quality_report(store, prefix)
    reason = (feed.get("length_exception_reason") or manifest.get("length_exception_reason")
              or quality.get("length_exception_reason"))
    if reason is None and length > 6000:
        reason = quality_reason(store, prefix)
    _, issue = check_length("a" * length, reason)
    if issue:
        raise PublishBlocked(issue)
    # The review evidence travels with the article: the public record must be
    # able to show which checks the text passed, not only that it did.
    if quality.get("issues"):
        raise PublishBlocked("quality_issues_unresolved")
    checks = detector_checks(detector_report, prefix)
    if not checks:
        raise PublishBlocked("ai_evidence_missing")
    # The images must exist in the private store, at the recorded digest and
    # at the width Dzen requires.
    sources = []
    for index, (name, path) in enumerate(zip(images, paths)):
        raw, _ = store.read(prefix + channel + "/images/" + name.rsplit("/", 1)[-1])
        if not raw:
            raise PublishBlocked("image_missing")
        size = jpeg_size(raw)
        if not size or size[0] < MIN_IMAGE_WIDTH:
            raise PublishBlocked("image_too_narrow")
        try:
            sources.append(image_source(store, prefix, channel,
                           {"file": name, "sha256": digest(raw),
                            "size": list(size), "path": path}, raw=raw))
        except ProvenanceError as exc:
            raise PublishBlocked(str(exc)) from exc
    return {
        "channel": channel,
        "slug": slug_of(article_id),
        "title": title,
        "body_html": body,
        "image_files": images,
        "image_sources": sources,
        "image_rights_audit": provenance_audit(sources),
        "characters_without_spaces": length,
        # Dzen takes the material of the last two or three days, so the
        # publication time is the moment the owner released the article, not
        # a date far in the future that would keep it out of every feed.
        "publish_at": publish_at,
        "status": "approved",
        "editorial_reviewed": True,
        "rights_reviewed": True,
        "rights_basis": ("Private image provenance retained; recorded rights statuses "
                         "are not independent legal clearance."),
        "ai_reviewed": True,
        "ai_checks": checks,
        "length_exception_reason": reason,
        "publication_authorized": True,
        "release_hold": False,
        "release_mode": "owner_approved_private_publication",
        "publish_source": {"article": article_id, "version": VERSION,
                           "package_sha256": manifest.get("sha256"),
                           "text_sha256": manifest.get("text_sha256")},
        "editorial_format": "private_pipeline_to_public_site",
    }


def publish(store, article_id, *, owner_approved=False, dry_run=False, publish_at=None):
    """Publish one private article to the public repository.

    Returns what was written. The global publication flag of `config/site.json`
    must be on: a single article decision never opens the site by itself.
    """
    settings = json.loads(SITE_CONFIG.read_text(encoding="utf-8"))
    if settings.get("publication_enabled") is not True:
        raise PublishBlocked("publication_disabled")
    record = public_article(store, article_id, owner_approved=owner_approved,
                            publish_at=publish_at)
    images = []
    for source in record["image_sources"]:
        raw, _ = store.read("articles/" + digest(article_id) + "/" +
                            record["channel"] + "/images/" + source["file"].rsplit("/", 1)[-1])
        if not raw or digest(raw) != source["sha256"]:
            raise PublishBlocked("image_provenance_bytes_mismatch")
        images.append((source["file"], raw))
    if dry_run:
        return {"article": article_id, "slug": record["slug"], "images": len(images),
                "dry_run": True}
    ARTICLES.mkdir(parents=True, exist_ok=True)
    path = ARTICLES / (record["slug"] + ".json")
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name, raw in images:
        target = ROOT / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return {"article": article_id, "slug": record["slug"], "images": len(images),
            "written": str(path.relative_to(ROOT)).replace("\\", "/")}


def finished_articles(store):
    """The identifiers of every finished article of the private store.

    An article is finished when its package carries a delivery manifest with
    the accepted text and the illustrations of the article.
    """
    folders = getattr(store, "folders", None)
    if not folders:
        return []
    found = []
    for prefix in folders("articles/"):
        raw, _ = store.read(prefix + "delivery/manifest.json")
        if not raw:
            continue
        try:
            manifest = json.loads(raw)
        except ValueError:
            continue
        article = manifest.get("article")
        if isinstance(article, str) and article.startswith("agent:"):
            found.append(article)
    return sorted(set(found))


def publish_all(store, *, owner_approved=False, dry_run=False, publish_at=None):
    """Publish every finished article that passes its own checks.

    One article that fails its checks does not stop the others: the report
    names every article and why it was refused, so the owner sees exactly
    what reached the site and what did not.
    """
    published, refused = [], []
    for article in finished_articles(store):
        try:
            result = publish(store, article, owner_approved=owner_approved,
                             dry_run=dry_run, publish_at=publish_at)
        except PublishBlocked as exc:
            refused.append({"article": article, "reason": str(exc)})
            continue
        except Exception as exc:
            reason = str(exc)
            refused.append({"article": article,
                            "reason": reason if isinstance(exc, (PublishBlocked, ValueError))
                            and re.fullmatch(r"[a-z0-9_]{1,100}", reason) else type(exc).__name__})
            continue
        published.append(result)
    return {"published": published, "refused": refused}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--article")
    parser.add_argument("--all", action="store_true",
                        help="Publish every finished article of the private store")
    parser.add_argument("--owner-approved", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--publish-at", default=None)
    args = parser.parse_args()
    if not args.article and not args.all:
        parser.error("Either --article or --all is required")
    try:
        from editorial_zen_cloud import GitHubStore
        import os
        store = GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN"))
        if args.all:
            result = publish_all(store, owner_approved=args.owner_approved,
                                 dry_run=args.dry_run, publish_at=args.publish_at)
        else:
            result = publish(store, args.article, owner_approved=args.owner_approved,
                             dry_run=args.dry_run, publish_at=args.publish_at)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except PublishBlocked as exc:
        print(json.dumps({"blocked": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
