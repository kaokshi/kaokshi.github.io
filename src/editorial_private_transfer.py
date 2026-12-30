"""Prepare an immutable, held transfer bundle in a scratch directory.

No publication permission, production dispatch, provider calls or private writes.
A bundle is a proposed Git change, not a released article. Only a separate
trusted release transaction may ever convert the held record to a release.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from html import unescape

from . import editorial_release_preflight as gate
from .editorial_channels import enabled_channels
from .editorial_length import check_article_length
from .editorial_dzen_feed import jpeg_size, MIN_IMAGE_WIDTH


class Snapshot:
    """Pin reads to exactly the bytes used by the audit for this invocation."""
    def __init__(self, store):
        self.store = store
        self.files = {}
        self.listings = {}

    def read(self, path):
        if path not in self.files:
            self.files[path] = self.store.read(path)
        return self.files[path]

    def list(self, path):
        if path not in self.listings:
            self.listings[path] = tuple(self.store.list(path))
        return self.listings[path]


def canonical_json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       allow_nan=False, indent=2) + "\n").encode("utf-8")


def prepare(store, article, stages, images, *, render=None, text_hash=None):
    """Reuse the read-only audit and construct a held, digest-bound change set."""
    store = Snapshot(store)
    verified = gate.audit(store, article, stages, images, render=render,
                          text_hash=text_hash)
    channel = article.split("/")[1]
    if channel not in enabled_channels():
        raise gate.PreflightBlocked("channel_not_enabled")
    namespace = gate.sha(article.encode())
    prefix = "articles/" + namespace + "/"
    feed = gate.read_object(store, prefix + "delivery/rss-article.json", "rss_body_missing")
    manifest = gate.read_object(store, prefix + "delivery/manifest.json", "manifest_missing")
    body = feed.get("body_html")
    title = re.match(r"<h1>([^<>]+)</h1>", body or "")
    if not title or body.count("<h1>") != 1:
        raise gate.PreflightBlocked("article_title_missing")
    # Keep the existing final publication gate's narrow workflow-label check.
    labels = re.compile(r"^(?:финал\s*[-–—/ ]\s*крючок|крючок\s+для\s+читателя|"
                        r"cta|призыв\s+к\s+подписке|служебный\s+заголовок|рабочий\s+заголовок|"
                        r"(?:блок|раздел)\s*\d+)(?:\s*[:–—-]\s*.*)?[.!]?$", re.I)
    if any(labels.fullmatch(unescape(re.sub(r"<[^>]+>", "", heading)).strip())
           for heading in re.findall(r"<h[234][^>]*>(.*?)</h[234]>", body, re.S)):
        raise gate.PreflightBlocked("working_heading_present")
    count = verified["images"]
    expected = [f"content/assets/{channel}/{namespace}/image-{n:02d}.jpg"
                for n in range(count)]
    actual = feed.get("image_files")
    shown = re.findall(r'<img\b[^>]*\bsrc="([^"]+)"', body)
    paths = ["/" + name.removeprefix("content/") for name in expected]
    if (actual != expected or shown != feed.get("image_paths")
            or len(shown) != count or set(shown) != set(paths)):
        raise gate.PreflightBlocked("article_images_mismatch")
    reports = [gate.read_object(store, prefix + "quality/" + digest + ".json",
                                "quality_evidence_missing")
               for digest in verified["quality_report_sha256"]]
    reasons = {row.get("length_exception_reason") for row in reports
               if isinstance(row.get("length_exception_reason"), str)
               and row["length_exception_reason"].strip()}
    if len(reasons) > 1:
        raise gate.PreflightBlocked("length_exception_conflict")
    reason = next(iter(reasons), None)
    length, issue = check_article_length(body, reason)
    if issue:
        raise gate.PreflightBlocked(issue)
    if length != manifest.get("chars_without_spaces"):
        raise gate.PreflightBlocked("article_length_mismatch")
    files = {}
    sources = []
    for slot, path in enumerate(expected):
        raw = gate.read_bytes(store, prefix + channel + "/images/" + path.rsplit("/", 1)[-1],
                              "image_missing")
        size = jpeg_size(raw)
        if gate.sha(raw) != images[slot]["sha256"] or not size or size[0] < MIN_IMAGE_WIDTH:
            raise gate.PreflightBlocked("image_integrity_mismatch")
        files[path] = raw
        sources.append({"file": path, "sha256": gate.sha(raw), "size": list(size)})
    slug = f"{channel}-{int(article.rsplit('/', 1)[1]):02d}-{namespace[:12]}"
    record = {
        "channel": channel, "slug": slug, "title": unescape(title.group(1)),
        "body_html": body, "image_files": expected, "image_sources": sources,
        "characters_without_spaces": length, "length_exception_reason": reason,
        "status": "review_pending", "publication_authorized": False,
        "release_hold": True, "editorial_reviewed": True, "rights_reviewed": True,
        "ai_reviewed": True, "ai_checks": [
            {"provider": name, "status": "completed",
             "report_ref": "private-store:" + prefix + "quality/" +
                           verified["quality_report_sha256"][0] + ".json"}
            for name in sorted(gate.REQUIRED_DETECTORS)],
        "release_mode": "held_private_transfer",
        "publish_source": {"article": article, "version": "private-transfer-v1",
                           "package_sha256": verified["package_sha256"],
                           "text_sha256": verified["text_sha256"]},
    }
    files["content/articles/" + slug + ".json"] = canonical_json(record)
    receipt = {"schema": "private-transfer-bundle-v1", "article": article,
               "package_sha256": verified["package_sha256"],
               "text_sha256": verified["text_sha256"],
               "files": {name: gate.sha(raw) for name, raw in sorted(files.items())},
               "publication_authorized": False}
    return receipt, files


def verify_bundle(receipt, files):
    if (receipt.get("schema") != "private-transfer-bundle-v1"
            or receipt.get("publication_authorized") is not False
            or receipt.get("files") != {name: gate.sha(raw) for name, raw in sorted(files.items())}):
        raise gate.PreflightBlocked("transfer_bundle_integrity_mismatch")
    article = receipt.get("article")
    match = gate.ARTICLE.fullmatch(article or "")
    if not match:
        raise gate.PreflightBlocked("article_id_invalid")
    namespace = gate.sha(article.encode())
    channel = match.group(1)
    slug = f"{channel}-{int(article.rsplit('/', 1)[1]):02d}-{namespace[:12]}"
    index = f"content/articles/{slug}.json"
    try:
        record = json.loads(files[index])
    except (ValueError, KeyError) as exc:
        raise gate.PreflightBlocked("transfer_record_invalid") from exc
    assets = record.get("image_files")
    if not isinstance(assets, list) or len(assets) not in (7, 8):
        raise gate.PreflightBlocked("transfer_record_invalid")
    allowed = [f"content/assets/{channel}/{namespace}/image-{i:02d}.jpg"
               for i in range(len(assets))]
    if (assets != allowed or set(files) != {index, *allowed}
            or record.get("channel") != channel or record.get("slug") != slug
            or record.get("publication_authorized") is not False
            or record.get("release_hold") is not True
            or record.get("status") != "review_pending"
            or record.get("publish_source", {}).get("article") != article
            or any(record.get("publish_source", {}).get(k) != receipt.get(k)
                   for k in ("package_sha256", "text_sha256"))):
        raise gate.PreflightBlocked("transfer_record_invalid")


def stage_bundle(scratch, receipt, files):
    """Stage atomically, with a deterministic id and no replacement of conflicts.

    A caller owns scratch (outside the repository). Each contender writes a
    private temporary directory and then renames it into place. A crash before
    rename exposes no ready bundle. A retry of the same bundle is a no-op.
    """
    verify_bundle(receipt, files)
    scratch = Path(scratch).resolve()
    root = gate.ROOT.resolve()
    if scratch == root or root in scratch.parents:
        raise gate.PreflightBlocked("scratch_inside_repository")
    scratch.mkdir(parents=True, exist_ok=True)
    name = gate.sha(receipt["article"].encode())
    target = scratch / name
    serialized = canonical_json(receipt)

    def verify_existing():
        if target.is_symlink() or not target.is_dir():
            raise gate.PreflightBlocked("transfer_target_conflict")
        expected = {"receipt.json": serialized, **files}
        found = set()
        for path in target.rglob("*"):
            if path.is_symlink():
                raise gate.PreflightBlocked("transfer_target_conflict")
            if path.is_file():
                relative = path.relative_to(target).as_posix()
                found.add(relative)
                if relative not in expected or path.read_bytes() != expected[relative]:
                    raise gate.PreflightBlocked("transfer_target_conflict")
        if found != set(expected):
            raise gate.PreflightBlocked("transfer_target_conflict")
        return {"status": "already_staged", "bundle_id": name, "publication_authorized": False}

    if target.exists() or target.is_symlink():
        return verify_existing()
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=scratch) as directory:
        work = Path(directory) / "bundle"
        work.mkdir()
        for path, raw in sorted(files.items()):
            destination = work / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(raw)
        (work / "receipt.json").write_bytes(serialized)
        try:
            os.rename(work, target)
        except OSError:
            if target.exists() or target.is_symlink():
                return verify_existing()
            raise
    return {"status": "staged", "bundle_id": name, "publication_authorized": False}
