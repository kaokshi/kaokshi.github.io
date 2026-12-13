"""Read-only preflight for the future autonomous private-to-RSS route.

Never calls a model, writes to the private store or publishes a file.
A successful audit is necessary, not sufficient, for a release.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

REQUIRED_DETECTORS = frozenset({"modernbert", "lightgbm", "transformer", "ai_accent_detector"})
REQUIRED_QA = frozenset({"model_a", "language_tool", "editorial", "facts", "image_review", "rights"})

STAGES = ("plan", "draft", "edit", "visual_plan", "images", "qa", "package")
ROOT = Path(__file__).resolve().parents[1]
HEX = re.compile(r"[0-9a-f]{64}")
ARTICLE = re.compile(r"(?:agent|scheduled):[A-Za-z0-9:_-]+/([a-z]{4,20})/[1-9][0-9]*")


class PreflightBlocked(ValueError):
    pass


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def release_enabled(site, policy, channel):
    """No implicit launch from a single flag or a default configuration."""
    delivery = policy.get("future_rss_delivery", {})
    active = site.get("auto_release_active_channels")
    return (site.get("publication_enabled") is True
            and site.get("auto_release_enabled") is True
            and isinstance(active, list) and channel in active
            and delivery.get("project_launched") is True
            and delivery.get("currently_active") is True
            and delivery.get("automatic_rss_delivery_after_launch") is True)


def read_bytes(store, path, reason):
    raw, _ = store.read(path)
    if not isinstance(raw, bytes) or not raw:
        raise PreflightBlocked(reason)
    return raw


def read_object(store, path, reason):
    try:
        row = json.loads(read_bytes(store, path, reason))
    except (ValueError, UnicodeError) as exc:
        raise PreflightBlocked(reason) from exc
    if not isinstance(row, dict):
        raise PreflightBlocked(reason)
    return row


def ledger_evidence(core, article):
    """Read the real ledger without changing stage, approval or spend state."""
    _, pending = core.article_work(article)
    rows = dict(core.db.execute(
        "SELECT stage,result FROM stages WHERE article=?", (article,)))
    stages = {name: json.loads(value) for name, value in rows.items()}
    images = {slot: json.loads(value) for slot, value in core.db.execute(
        "SELECT slot,evidence FROM images WHERE article=?", (article,))}
    if pending is not None:
        raise PreflightBlocked("production_stage_incomplete")
    return stages, images


def document_text_hash(word):
    # Same visible-text definition used by editorial_package.package.
    from io import BytesIO
    from docx import Document
    doc = Document(BytesIO(word))
    text = "\n".join(p.text for p in doc.paragraphs[1:]
                     if p.text and p.style.name in {"Heading 2", "Normal"})
    return sha(text.encode("utf-8"))


def quality_evidence(store, prefix, channel, wanted, *, pin=None):
    """Only content-addressed QA for the exact canonical text counts."""
    from .editorial_channels import genre
    kind = genre(channel)
    if kind not in {"science", "legends", "cinema"}:
        raise PreflightBlocked("channel_unknown")
    if pin is not None:
        if not isinstance(pin, str) or not HEX.fullmatch(pin):
            raise PreflightBlocked("review_pin_invalid")
        paths = [prefix + "quality/" + pin + ".json"]
    else:
        listing = getattr(store, "list", None)
        if not callable(listing):
            raise PreflightBlocked("quality_evidence_missing")
        paths = sorted(listing(prefix + "quality/"))
    valid = []
    for path in paths:
        if not re.fullmatch(re.escape(prefix + "quality/") + r"[0-9a-f]{64}\.json", path):
            continue
        raw = read_bytes(store, path, "quality_evidence_missing")
        if sha(raw) != path.rsplit("/", 1)[-1][:-5]:
            raise PreflightBlocked("quality_report_digest_mismatch")
        try:
            row = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise PreflightBlocked("quality_report_invalid") from exc
        if not isinstance(row, dict) or row.get("text_sha256") != wanted:
            continue
        if row.get("issues") != []:
            raise PreflightBlocked("quality_issues_unresolved")
        if row.get("photo_rights_review"):
            raise PreflightBlocked("image_rights_review_pending")
        detectors = row.get("detectors")
        if (not isinstance(detectors, dict) or set(detectors) != REQUIRED_DETECTORS
                or any(not isinstance(v, dict) or v.get("status") != "completed"
                       for v in detectors.values())):
            continue
        if any(not isinstance(row.get(k), dict) or row[k].get("status") != "completed"
               for k in ("grammar", "editorial", "model_a")):
            continue
        facts = row.get("facts")
        if (not isinstance(facts, dict)
                or facts.get("status") != ("not_applicable" if kind == "legends" else "completed")
                or facts.get("issues") != [] or row["editorial"].get("issues") != []):
            continue
        valid.append(sha(raw))
    if not valid:
        raise PreflightBlocked("current_quality_evidence_missing")
    return sorted(valid)


def parse_timestamp(value):
    if not isinstance(value, str):
        raise PreflightBlocked("launch_boundary_missing")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError("timezone_required")
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise PreflightBlocked("launch_boundary_invalid") from exc


def scheduled_time(article):
    """UTC instant encoded by the Moscow scheduler; one item per slot."""
    match = re.fullmatch(r"scheduled:(science|legends|cinema):"
                         r"(\d{4}-\d{2}-\d{2}:\d{2}:\d{2}):prepare/\1/1", article)
    if match:
        try:
            slot = datetime.strptime(match[2], "%Y-%m-%d:%H:%M")
            return slot.replace(tzinfo=ZoneInfo("Europe/Moscow")).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    raise PreflightBlocked("scheduled_article_invalid")


def completion_time(value):
    """Compare millisecond evidence to the exact launch instant, never a float."""
    if type(value) is not int:
        raise PreflightBlocked("package_completion_time_missing")
    try:
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)
    except OverflowError as exc:
        raise PreflightBlocked("package_completion_time_invalid") from exc


def candidate_status(site, policy, channel, audit_result, stages, existing_records, *, now=None):
    """Classify only; never authorize or write. Older articles stay manual."""
    if not release_enabled(site, policy, channel):
        return "launch_disabled"
    if audit_result.get("status") != "integrity_verified":
        raise PreflightBlocked("integrity_not_verified")
    boundary = parse_timestamp(policy["future_rss_delivery"].get("owner_launch_at"))
    current = now or datetime.now(timezone.utc)
    if boundary > current:
        raise PreflightBlocked("launch_boundary_in_future")
    recorded = completion_time(stages.get("package", {}).get("firstRecordedAt"))
    if recorded < boundary:
        return "archive_requires_owner_approval"
    if recorded > current:
        raise PreflightBlocked("package_completion_in_future")
    matched = False
    for record in existing_records:
        if not isinstance(record, dict):
            raise PreflightBlocked("public_index_invalid")
        source = record.get("publish_source", {})
        if not isinstance(source, dict):
            raise PreflightBlocked("public_index_invalid")
        if source.get("article") == audit_result["article"]:
            if (source.get("package_sha256") == audit_result["package_sha256"]
                    and source.get("text_sha256") == audit_result["text_sha256"]):
                if matched:
                    raise PreflightBlocked("duplicate_public_content")
                matched = True
                continue
            raise PreflightBlocked("public_article_version_conflict")
        if (source.get("text_sha256") == audit_result["text_sha256"]
                or source.get("package_sha256") == audit_result["package_sha256"]):
            raise PreflightBlocked("duplicate_public_content")
    return "already_transferred" if matched else "candidate_only"


def require_stages(article, stages):
    match = ARTICLE.fullmatch(article or "")
    if not match:
        raise PreflightBlocked("article_id_invalid")
    channel = match.group(1)
    if any(stages.get(name, {}).get("status") != "passed"
           or any(value != "passed" for value in stages.get(name, {}).get("checks", {}).values())
           for name in STAGES):
        raise PreflightBlocked("production_stage_incomplete")
    qa = stages["qa"].get("checks", {})
    if not REQUIRED_QA <= {key for key, value in qa.items() if value == "passed"}:
        raise PreflightBlocked("required_release_checks_missing")
    return channel


def audit(store, article, stages, images, *, render=None, text_hash=None):
    """Verify completed stages, exact text QA and all ledger-bound images.

    Rebuild the feed from the exact verified DOCX, never trust cached HTML.
    Missing legacy evidence is a blocker, not permission to repair it.
    """
    channel = require_stages(article, stages)
    prefix = "articles/" + sha(article.encode()) + "/"
    manifest = read_object(store, prefix + "delivery/manifest.json", "manifest_missing")
    if (manifest.get("article") != article
            or manifest.get("publication_authorized") is not False
            or type(manifest.get("images")) is not int
            or manifest["images"] not in (7, 8)
            or not isinstance(manifest.get("text_sha256"), str)
            or not HEX.fullmatch(manifest["text_sha256"])):
        raise PreflightBlocked("manifest_invalid")
    count = manifest["images"]
    if set(images) != set(range(count)):
        raise PreflightBlocked("ledger_image_slots_incomplete")
    word = read_bytes(store, prefix + "delivery/article.docx", "package_missing")
    if sha(word) != manifest.get("sha256"):
        raise PreflightBlocked("package_digest_mismatch")
    try:
        actual_text = (text_hash or document_text_hash)(word)
    except Exception as exc:
        raise PreflightBlocked("package_text_unreadable") from exc
    if actual_text != manifest["text_sha256"]:
        raise PreflightBlocked("package_text_digest_mismatch")
    reports = quality_evidence(store, prefix, channel, actual_text, pin=manifest.get("quality_sha256"))
    rows = []
    hashes = set()
    for slot in range(count):
        name = f"image-{slot:02d}.jpg"
        expected = images[slot].get("sha256")
        raw = read_bytes(store, prefix + channel + "/images/" + name, "image_missing")
        if not isinstance(expected, str) or sha(raw) != expected or expected in hashes:
            raise PreflightBlocked("ledger_image_digest_mismatch")
        from .editorial_dzen_feed import MIN_IMAGE_WIDTH, jpeg_size
        size = jpeg_size(raw)
        if not size or size[0] < MIN_IMAGE_WIDTH:
            raise PreflightBlocked("image_too_narrow")
        hashes.add(expected)
        rows.append({"file": name, "sha256": expected})
    if render is None:
        from .editorial_rss_body import rss_article
        render = rss_article
    try:
        rebuilt = render(word, count, channel, rows, namespace=sha(article.encode()))
    except (ValueError, OSError, KeyError) as exc:
        raise PreflightBlocked("package_rss_rebuild_failed") from exc
    cached = read_object(store, prefix + "delivery/rss-article.json", "rss_body_missing")
    if (cached.get("article") != article
            or cached.get("source_docx_sha256") != sha(word)
            or any(cached.get(key) != rebuilt.get(key) for key in
                   ("body_html", "image_paths", "image_files"))):
        raise PreflightBlocked("rss_body_package_mismatch")
    return {"article": article, "status": "integrity_verified",
            "package_sha256": sha(word), "text_sha256": manifest["text_sha256"],
            "images": count, "quality_report_sha256": reports, "publication_authorized": False}


def main():
    import argparse
    import os
    from .editorial_zen_cloud import CloudCore, GitHubStore, STATE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--article", required=True)
    args = parser.parse_args()
    site = json.loads((ROOT / "config/site.json").read_text())
    policy = json.loads((ROOT / "config/ai_revision_policy.json").read_text())
    try:
        store = GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN"))
        if not store.read(STATE)[0]:
            raise PreflightBlocked("production_ledger_missing")
        stages, images = CloudCore(store).access(lambda core: ledger_evidence(core, args.article))
        result = audit(store, args.article, stages, images)
        channel = args.article.split("/")[1]
        result["global_gate_open"] = release_enabled(site, policy, channel)
        records = []
        if result["global_gate_open"]:
            for path in sorted((ROOT / "content/articles").glob("*.json")):
                try:
                    records.append(json.loads(path.read_text(encoding="utf-8")))
                except (OSError, ValueError) as exc:
                    raise PreflightBlocked("public_index_invalid") from exc
        result["candidate_status"] = candidate_status(site, policy, channel, result, stages, records)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except PreflightBlocked as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc),
                          "publication_authorized": False}))
        return 2
    except Exception:
        print(json.dumps({"status": "blocked", "reason": "preflight_evidence_unavailable",
                          "publication_authorized": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
