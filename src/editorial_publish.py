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
from datetime import datetime, timezone
from html import unescape
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

if not __package__:  # Also support python src/editorial_publish.py
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.editorial_ai_check import ROOT
from src.editorial_channels import CHANNEL_KEYS
from src.editorial_dzen_feed import MIN_IMAGE_WIDTH, jpeg_size, publication_time, FeedContractError
from src.editorial_length import check_length
from src.editorial_image_provenance import (image_source, image_record, audit as provenance_audit,
                                            require_release_rights, ProvenanceError)
from src.editorial_memory import digest, install_new_file
from src.editorial_manifest import delivery_hashes
from src.editorial_plan_contract import checkpoint_record
from src.editorial_review import canonical, is_working_heading, is_working_paragraph
from src.editorial_rss_preflight import preflight, PreflightBlocked


ARTICLES = ROOT / "content" / "articles"
SITE_CONFIG = ROOT / "config" / "site.json"
VERSION = "publish-private-v2"


class PublishBlocked(ValueError):
    """The article may not be published, and the reason is a fixed code."""


def object_from(raw, error):
    try:
        return checkpoint_record(raw, error)
    except ValueError as exc:
        raise PublishBlocked(error) from exc


def reports(store, prefix, channel, manifest, kind):
    """Use only the sealed reports. Legacy immutable packages have no pins;
    enumerate their content-addressed paths, not the first report of any text."""
    is_text = kind == "text_qa"
    folder = prefix + ("reports/" if is_text else "quality/")
    key = kind + "_sha256"
    if key in manifest:
        pin = manifest[key]
        if not isinstance(pin, str) or not re.fullmatch(r"[a-f0-9]{64}", pin):
            raise PublishBlocked("review_pin_invalid")
        pins = [pin]
    else:
        entries = store.folders(folder) if is_text else store.list(folder)
        pattern = re.compile(re.escape(folder) + r"([a-f0-9]{64})" + ("/" if is_text else r"\.json"))
        pins = [m[1] for entry in sorted(entries) if (m := pattern.fullmatch(entry))]
    for pin in pins:
        path = folder + pin + (f"/{channel}/text-qa.json" if is_text else ".json")
        raw, _ = store.read(path)
        if raw is None and key not in manifest:
            continue  # a sibling image-qa folder, not a text review
        if not isinstance(raw, bytes) or digest(raw) != pin:
            raise PublishBlocked("review_digest_mismatch")
        yield pin, raw, object_from(raw, "review_invalid")


def verified_package(store, prefix, channel, manifest):
    """Bind the raw source, canonical QA, DOCX and cached feed to one delivery."""
    word, _ = store.read(prefix + "delivery/article.docx")
    if not isinstance(word, bytes) or digest(word) != manifest.get("sha256"):
        raise PublishBlocked("private_package_mismatch")
    count = manifest.get("images")
    if type(count) is not int or count not in (7, 8):
        raise PublishBlocked("article_images_invalid")
    try:
        source_hash, visible_hash = delivery_hashes(manifest)
    except ValueError as exc:
        raise PublishBlocked(str(exc)) from exc
    rows, images = [], []
    for i in range(count):
        raw, _ = store.read(prefix + f"accepted/{i}.json")
        try:
            row = image_record(raw)
        except ProvenanceError as exc:
            raise PublishBlocked("accepted_rows_invalid") from exc
        name = row.get("file")
        if name != f"image-{i:02d}.jpg":
            raise PublishBlocked("accepted_rows_invalid")
        image, _ = store.read(prefix + channel + "/images/" + name)
        if not image:
            raise PublishBlocked("image_missing")
        size = jpeg_size(image)
        if not size or size[0] < MIN_IMAGE_WIDTH:
            raise PublishBlocked("image_too_narrow")
        rows.append(row)
        images.append(image)
    cached, _ = store.read(prefix + "delivery/rss-article.json")
    if cached is not None:
        feed = object_from(cached, "feed_body_mismatch")
        if (feed.get("article") != manifest["article"]
                or feed.get("source_docx_sha256") != manifest["sha256"]
                or not isinstance(feed.get("body_html"), str)):
            raise PublishBlocked("feed_body_mismatch")
        ensure_reader_text(feed["body_html"])
        feed = namespaced(feed, manifest["article"], channel)
    for text_pin, _, text in reports(store, prefix, channel, manifest, "text_qa"):
        if (text.get("text_sha256") == source_hash
                and text.get("chars_without_spaces") == manifest.get("chars_without_spaces")
                and text.get("issues") == [] and not text.get("fact_issues")
                and not text.get("editorial_issues")):
            break
    else:
        raise PublishBlocked("text_review_missing_or_unresolved")
    failure = "ai_evidence_missing"
    for qa_pin, raw, qa in reports(store, prefix, channel, manifest, "quality"):
        if ("quality_sha256" in manifest or "source_markdown_sha256" in qa) and (
                qa.get("source_markdown_sha256") != source_hash
                or qa.get("image_sha256") != [r.get("sha256") for r in rows]):
            failure = "quality_version_mismatch"
            continue
        try:
            verified = preflight(manifest["article"], word, raw, rows, images, release=True)
        except PreflightBlocked as exc:
            failure = str(exc)
            continue
        break
    else:
        raise PublishBlocked(failure)
    if visible_hash is not None and visible_hash != verified["text_sha256"]:
        raise PublishBlocked("article_text_hash_mismatch")
    rebuilt = verified["rss"]
    if cached is not None and any(feed.get(k) != v for k, v in rebuilt.items()):
        raise PublishBlocked("feed_body_mismatch")
    reason = qa["article"].get("length_exception_reason")
    length, issue = check_length(canonical(qa["article"]), reason)
    if issue:
        raise PublishBlocked(issue)
    if length != manifest.get("chars_without_spaces"):
        raise PublishBlocked("article_length_mismatch")
    # Store only hashes/references and the four checked names, never private findings.
    checks = [{"provider": provider, "status": "completed",
               "report_ref": "private-store:" + prefix + "quality/" + qa_pin + ".json"}
              for provider in ("modernbert", "lightgbm", "transformer", "ai_accent_detector")]
    evidence = {"quality_sha256": qa_pin, "text_qa_sha256": text_pin,
                "canonical_sha256": verified["text_sha256"]}
    if "image_metadata_sha256" in qa:
        evidence["image_metadata_sha256"] = qa["image_metadata_sha256"]
    return rebuilt, images, rows, reason, checks, evidence


