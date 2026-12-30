"""Preserve private image provenance without inventing rights."""
import json
import re
import hashlib
from pathlib import PurePosixPath

FIELDS = ("kind", "source", "source_page", "asset_url", "license", "license_url",
          "attribution", "rights_status", "ai_generated", "model", "film_id",
          "original_sha256")

class ProvenanceError(ValueError):
    pass

def sha256(raw):
    return hashlib.sha256(raw).hexdigest()

def image_record(raw):
    """Reject ambiguous JSON even if its last value matches a stored digest."""
    def unique_fields(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate_field")
        return obj

    try:
        row = json.loads(raw, object_pairs_hook=unique_fields)
    except (TypeError, ValueError, RecursionError):
        raise ProvenanceError("image_provenance_invalid") from None
    if not isinstance(row, dict):
        raise ProvenanceError("image_provenance_invalid")
    return row


def metadata_sha256(value):
    """One canonical representation for a registered row or an ordered QA set."""
    try:
        manifest = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"), ensure_ascii=False)
        return sha256(manifest.encode())
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise ProvenanceError("image_provenance_invalid") from None


def metadata_matches(report, rows):
    # Reports sealed before the metadata pin still use the original image checks.
    return "image_metadata_sha256" not in report or report["image_metadata_sha256"] == metadata_sha256(rows)


def image_source(store, prefix, channel, source, *, raw=None, expected=None):
    """Match the exact source image by basename and SHA-256, never by slot alone."""
    name = PurePosixPath(source["file"]).name
    if not re.fullmatch(r"image-[0-9]{2}\.jpg", name):
        raise ProvenanceError("image_provenance_name_invalid")
    fingerprint = source.get("sha256")
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ProvenanceError("image_provenance_digest_invalid")
    if raw is not None and sha256(raw) != fingerprint:
        raise ProvenanceError("image_provenance_bytes_mismatch")
    metadata, _ = store.read(prefix + channel + "/images/" + name[:-4] + ".json")
    if not metadata:
        raise ProvenanceError("image_provenance_missing")
    row = image_record(metadata)
    if expected is not None and metadata_sha256(row) != metadata_sha256(expected):
        raise ProvenanceError("image_provenance_mismatch")
    if (row.get("file") != name or row.get("sha256") != fingerprint
            or row.get("size") != source.get("size")):
        raise ProvenanceError("image_provenance_mismatch")
    enriched = {key: source[key] for key in ("file", "sha256", "size", "path")}
    for key in FIELDS:
        value = row.get(key)
        if key == "ai_generated":
            if value is not None and type(value) is not bool:
                raise ProvenanceError("image_provenance_type_invalid")
        elif value is not None and not isinstance(value, str):
            raise ProvenanceError("image_provenance_type_invalid")
        enriched[key] = value
    # A release candidate must already carry a renderable credit before any writes.
    _credit(enriched)
    return enriched

def audit(sources):
    """Report source metadata completeness separately from legal clearance."""
    statuses = {}
    for source in sources:
        status = source.get("rights_status") or "unknown"
        statuses[status] = statuses.get(status, 0) + 1
    return {"schema": "image-provenance-v1", "images": len(sources),
            "rights_status_counts": statuses,
            "missing_source": sum(not x.get("source") for x in sources),
            "missing_license": sum(not x.get("license") for x in sources),
            "legal_clearance": "not_established_by_metadata"}

def _credit(row):
    """Validate the same recorded credit at candidate creation and site build."""
    from html import escape
    from urllib.parse import urlsplit

    def link(url, label):
        if not isinstance(url, str):
            raise ProvenanceError("attribution_url_missing")
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError:
            raise ProvenanceError("attribution_url_invalid") from None
        if (parsed.scheme not in ("https", "http") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None or port == 0
                or parsed.netloc.endswith(":") or re.search(r"[\s\x00-\x1f\x7f\\]", url)):
            raise ProvenanceError("attribution_url_invalid")
        return '<a href="' + escape(url, quote=True) + '">' + escape(label) + '</a>'

    if not isinstance(row, dict):
        raise ProvenanceError("image_provenance_invalid")
    license_name = row.get("license")
    if license_name is None:
        return None
    if not isinstance(license_name, str):
        raise ProvenanceError("image_provenance_type_invalid")
    if not re.match(r"^CC[- ]BY(?:[- ]|$)", license_name.strip(), re.I):
        return None
    author = row.get("attribution")
    if not isinstance(author, str) or not author.strip():
        raise ProvenanceError("attribution_author_missing")
    source = row.get("source")
    if source is not None and not isinstance(source, str):
        raise ProvenanceError("image_provenance_type_invalid")
    if not isinstance(row.get("path"), str) or not row["path"]:
        raise ProvenanceError("attribution_figure_mismatch")
    credit = ("Источник изображения: " + link(row.get("source_page"), source or "оригинал")
              + "; автор: " + escape(author) + "; лицензия: "
              + link(row.get("license_url"), license_name))
    if row.get("original_sha256") and row["original_sha256"] != row.get("sha256"):
        credit += "; файл отличается от оригинала"
    return credit

def with_attribution(body, sources):
    """Render factual license credits from recorded metadata, not article prose."""
    from html import unescape

    result = body
    for row in sources or []:
        credit = _credit(row)
        if credit is None:
            continue
        matches = 0

        def attach(match):
            nonlocal matches
            figure = match.group(0)
            images = re.findall(r'<img\b[^>]*\bsrc="([^"]+)"', figure)
            if row["path"] not in map(unescape, images):
                return figure
            matches += 1
            if "</figcaption>" in figure:
                return figure.replace("</figcaption>", "; " + credit + "</figcaption>", 1)
            return figure[:-len("</figure>")] + "<figcaption>" + credit + "</figcaption></figure>"

        result = re.sub(r"<figure\b[^>]*>.*?</figure>", attach, result, flags=re.S)
        if matches != 1:
            raise ProvenanceError("attribution_figure_mismatch")
    return result


def require_release_rights(sources):
    """Require affirmative evidence at the new-release boundary, never at discovery.

    A verified origin, a private visual QA and a general release decision are
    separate facts. This function neither interprets an unreviewed licence
    nor promotes a private status. Historical site records are not rewritten.
    """
    from urllib.parse import urlsplit
    from .editorial_images import LICENSES

    def has_url(value):
        if not isinstance(value, str) or re.search(r"[\s\x00-\x1f\x7f\\]", value):
            return False
        try:
            url = urlsplit(value)
            return (url.scheme == "https" and bool(url.hostname) and url.username is None
                    and url.password is None and url.port in (None, 443) and not url.netloc.endswith(":"))
        except ValueError:
            return False

    if not isinstance(sources, list) or not sources:
        raise ProvenanceError("image_rights_unconfirmed")
    for row in sources:
        if (not isinstance(row, dict) or not isinstance(row.get("source"), str)
                or not row["source"].strip() or row.get("ai_generated") is not False):
            raise ProvenanceError("image_rights_unconfirmed")
        status = row.get("rights_status")
        if status == "original_programmatic_graphic" and row.get("kind") == "diagram":
            continue
        if (status != "license_metadata_verified" or row.get("kind") not in ("photo", "diagram")
                or not isinstance(row.get("license"), str) or not row["license"].strip()
                or not has_url(row.get("source_page")) or not has_url(row.get("license_url"))):
            raise ProvenanceError("image_rights_unconfirmed")
        _credit(row)
        # Match the production licence registry, including alternate CC labels
        # in the reviewed science catalogue. Reject unrecognised CC grants.
        name = row["license"].strip().upper().replace(" ", "-")
        if name.startswith("CC"):
            if LICENSES.get(name) != row["license_url"].rstrip("/") + "/":
                raise ProvenanceError("image_license_mismatch")
        elif not _catalogued_grant(row):
            raise ProvenanceError("image_rights_unconfirmed")


def _catalogued_grant(row):
    """For non-CC assets require the original bytes and the pinned source terms."""
    from pathlib import Path

    fingerprint = row.get("original_sha256") or row.get("sha256")
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        return False
    if (row.get("source") == "National Park Service" and row["license"] == "Public domain (NPS)"
            and row["license_url"] == "https://www.nps.gov/aboutus/disclaimer.htm"):
        from .editorial_routerai_two_articles import (CAVE_SOURCE, NPS_ARCHIVED_PHOTOS,
                                                     NPS_DETAIL_PAGE, NPS_DETAIL_PHOTOS)
        catalogues = {CAVE_SOURCE: NPS_ARCHIVED_PHOTOS, NPS_DETAIL_PAGE: NPS_DETAIL_PHOTOS}
        if any(item[2] == fingerprint for item in catalogues.get(row.get("source_page"), {}).values()):
            return True
    path = Path(__file__).resolve().parents[1] / "config" / "editorial_science_recovery_assets.json"
    try:
        entries = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False
    return isinstance(entries, list) and any(
        isinstance(item, dict) and item.get("sha256") == fingerprint
        and all(item.get(key) == row.get(key) for key in ("source", "source_page", "license", "license_url", "kind"))
        for item in entries)
