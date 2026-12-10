"""Plan the protected post-launch release of a fresh private article.

The planner does not publish or write any repository. Only the trusted
release workflow may commit the returned change set after a local RSS build.
There is no provider transport or production dispatch in this module.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import editorial_private_transfer as transfer
from . import editorial_release_preflight as gate
from . import editorial_private_release_record as proof
from .editorial_channels import enabled_channels


def plan_release(store, article, plan, stages, images, site, policy, existing_records,
                 *, now=None, render=None, text_hash=None):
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
    if type(recorded) is not int:
        raise gate.PreflightBlocked("package_completion_time_missing")
    if recorded < int(boundary.timestamp() * 1000):
        return {"status": "archive_requires_owner_approval", "files": {}}
    if recorded > int(now.timestamp() * 1000):
        raise gate.PreflightBlocked("package_completion_in_future")
    if not isinstance(plan, dict):
        raise gate.PreflightBlocked("release_plan_missing")
    due = plan.get("releaseAt")
    if due is None and article.startswith("scheduled:"):
        raise gate.PreflightBlocked("scheduled_release_time_missing")
    due = gate.parse_timestamp(due) if due is not None else boundary
    if due > now:
        return {"status": "release_not_due", "files": {}}
    from .editorial_length import POLICIES, DEFAULT_POLICY, length_policy
    pinned = plan.get("lengthPolicy", DEFAULT_POLICY)
    if pinned not in POLICIES:
        raise gate.PreflightBlocked("unknown_length_policy")
    with length_policy(pinned):
        receipt, held = transfer.prepare(store, article, stages, images,
                                         render=render, text_hash=text_hash)
    audited = {**receipt, "status": "integrity_verified"}
    existing_records = list(existing_records)
    status = gate.candidate_status(site, policy, channel, audited, stages,
                                   existing_records, now=now)
    if status == "already_transferred":
        prior = next(row for row in existing_records
                     if row.get("publish_source", {}).get("article") == article)
        if (prior.get("status") != "approved" or prior.get("release_hold") is not False
                or prior.get("publication_authorized") is not True):
            raise gate.PreflightBlocked("existing_article_not_released")
    if status != "candidate_only":
        return {"status": status, "files": {}}
    index = next(path for path in held if path.startswith("content/articles/"))
    record = json.loads(held[index])
    refs = {item["report_ref"].rsplit("/", 1)[-1].removesuffix(".json")
            for item in record["ai_checks"]}
    if not refs or any(not gate.HEX.fullmatch(ref) for ref in refs):
        raise gate.PreflightBlocked("current_quality_evidence_missing")
    record.update(status="approved", publication_authorized=True, release_hold=False,
                  publish_at=now.isoformat(), release_mode=proof.MODE,
                  rights_basis="Verified private production ledger image-rights gate.")
    record["private_release_record"] = {
        "schema": proof.MODE,
        "owner_launch_at": boundary.isoformat(),
        "package_completed_at_ms": recorded,
        "release_not_before": due.isoformat(),
        "quality_report_sha256": sorted(refs),
    }
    record["private_release_record"]["record_sha256"] = proof.record_digest(record)
    files = {**held, index: transfer.canonical_json(record)}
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
    root = Path(root).resolve()
    index = root / result["index"]
    for relative, expected in result["files"].items():
        if (root / relative).read_bytes() != expected:
            raise gate.PreflightBlocked("release_checkout_bytes_changed")
    record = json.loads(index.read_bytes())
    if not proof.validate(record, root, site, policy, now):
        raise gate.PreflightBlocked("final_release_record_invalid")
    url = site["site_url"].rstrip("/") + "/" + record["channel"] + "/" + record["slug"] + "/"
    for channel in (record["channel"], "all"):
        feed = root / "site/feeds" / (channel + ".xml")
        try:
            items = ET.parse(feed).findall("./channel/item")
        except (OSError, ET.ParseError) as exc:
            raise gate.PreflightBlocked("release_feed_missing") from exc
        matches = [item for item in items if item.findtext("guid") == url]
        if len(matches) != 1 or item_problems(matches[0]):
            raise gate.PreflightBlocked("release_feed_candidate_missing_or_invalid")
        body = matches[0].findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
        if any(site["site_url"].rstrip("/") + "/" + path.removeprefix("content/") not in body
               for path in record["image_files"]):
            raise gate.PreflightBlocked("release_feed_image_missing")
    for path in record["image_files"]:
        if gate.sha((root / "site" / path.removeprefix("content/")).read_bytes()) != gate.sha((root / path).read_bytes()):
            raise gate.PreflightBlocked("release_site_asset_mismatch")
    if not (root / "site" / record["channel"] / record["slug"] / "index.html").is_file():
        raise gate.PreflightBlocked("release_site_article_missing")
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
                written.append(target)
                handle.write(files[relative])
    except BaseException:
        for path in reversed(written):
            path.unlink(missing_ok=True)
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
    return {"status": "already_transferred", "article": article, "index": index, "files": files}


def main():
    """Trusted runner adapter: read real ledger; optionally build in a disposable checkout."""
    import argparse
    import os
    import subprocess
    import sys
    from .editorial_zen_cloud import CloudCore, GitHubStore, STATE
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
        if not raw:
            raise gate.PreflightBlocked("production_ledger_missing")
        records = load_index(root)

        def inspect(core, article):
            plan, _ = core.article_work(article)
            stages, images = gate.ledger_evidence(core, article)
            return plan, stages, images

        def prepare(article, plan, stages, images, existing):
            return plan_release(store, article, plan, stages, images, site, policy,
                                existing, now=now)

        cloud = CloudCore(store)
        blocked = {}
        recovery = False
        if args.due:
            def capture(core):
                snapshot = core.snapshot()
                evidence = {article: inspect(core, article)
                            for article in due_articles(snapshot, site, policy, records, now=now)}
                return snapshot, evidence
            snapshot, evidence = cloud.access(capture, expected_revision=revision)
            proposals, blocked = collect(snapshot, site, policy, records,
                                         evidence.__getitem__, prepare, now=now)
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
            summary["status"] = "existing_release_build_verified" if recovery else "local_build_verified"
            summary["files"] = [] if recovery else sorted(
                path for result in proposals for path in result["files"])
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
