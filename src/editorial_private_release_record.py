"""Read-only final guard for records released by the private RSS bridge.

The digest detects accidental changes, not a signature. The trust boundary
remains protected main and the worker's fresh ledger/owner verification.
"""
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

if __package__:
    from . import editorial_release_preflight as gate
    from .editorial_channels import enabled_channels
    from .editorial_dzen_feed import MIN_IMAGE_WIDTH, jpeg_size
    from .editorial_image_provenance import with_attribution
else:
    import editorial_release_preflight as gate
    from editorial_channels import enabled_channels
    from editorial_dzen_feed import MIN_IMAGE_WIDTH, jpeg_size
    from editorial_image_provenance import with_attribution

MODE = "automatic_private_verified_v1"
HELD = "held_private_transfer"
PUBLIC_FIELDS = frozenset({
    "file", "path", "sha256", "size", "kind", "source", "rights_status", "ai_generated",
    "source_page", "license", "license_url", "attribution", "original_sha256", "film_id",
})


def record_digest(record):
    # Include dates, review pins and every proof field except the digest itself.
    payload = dict(record)
    payload["private_release_record"] = {
        k: v for k, v in record["private_release_record"].items() if k != "record_sha256"}
    return gate.sha(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                               separators=(",", ":"), allow_nan=False).encode())


def _plain(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _public_link(url):
    if not _plain(url) or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and bool(parts.hostname)
                and parts.username is None and parts.password is None
                and parts.port in (None, 443) and not parts.query and not parts.fragment)
    except ValueError:
        return False


def require_sources(record):
    """Check public, ordered evidence, not just a generic rights flag."""
    files, sources = record["image_files"], record["image_sources"]
    if (not isinstance(sources, list) or not isinstance(files, list)
            or len(files) not in (7, 8) or len(sources) != len(files)):
        raise gate.PreflightBlocked("article_images_invalid")
    if len({s["sha256"] for s in sources}) != len(files):
        raise gate.PreflightBlocked("duplicate_release_image")
    for path, row in zip(files, sources):
        if (set(row) - PUBLIC_FIELDS or row.get("file") != path
                or row.get("path") != path.removeprefix("content")
                or not _plain(row.get("source")) or row.get("ai_generated") is not False
                or row.get("kind") not in {"diagram", "illustration", "photo"}
                or not gate.HEX.fullmatch(row["sha256"])
                or not gate.HEX.fullmatch(row["original_sha256"])):
            raise gate.PreflightBlocked("image_provenance_incomplete")
        if record["channel"] == "cinema" and (
                row["kind"] != "photo" or not re.fullmatch(r"Q[1-9][0-9]*", row.get("film_id") or "")):
            raise gate.PreflightBlocked("film_still_identity_mismatch")
        status = row.get("rights_status")
        if status == "original_programmatic_graphic" and row["kind"] != "photo":
            if any(row.get(k) for k in ("source_page", "license", "license_url", "attribution")):
                raise gate.PreflightBlocked("image_provenance_mismatch")
            continue
        if status != "license_metadata_verified":
            raise gate.PreflightBlocked("image_rights_review_pending")
        name, terms = row.get("license"), row.get("license_url")
        if not _public_link(row.get("source_page")) or not _plain(name) or not _public_link(terms):
            raise gate.PreflightBlocked("image_license_evidence_missing")
        if name.upper().startswith("CC"):
            cc = re.fullmatch(r"CC-(BY(?:-SA)?)-(2\.0|2\.5|3\.0|4\.0)", name)
            expected = (f"https://creativecommons.org/licenses/{cc[1].lower()}/{cc[2]}/"
                        if cc else "https://creativecommons.org/publicdomain/zero/1.0/"
                        if name == "CC0-1.0" else None)
            if terms.rstrip("/") + "/" != expected:
                raise gate.PreflightBlocked("image_license_mismatch")
            if cc and not _plain(row.get("attribution")):
                raise gate.PreflightBlocked("attribution_author_missing")
    try:
        with_attribution(record["body_html"], sources)
    except ValueError as exc:
        raise gate.PreflightBlocked("image_attribution_invalid") from exc


def validate(record, root, site, policy, now):
    """False on missing, stale or malformed evidence. No storage writes."""
    try:
        channel = record["channel"]
        if (record.get("release_mode") != MODE or channel not in enabled_channels()
                or not gate.release_enabled(site, policy, channel)):
            return False
        proof = record["private_release_record"]
        boundary = gate.parse_timestamp(policy["future_rss_delivery"].get("owner_launch_at"))
        if gate.parse_timestamp(proof["owner_launch_at"]) != boundary:
            return False
        source = record["publish_source"]
        article = source["article"]
        match = gate.ARTICLE.fullmatch(article)
        if not match or match.group(1) != channel:
            return False
        namespace = gate.sha(article.encode())
        slug = f"{channel}-{int(article.rsplit('/', 1)[1]):02d}-{namespace[:12]}"
        completed = gate.completion_time(proof["package_completed_at_ms"])
        due = gate.parse_timestamp(proof["release_not_before"])
        published = gate.parse_timestamp(record["publish_at"])
        if (proof["schema"] != MODE or proof["record_sha256"] != record_digest(record)
                or proof["mode"] != "autonomous"
                or record["slug"] != slug or record["status"] != "approved"
                or record["release_hold"] is not False
                or any(record.get(k) is not True for k in
                       ("publication_authorized", "rights_reviewed", "editorial_reviewed", "ai_reviewed"))
                or not boundary <= completed <= published <= now or not boundary <= due <= published
                or (article.startswith("scheduled:") and due != gate.scheduled_time(article))
                or source["version"] != "publish-private-v2"
                or any(not isinstance(source.get(k), str) or not gate.HEX.fullmatch(source[k])
                       for k in ("package_sha256", "text_sha256", "source_markdown_sha256",
                                 "quality_sha256", "text_qa_sha256"))
                or source["text_sha256"] != source["canonical_sha256"]
                or source["body_sha256"] != gate.sha(record["body_html"].encode())
                or source["title_sha256"] != gate.sha(record["title"].encode())):
            return False
        checks = record["ai_checks"]
        quality = source["quality_sha256"]
        ref = f"private-store:articles/{namespace}/quality/{quality}.json"
        if (proof["quality_report_sha256"] != [quality]
                or proof["text_qa_sha256"] != source["text_qa_sha256"]
                or source["text_qa_sha256"] == quality
                or not isinstance(checks, list) or len(checks) != len(gate.REQUIRED_DETECTORS)
                or {x["provider"] for x in checks if x.get("status") == "completed"
                    and x.get("report_ref") == ref} != gate.REQUIRED_DETECTORS):
            return False
        require_sources(record)
        assets = record["image_files"]
        expected = [f"content/assets/{channel}/{namespace}/image-{i:02d}.jpg"
                    for i in range(len(assets))]
        shown = re.findall(r'<img\b[^>]*\bsrc="([^"]+)"', record["body_html"])
        if assets != expected or shown != [path.removeprefix("content") for path in expected]:
            return False
        root = Path(root).resolve()
        for path, sidecar in zip(expected, record["image_sources"]):
            target = root / path
            if target.resolve() != target or not target.is_file():
                return False
            raw = target.read_bytes()
            size = jpeg_size(raw)
            if (not size or size[0] < MIN_IMAGE_WIDTH or list(size) != sidecar["size"]
                    or gate.sha(raw) != sidecar["sha256"]):
                return False
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False