def namespaced(feed, article_id, channel):
    """Move the files of a feed body into the namespace of its article.

    Two articles of the same channel both use `image-00.jpg`..`image-06.jpg`.
    The published files of one article would overwrite the files of another,
    so every article keeps its own folder under the published path.
    """
    namespace = digest(article_id)
    files, paths = feed.get("image_files") or [], feed.get("image_paths") or []
    if (not isinstance(files, list) or not isinstance(paths, list) or len(files) != len(paths)
            or not all(isinstance(s, str) and s for s in files + paths)
            or any(name != "content" + path for name, path in zip(files, paths))):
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


def working_headings(body_html):
    """Use the drafting rule even with inline markup or encoded punctuation."""
    headings = re.findall(r"<h[1-4]\b[^>]*>(.*?)</h[1-4]>", body_html or "", re.S | re.I)
    return [heading for heading in headings
            if is_working_heading(unescape(re.sub(r"<[^>]*>", "", heading)).strip())]


def ensure_reader_text(body_html):
    if working_headings(body_html):
        raise PublishBlocked("working_heading_present")
    for paragraph in re.findall(r"<p\b[^>]*>(.*?)</p>", body_html or "", re.S | re.I):
        if is_working_paragraph(unescape(re.sub(r"<[^>]*>", "", paragraph))):
            raise PublishBlocked("working_paragraph_present")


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


def checked_time(value, reason="publish_at_invalid"):
    try:
        return publication_time(value)
    except FeedContractError:
        raise PublishBlocked(reason) from None


