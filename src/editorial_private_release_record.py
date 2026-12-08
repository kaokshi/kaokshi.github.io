"""Read-only final guard for records released by the private RSS bridge.

A digest detects accidental changes, not a signature. The trust boundary is
the protected main branch and the worker's fresh ledger/owner verification.
"""
import hashlib
import json
import re
from pathlib import Path
from datetime import datetime, timezone

try:
    from . import editorial_release_preflight as gate
except ImportError:
    import editorial_release_preflight as gate

MODE = "automatic_private_verified_v1"
HELD = "held_private_transfer"


def record_digest(record):
    payload = {k: v for k, v in record.items() if k != "private_release_record"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate(record, root, site, policy, now):
    """False on missing, stale or malformed evidence. No storage writes."""
    try:
        if record.get("release_mode") != MODE:
            return False
        if not gate.release_enabled(site, policy, record.get("channel")):
            return False
        proof = record["private_release_record"]
        boundary = gate.parse_timestamp(policy["future_rss_delivery"].get("owner_launch_at"))
        if gate.parse_timestamp(proof["owner_launch_at"]) != boundary:
            return False
        source = record["publish_source"]
        article = source["article"]
        match = gate.ARTICLE.fullmatch(article)
        if not match or match.group(1) != record["channel"]:
            return False
        namespace = gate.sha(article.encode())
        slug = f"{record['channel']}-{int(article.rsplit('/', 1)[1]):02d}-{namespace[:12]}"
        completed = proof["package_completed_at_ms"]
        due = gate.parse_timestamp(proof["release_not_before"])
        published = gate.parse_timestamp(record["publish_at"])
        if (proof["schema"] != MODE or proof["record_sha256"] != record_digest(record)
                or record["slug"] != slug or record["status"] != "approved"
                or record["release_hold"] is not False
                or record["publication_authorized"] is not True
                or type(completed) is not int
                or not int(boundary.timestamp() * 1000) <= completed <= int(published.timestamp() * 1000)
                or not boundary <= published <= now or due > published
                or any(not isinstance(source.get(k), str) or not gate.HEX.fullmatch(source[k])
                       for k in ("package_sha256", "text_sha256"))):
            return False
        checks = record["ai_checks"]
        reports = proof["quality_report_sha256"]
        if (not isinstance(reports, list) or not reports or
                any(not isinstance(x, str) or not gate.HEX.fullmatch(x) for x in reports)
                or {x.get("provider") for x in checks if x.get("status") == "completed"}
                != gate.REQUIRED_DETECTORS):
            return False
        assets = record["image_files"]
        sources = record["image_sources"]
        if not isinstance(assets, list) or len(assets) not in (7, 8) or len(sources) != len(assets):
            return False
        root = Path(root).resolve()
        expected = [f"content/assets/{record['channel']}/{namespace}/image-{i:02d}.jpg"
                    for i in range(len(assets))]
        # Asset list follows presentation order (cover first), not ledger slots.
        if len(set(assets)) != len(assets) or set(assets) != set(expected):
            return False
        image_sources = {x["file"]: x for x in sources}
        if set(image_sources) != set(expected):
            return False
        for path in expected:
            target = root / path
            if target.resolve() != target or not target.is_file():
                return False
            if gate.sha(target.read_bytes()) != image_sources[path]["sha256"]:
                return False
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False
