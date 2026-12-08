"""Read-only preflight for the future autonomous private-to-RSS route.

Never calls a model, writes to the private store or publishes a file.
A successful audit is necessary, not sufficient, for a release.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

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


def audit(store, article, stages, images, *, render=None):
    """Verify completed stages, package bytes and all seven ledger-bound images.

    Rebuild the feed from the exact verified DOCX, never trust cached HTML.
    Missing legacy evidence is a blocker, not permission to repair it.
    """
    match = ARTICLE.fullmatch(article or "")
    if not match:
        raise PreflightBlocked("article_id_invalid")
    channel = match.group(1)
    if any(stages.get(name, {}).get("status") != "passed"
           or any(value != "passed" for value in stages.get(name, {}).get("checks", {}).values())
           for name in STAGES):
        raise PreflightBlocked("production_stage_incomplete")
    if set(images) != set(range(7)):
        raise PreflightBlocked("ledger_image_slots_incomplete")
    prefix = "articles/" + sha(article.encode()) + "/"
    manifest = read_object(store, prefix + "delivery/manifest.json", "manifest_missing")
    if (manifest.get("article") != article
            or manifest.get("publication_authorized") is not False
            or manifest.get("images") != 7
            or not isinstance(manifest.get("text_sha256"), str)
            or not HEX.fullmatch(manifest["text_sha256"])):
        raise PreflightBlocked("manifest_invalid")
    word = read_bytes(store, prefix + "delivery/article.docx", "package_missing")
    if sha(word) != manifest.get("sha256"):
        raise PreflightBlocked("package_digest_mismatch")
    rows = []
    hashes = set()
    for slot in range(7):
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
        rebuilt = render(word, 7, channel, rows, namespace=sha(article.encode()))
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
            "images": 7, "publication_authorized": False}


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
        result["global_gate_open"] = release_enabled(site, policy, args.article.split("/")[1])
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except PreflightBlocked as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc),
                          "publication_authorized": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