def inspect_candidate(store, article_id, *, publish_at=None):
    """Verify the exact candidate without supplying or simulating an owner decision.

    The resulting draft must stay private. A caller may inspect pending rights
    and test rendering, but cannot pass it to build.read_posts for publication.
    """
    slug = slug_of(article_id)
    if publish_at is None:
        publish_at = datetime.now(timezone.utc).isoformat()
    release_time = checked_time(publish_at)
    prefix = "articles/" + digest(article_id) + "/"
    manifest_raw, _ = store.read(prefix + "delivery/manifest.json")
    if not manifest_raw:
        raise PublishBlocked("private_package_missing")
    manifest = object_from(manifest_raw, "private_manifest_invalid")
    if manifest.get("article") != article_id:
        raise PublishBlocked("package_identity_mismatch")
    if manifest.get("publication_authorized") is not False:
        raise PublishBlocked("package_publication_state_invalid")
    channel = article_id.split("/")[1]
    feed, verified_images, rows, reason, checks, evidence = verified_package(store, prefix, channel, manifest)
    body, images, paths = feed["body_html"], feed["image_files"], feed["image_paths"]
    ensure_reader_text(body)
    title = unescape(re.match(r"<h1>(.*?)</h1>", body, re.S)[1])
    if not title.strip() or manifest.get("title_sha256", digest(title)) != digest(title):
        raise PublishBlocked("article_title_mismatch")
    length = manifest["chars_without_spaces"]
    # The private metadata digest has already been checked against all accepted
    # rows. Compare each sidecar as it is read, without exporting the private pin.
    sealed_metadata = evidence.pop("image_metadata_sha256", None) is not None
    sources = []
    for name, path, raw, row in zip(images, paths, verified_images, rows):
        size = jpeg_size(raw)
        try:
            sources.append(image_source(store, prefix, channel,
                           {"file": name, "sha256": digest(raw),
                            "size": list(size), "path": path}, raw=raw, expected=row if sealed_metadata else None))
        except ProvenanceError as exc:
            raise PublishBlocked(str(exc)) from exc
        source = sources[-1]
        if any(source.get(k) != row.get(k) for k in ("kind", "source", "film_id", "rights_status",
                                                      "source_page", "asset_url", "license", "license_url",
                                                      "attribution", "original_sha256", "ai_generated")):
            raise PublishBlocked("image_provenance_mismatch")
        if source["source"] == "licensed_still":
            try:
                from datetime import date
                expires = date.fromisoformat(row["valid_through"])
                if (row.get("permitted_use") != "dzen_editorial"
                        or expires < max(date.today(), release_time.date())):
                    raise ValueError
            except (TypeError, KeyError, ValueError) as exc:
                raise PublishBlocked("film_still_grant_invalid") from exc
    if channel == "cinema":
        raw, _ = store.read(prefix + "inputs/cinema-evidence.json")
        identity = object_from(raw, "film_evidence_missing").get("film")
        qid = identity.get("qid") if isinstance(identity, dict) else None
        if (not isinstance(qid, str) or not re.fullmatch(r"Q[1-9][0-9]*", qid)
                or any(r["film_id"] != qid or r["kind"] != "photo" or r["ai_generated"] is not False
                       for r in sources)):
            raise PublishBlocked("film_still_identity_mismatch")
    return {
        "channel": channel,
        "slug": slug,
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
        "status": "draft",
        "editorial_reviewed": False,
        "rights_reviewed": False,
        "ai_reviewed": False,
        "ai_checks": checks,
        "length_exception_reason": reason,
        "publication_authorized": False,
        "release_hold": True,
        "publish_source": {"article": article_id, "version": VERSION,
                           "package_sha256": manifest.get("sha256"),
                           "text_sha256": manifest["text_sha256"],
                           "body_sha256": digest(body), **evidence},
        "editorial_format": "private_pipeline_to_public_site",
    }


def public_article(store, article_id, *, owner_approved=False, publish_at=None):
    """Require a separate owner decision AND image rights before creating a public record."""
    if owner_approved is not True:
        raise PublishBlocked("owner_approval_missing")
    candidate = inspect_candidate(store, article_id, publish_at=publish_at)
    try:
        require_release_rights(candidate["image_sources"])
    except ProvenanceError as exc:
        raise PublishBlocked(str(exc)) from exc
    return {
        **candidate,
        "status": "approved",
        "editorial_reviewed": True,
        "rights_reviewed": True,
        "rights_basis": ("Private image provenance retained; recorded rights statuses "
                         "are not independent legal clearance."),
        "ai_reviewed": True,
        "publication_authorized": True,
        "release_hold": False,
        "release_mode": "owner_approved_private_publication",
    }


def write_once(path, raw):
    """Expose complete bytes only; another writer never loses its file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = NamedTemporaryFile(dir=path.parent, prefix=".tmp-", delete=False)
    temp = Path(handle.name)
    try:
        with handle:
            handle.write(raw)
        try:
            install_new_file(temp, path)
        except FileExistsError:
            if path.read_bytes() != raw:
                raise PublishBlocked("existing_release_conflict") from None
    finally:
        temp.unlink(missing_ok=True)


def require_release_permission(owner_approved):
    if owner_approved is not True:
        raise PublishBlocked("owner_approval_missing")
    try:
        settings = object_from(SITE_CONFIG.read_bytes(), "publication_disabled")
    except OSError as exc:
        raise PublishBlocked("publication_disabled") from exc
    if settings.get("publication_enabled") is not True:
        raise PublishBlocked("publication_disabled")


def existing_release(path):
    """A replay keeps the original time; a broken clock cannot authorize repair."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise PublishBlocked("existing_release_conflict") from None
    current = object_from(raw, "existing_release_conflict")
    checked_time(current.get("publish_at"), "existing_release_conflict")
    return current


