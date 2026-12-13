"""Plan the protected post-launch release of a fresh private article.

The planner does not publish or write any repository. Only the trusted
release workflow may commit the returned change set after a local RSS build.
There is no provider transport or production dispatch in this module.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import editorial_private_transfer as transfer
from . import editorial_release_preflight as gate
from . import editorial_private_release_record as proof
from .editorial_channels import enabled_channels


def _automatic_content(store, article, stages, images, now):
    """The release path never chooses a report by listing a directory.

    Only a v2 delivery can bind the two reviews to both text representations,
    the real DOCX, its exact RSS, and the same ordered set of accepted images.
    Legacy held transfers still use their non-authorizing audit.
    """
    from . import editorial_publish as publish
    from .editorial_manifest import SCHEMA, delivery_hashes
    from .editorial_image_provenance import audit
    from .editorial_length import check_article_length
    channel = gate.require_stages(article, stages)
    namespace = gate.sha(article.encode())
    prefix = "articles/" + namespace + "/"
    store = transfer.Snapshot(store)
    manifest = gate.read_object(store, prefix + "delivery/manifest.json", "manifest_missing")
    if (manifest.get("schema") != SCHEMA or manifest.get("article") != article
            or manifest.get("publication_authorized") is not False):
        raise gate.PreflightBlocked("automatic_manifest_required")
    try:
        source, visible = delivery_hashes(manifest)
    except ValueError as exc:
        raise gate.PreflightBlocked("automatic_review_pins_invalid") from exc
    if manifest["quality_sha256"] == manifest["text_qa_sha256"]:
        raise gate.PreflightBlocked("automatic_review_pins_invalid")
    # Keep the stricter ledger QA checks; do not let an unpinned successful
    # retry authorize a different sealed report or scan unrelated paid retries.
    gate.quality_evidence(store, prefix, channel, visible, pin=manifest["quality_sha256"])
    feed = gate.read_object(store, prefix + "delivery/rss-article.json", "rss_body_missing")
    if (feed.get("publication_authorized") is not False or feed.get("asset_namespace") != namespace
            or feed.get("images") != manifest.get("images")):
        raise gate.PreflightBlocked("rss_body_package_mismatch")
    try:
        record, raw = publish.verified_content(store, article, prefix, channel,
                                               manifest, now.isoformat())
    except publish.PublishBlocked as exc:
        raise gate.PreflightBlocked(str(exc)) from exc
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise gate.PreflightBlocked("automatic_evidence_invalid") from exc
    if any(feed.get(k) != record[k] for k in ("body_html", "image_files")):
        raise gate.PreflightBlocked("rss_body_package_mismatch")
    length, issue = check_article_length(record["body_html"], record["length_exception_reason"])
    if issue or length != record["characters_without_spaces"]:
        raise gate.PreflightBlocked(issue or "article_length_mismatch")
    record["publish_source"].update(source_markdown_sha256=source,
                                    title_sha256=manifest["title_sha256"])
    if not isinstance(images, dict) or set(images) != set(range(len(raw))):
        raise gate.PreflightBlocked("ledger_image_slots_incomplete")
    sources = []
    for slot, info in enumerate(record["image_sources"]):
        ledger = images[slot]
        if (not isinstance(ledger, dict) or ledger.get("sha256") != info["sha256"]
                or not isinstance(ledger.get("original_sha256"), str)
                or (info.get("original_sha256") or info["sha256"]) != ledger["original_sha256"]):
            raise gate.PreflightBlocked("ledger_image_digest_mismatch")
        # No raw/private URL, licence agreement, prompt or provider diagnostics.
        row = {k: v for k, v in info.items() if k in proof.PUBLIC_FIELDS and v is not None}
        row["original_sha256"] = ledger["original_sha256"]
        sources.append(row)
    record.update(image_sources=sources, image_rights_audit=audit(sources))
    proof.require_sources(record)
    return record, dict(zip(record["image_files"], raw, strict=True))


def plan_release(store, article, plan, stages, images, site, policy, existing_records, *, now=None):
    """Build a release proposal only from fresh trusted production evidence."""
    match = gate.ARTICLE.fullmatch(article or "")
    if not match:
        raise gate.PreflightBlocked("article_id_invalid")
    channel = match.group(1)
    if channel not in enabled_channels() or not gate.release_enabled(site, policy, channel):
        return {"status": "launch_disabled", "files": {}}
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise gate.PreflightBlocked("release_time_invalid")
    boundary = gate.parse_timestamp(policy["future_rss_delivery"].get("owner_launch_at"))
    if boundary > now:
        raise gate.PreflightBlocked("launch_boundary_in_future")
    recorded = stages.get("package", {}).get("firstRecordedAt")
    completed = gate.completion_time(recorded)
    if completed < boundary:
        return {"status": "archive_requires_owner_approval", "files": {}}
    if completed > now:
        raise gate.PreflightBlocked("package_completion_in_future")
    if not isinstance(plan, dict):
        raise gate.PreflightBlocked("release_plan_missing")
    # An explicit ID is not a way around current effective mode.
    if plan.get("mode") != "autonomous":
        return {"status": "manual_release_required", "files": {}}
    due = plan.get("releaseAt")
    if due is None and article.startswith("scheduled:"):
        raise gate.PreflightBlocked("scheduled_release_time_missing")
    due = gate.parse_timestamp(due) if due is not None else boundary
    if due < boundary:
        return {"status": "archive_requires_owner_approval", "files": {}}
    if due > now:
        return {"status": "release_not_due", "files": {}}
    if article.startswith("scheduled:") and due != gate.scheduled_time(article):
        raise gate.PreflightBlocked("scheduled_release_time_mismatch")
    from .editorial_length import POLICIES, DEFAULT_POLICY, length_policy
    pinned = plan.get("lengthPolicy", DEFAULT_POLICY)
    if not isinstance(pinned, str) or pinned not in POLICIES:
        raise gate.PreflightBlocked("unknown_length_policy")
    with length_policy(pinned):
        record, files = _automatic_content(store, article, stages, images, now)
    audited = {**record["publish_source"], "status": "integrity_verified"}
    existing_records = list(existing_records)
    status = gate.candidate_status(site, policy, channel, audited, stages,
                                   existing_records, now=now)
    if status == "already_transferred":
        prior = next(row for row in existing_records
                     if row.get("publish_source", {}).get("article") == article)
        if (prior.get("status") != "approved" or prior.get("release_hold") is not False
                or prior.get("publication_authorized") is not True
                or prior.get("release_mode") != proof.MODE
                or prior.get("publish_source") != record["publish_source"]
                or prior.get("image_sources") != record["image_sources"]):
            raise gate.PreflightBlocked("existing_article_not_released")
    if status != "candidate_only":
        return {"status": status, "files": {}}
    fingerprints = {s[k] for s in record["image_sources"] for k in ("sha256", "original_sha256")}
    for prior in existing_records:
        if any(isinstance(row, dict) and row.get(k) in fingerprints
               for row in prior.get("image_sources") or [] for k in ("sha256", "original_sha256")):
            raise gate.PreflightBlocked("duplicate_public_image")
    slug = f"{channel}-{int(article.rsplit('/', 1)[1]):02d}-{gate.sha(article.encode())[:12]}"
    index = f"content/articles/{slug}.json"
    record.update(slug=slug, status="approved", publication_authorized=True, release_hold=False,
                  publish_at=now.isoformat(), release_mode=proof.MODE, rights_reviewed=True,
                  editorial_reviewed=True, ai_reviewed=True,
                  rights_basis="Checked ledger and matching image metadata, not legal clearance.")
    record["private_release_record"] = {
        "schema": proof.MODE, "mode": plan["mode"],
        "owner_launch_at": boundary.isoformat(),
        "package_completed_at_ms": recorded,
        "release_not_before": due.isoformat(),
        "quality_report_sha256": [audited["quality_sha256"]],
        "text_qa_sha256": audited["text_qa_sha256"],
    }
    record["private_release_record"]["record_sha256"] = proof.record_digest(record)
    files[index] = transfer.canonical_json(record)
    return {"status": "release_proposed", "article": article, "index": index,
            "files": files}


def load_index(root):
    root = Path(root)
    result = []
    for path in sorted((root / "content/articles").glob("*.json")):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise gate.PreflightBlocked("public_index_invalid") from exc
        if not isinstance(row, dict):
            raise gate.PreflightBlocked("public_index_invalid")
        result.append(row)
    return result


def verify_built_release(result, root, site, policy, now):
    """Check the exact article survived the existing build in both RSS feeds."""
    from xml.etree import ElementTree as ET
    from .rss_verify import item_problems
    from .build import abs_content
    from .editorial_image_provenance import with_attribution
    from .editorial_dzen_feed import item_body
    from email.utils import format_datetime
    root = Path(root).resolve()
    index = root / result["index"]
    for relative, expected in result["files"].items():
        if (root / relative).read_bytes() != expected:
            raise gate.PreflightBlocked("release_checkout_bytes_changed")
    record = json.loads(index.read_bytes())
    if not proof.validate(record, root, site, policy, now):
        raise gate.PreflightBlocked("final_release_record_invalid")
    url = site["site_url"].rstrip("/") + "/" + record["channel"] + "/" + record["slug"] + "/"
    credited = with_attribution(record["body_html"], record["image_sources"])
    base = site["site_url"].rstrip("/")
    expected_body = item_body(record["title"], abs_content(credited, base))
    cover = record["image_files"][0]
    for channel in (record["channel"], "all"):
        feed = root / "site/feeds" / (channel + ".xml")
        try:
            items = ET.parse(feed).findall("./channel/item")
        except (OSError, ET.ParseError) as exc:
            raise gate.PreflightBlocked("release_feed_missing") from exc
        matches = [item for item in items if item.findtext("guid") == url]
        if len(matches) != 1 or item_problems(matches[0]):
            raise gate.PreflightBlocked("release_feed_candidate_missing_or_invalid")
        item = matches[0]
        body = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
        if (body != expected_body or item.findtext("title") != record["title"]
                or item.findtext("link") != url or item.findtext("pubDate") !=
                format_datetime(datetime.fromisoformat(record["publish_at"]))
                or [node.attrib for node in item.findall("enclosure")] != [{
                    "url": base + cover.removeprefix("content"), "type": "image/jpeg",
                    "length": str(len(result["files"][cover]))}]):
            raise gate.PreflightBlocked("release_feed_content_mismatch")
    for path in record["image_files"]:
        if gate.sha((root / "site" / path.removeprefix("content/")).read_bytes()) != gate.sha((root / path).read_bytes()):
            raise gate.PreflightBlocked("release_site_asset_mismatch")
    page = root / "site" / record["channel"] / record["slug"] / "index.html"
    if not page.is_file():
        raise gate.PreflightBlocked("release_site_article_missing")
    if credited not in page.read_text(encoding="utf-8"):
        raise gate.PreflightBlocked("release_site_article_mismatch")
    return {"status": "local_build_verified", "article": result["article"],
            "publication_authorized": False}


def stage_checkout(result, root):
    """Write a proposal only into an isolated disposable checkout.

    Existing content is never replaced. The caller must discard the checkout
    on a failed build and use a non-force fast-forward commit on success.
    """
    if result.get("status") != "release_proposed":
        raise gate.PreflightBlocked("release_proposal_missing")
    root = Path(root).resolve()
    repository = gate.ROOT.resolve()
    if root == repository or repository in root.parents:
        raise gate.PreflightBlocked("scratch_inside_repository")
    files = result["files"]
    index = result["index"]
    record = json.loads(files[index])
    if set(files) != {index, *record["image_files"]}:
        raise gate.PreflightBlocked("release_file_set_invalid")
    for relative in files:
        target = root / relative
        if (not relative.startswith(("content/articles/", "content/assets/"))
                or target.resolve() != target or root not in target.parents
                or target.exists() or target.is_symlink()):
            raise gate.PreflightBlocked("release_checkout_conflict")
    written = []
    try:
        # Article index is last: interrupted asset writes cannot make it eligible.
        for relative in sorted(files, key=lambda x: (x == index, x)):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as handle:
                written.append((target, os.fstat(handle.fileno())))
                handle.write(files[relative])
    except BaseException as exc:
        # Never unlink a competing writer's replacement on rollback.
        for path, original in reversed(written):
            try:
                if os.path.samestat(path.lstat(), original):
                    path.unlink()
            except FileNotFoundError:
                pass
        if isinstance(exc, FileExistsError):
            raise gate.PreflightBlocked("release_checkout_conflict") from exc
        raise
    return {"status": "staged_in_disposable_checkout"}


def recovery_proposal(root, article, records, site, policy, now):
    """Rebuild an already committed release without changing its date or bytes."""
    root = Path(root).resolve()
    found = [row for row in records if row.get("publish_source", {}).get("article") == article]
    if len(found) != 1 or not proof.validate(found[0], root, site, policy, now):
        raise gate.PreflightBlocked("existing_release_not_verified")
    record = found[0]
    index = f"content/articles/{record['slug']}.json"
    files = {path: (root / path).read_bytes() for path in [index, *record["image_files"]]}
    if files[index] != transfer.canonical_json(record):
        raise gate.PreflightBlocked("existing_release_not_verified")
    return {"status": "already_transferred", "article": article, "index": index, "files": files}


def main():
    """Trusted runner adapter: read real ledger; optionally build in a disposable checkout."""
    import argparse
    import subprocess
    import sys
    from .editorial_zen_cloud import CloudCore, GitHubStore, STATE
    from .editorial_zen_core import CoreBlocked
    from .editorial_release_schedule import active_channels, due_articles, collect
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--article")
    scope.add_argument("--due", action="store_true")
    parser.add_argument("--checkout", type=Path,
                        help="External disposable checkout; omitted means plan only")
    args = parser.parse_args()
    root = args.checkout.resolve() if args.checkout else gate.ROOT
    try:
        if args.checkout:
            repository = gate.ROOT.resolve()
            if root == repository or repository in root.parents:
                raise gate.PreflightBlocked("scratch_inside_repository")
            for name in ("config/site.json", "config/ai_revision_policy.json"):
                if (root / name).read_bytes() != (repository / name).read_bytes():
                    raise gate.PreflightBlocked("release_checkout_config_mismatch")
        site = json.loads((root / "config/site.json").read_bytes())
        policy = json.loads((root / "config/ai_revision_policy.json").read_bytes())
        now = datetime.now(timezone.utc)
        channels = active_channels(site, policy, now)
        if args.article:
            match = gate.ARTICLE.fullmatch(args.article)
            if not match:
                raise gate.PreflightBlocked("article_id_invalid")
            channels = [ch for ch in channels if ch == match.group(1)]
        if not channels:
            print(json.dumps({"status": "launch_disabled", "publication_authorized": False}))
            return 0
        store = GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN"))
        raw, revision = store.read(STATE)
        if not raw or not revision:
            raise gate.PreflightBlocked("production_ledger_missing")

        def confirm_snapshot():
            # A stop/mode change in the private ledger or launch config during
            # asset retrieval/build invalidates the entire disposable checkout.
            if store.read(STATE) != (raw, revision):
                raise gate.PreflightBlocked("release_ledger_changed")
            for name, initial in (("config/site.json", site),
                                  ("config/ai_revision_policy.json", policy)):
                if any(json.loads((path / name).read_bytes()) != initial for path in (root, gate.ROOT)):
                    raise gate.PreflightBlocked("release_checkout_config_mismatch")

        records = load_index(root)

        def inspect(core, article):
            plan, _ = core.article_work(article)
            stages, images = gate.ledger_evidence(core, article)
            return plan, stages, images

        def prepare(article, plan, stages, images, existing):
            try:
                return plan_release(store, article, plan, stages, images, site, policy,
                                    existing, now=now)
            except gate.PreflightBlocked:
                raise
            except (KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
                raise gate.PreflightBlocked("automatic_evidence_invalid") from exc

        cloud = CloudCore(store)
        blocked = {}
        recovery = False
        if args.due:
            def capture(core):
                snapshot = core.snapshot()
                evidence = {}
                for article in due_articles(snapshot, site, policy, records, now=now):
                    try:
                        evidence[article] = inspect(core, article)
                    except (CoreBlocked, ValueError, TypeError, KeyError, AttributeError):
                        evidence[article] = None
                return snapshot, evidence

            snapshot, evidence = cloud.access(capture, expected_revision=revision)

            def captured(article):
                if evidence[article] is None:
                    raise gate.PreflightBlocked("article_ledger_evidence_invalid")
                return evidence[article]

            proposals, blocked = collect(snapshot, site, policy, records, captured, prepare, now=now)
            status = "release_proposed" if proposals else "no_due_release"
        else:
            plan, stages, images = cloud.access(lambda c: inspect(c, args.article),
                                                expected_revision=revision)
            result = prepare(args.article, plan, stages, images, records)
            status = result["status"]
            proposals = [result] if status == "release_proposed" else []
            if args.checkout and status == "already_transferred":
                proposals = [recovery_proposal(root, args.article, records, site, policy, now)]
                recovery = True
        summary = {"status": status, "count": len(proposals),
                   "blocked_count": len(blocked),
                   "blocked_reasons": sorted(set(blocked.values())),
                   "publication_authorized": False}
        if proposals:
            confirm_snapshot()
        if args.checkout and proposals:
            if not recovery:
                for result in proposals:
                    stage_checkout(result, root)
            for script in ("src/build.py", "src/rss_verify.py"):
                subprocess.run([sys.executable, str(root / script)], cwd=root,
                               check=True, stdout=sys.stderr,
                               env={k: v for k, v in os.environ.items()
                                    if k != "EDITORIAL_PRIVATE_TOKEN"})
            for result in proposals:
                verify_built_release(result, root, site, policy, datetime.now(timezone.utc))
            confirm_snapshot()
            summary["status"] = "existing_release_build_verified" if recovery else "local_build_verified"
            pins = {} if recovery else {name: gate.sha(raw) for result in proposals
                                        for name, raw in result["files"].items()}
            summary["files"] = sorted(pins)
            summary["file_sha256"] = pins
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except gate.PreflightBlocked as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc),
                          "publication_authorized": False}))
        return 2
    except Exception:
        print(json.dumps({"status": "blocked", "reason": "release_evidence_or_build_unavailable",
                          "publication_authorized": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
