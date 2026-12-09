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

def image_source(store, prefix, channel, source, *, raw=None):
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
    row = json.loads(metadata)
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