def publish(store, article_id, *, owner_approved=False, dry_run=False, publish_at=None):
    """Publish one private article to the public repository.

    Returns what was written. The global publication flag of `config/site.json`
    must be on: a single article decision never opens the site by itself.
    """
    require_release_permission(owner_approved)
    path = ARTICLES / (slug_of(article_id) + ".json")
    current = existing_release(path)
    record = public_article(store, article_id, owner_approved=owner_approved,
                            publish_at=publish_at)
    if current is not None and current != {**record, "publish_at": current["publish_at"]}:
        raise PublishBlocked("existing_release_conflict")
    images = []
    for source in record["image_sources"]:
        raw, _ = store.read("articles/" + digest(article_id) + "/" +
                            record["channel"] + "/images/" + source["file"].rsplit("/", 1)[-1])
        if not raw or digest(raw) != source["sha256"]:
            raise PublishBlocked("image_provenance_bytes_mismatch")
        images.append((source["file"], raw))
    result = {"article": article_id, "slug": record["slug"], "images": len(images)}
    # Recheck the local snapshot after slow private reads, before restoring files.
    if existing_release(path) != current:
        raise PublishBlocked("existing_release_conflict")
    for name, raw in images:
        target = ROOT / name
        if target.exists() and target.read_bytes() != raw:
            raise PublishBlocked("existing_release_conflict")
    if dry_run:
        return {**result, "dry_run": True}
    for name, raw in images:
        if not (ROOT / name).is_file():
            write_once(ROOT / name, raw)
    if current is not None:
        return {**result, "unchanged": True}
    # Writing the article LAST makes interrupted uploads safely resumable.
    write_once(path, (json.dumps(record, ensure_ascii=False, indent=1) + "\n").encode())
    return {**result, "written": path.relative_to(ROOT).as_posix()}


def finished_articles(store, *, owner_approved=False, refused=None):
    """Collect only identities bound to their own directories, before any body read."""
    require_release_permission(owner_approved)
    folders = getattr(store, "folders", None)
    if not callable(folders):
        raise PublishBlocked("private_inventory_unavailable")

    def reject(reason):
        # A malformed record cannot safely identify an article. Never include
        # unverified IDs, directory names, or the contents in the run summary.
        if refused is not None:
            refused.append({"article": None, "reason": reason})

    # If access itself fails, an empty or partial list is not evidence that
    # the other packages are ready. Finish the inventory before opening bodies.
    try:
        prefixes = folders("articles/")
    except (OSError, ValueError, RuntimeError):
        raise PublishBlocked("private_inventory_unavailable") from None
    if not isinstance(prefixes, (list, tuple)):
        raise PublishBlocked("private_inventory_unavailable")
    found, seen = set(), set()
    for prefix in prefixes:
        if not isinstance(prefix, str) or not re.fullmatch(r"articles/[a-f0-9]{64}/", prefix):
            reject("private_package_folder_invalid")
            continue
        if prefix in seen:
            continue
        seen.add(prefix)
        try:
            raw, _ = store.read(prefix + "delivery/manifest.json")
        except (OSError, ValueError, RuntimeError, TypeError):
            raise PublishBlocked("private_inventory_unavailable") from None
        if raw is None:
            continue  # An in-progress article does not have a seal yet.
        try:
            manifest = object_from(raw, "private_manifest_invalid")
            article = manifest.get("article")
            if not isinstance(article, str):
                raise PublishBlocked("article_id_invalid")
            slug_of(article)
        except ValueError:
            reject("private_manifest_invalid")
            continue
        if prefix != "articles/" + digest(article) + "/":
            reject("package_identity_mismatch")
            continue
        found.add(article)
    return sorted(found)


def publish_all(store, *, owner_approved=False, dry_run=False, publish_at=None):
    """Publish every finished article that passes its own checks.

    A malformed package does not stop unrelated articles. Only verified
    identities are included in the report, never untrusted names or paths.
    """
    if publish_at is not None:
        # The requested time applies to every article, even with an empty inventory.
        require_release_permission(owner_approved)
        checked_time(publish_at)
    published, refused = [], []
    for article in finished_articles(store, owner_approved=owner_approved, refused=refused):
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
        from src.editorial_zen_cloud import GitHubStore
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
