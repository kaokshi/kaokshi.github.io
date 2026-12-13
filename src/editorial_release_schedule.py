"""Read-only selection of due articles from the existing ZEN CORE ledger.

The existing 15-minute intake tick can ask the release worker to process a
bounded batch. Never initiate production, paid calls, or change schedules.
"""
from datetime import datetime, timezone
from . import editorial_release_preflight as gate
from .editorial_channels import enabled_channels

MAX_BATCH = 18


def active_channels(site, policy, now):
    channels = [ch for ch in enabled_channels() if gate.release_enabled(site, policy, ch)]
    if not channels:
        return []
    boundary = gate.parse_timestamp(policy["future_rss_delivery"].get("owner_launch_at"))
    if boundary > now:
        return []
    return channels


def due_articles(snapshot, site, policy, existing, *, now=None):
    """Select due, fully completed autonomous scheduled jobs; never resume a job."""
    now = now or datetime.now(timezone.utc)
    channels = active_channels(site, policy, now)
    if not channels:
        return []
    boundary = gate.parse_timestamp(policy["future_rss_delivery"]["owner_launch_at"])
    transferred = {row.get("publish_source", {}).get("article") for row in existing}
    candidates = {}
    for job in snapshot.get("jobs", []):
        job_id = job.get("id")
        if (not isinstance(job_id, str) or not job_id.startswith("scheduled:")
                or job.get("mode") != "autonomous"):
            continue
        try:
            due = gate.parse_timestamp(job.get("releaseAt"))
        except gate.PreflightBlocked:
            continue
        if not boundary <= due <= now:
            continue
        for article in job.get("articles", []):
            ident = article.get("id")
            match = gate.ARTICLE.fullmatch(ident or "")
            if (not match or not ident.startswith(job_id + "/")
                    or match.group(1) not in channels or ident in transferred):
                continue
            stages = {row.get("id"): row for row in article.get("stages", [])}
            if any(stages.get(name, {}).get("status") != "passed"
                   or any(v != "passed" for v in stages.get(name, {}).get("checks", {}).values())
                   for name in gate.STAGES):
                continue
            try:
                completed = gate.completion_time(stages["package"].get("firstRecordedAt"))
            except gate.PreflightBlocked:
                continue
            if boundary <= completed <= now:
                candidates[ident] = (due, completed, ident)
    # Failed evidence candidates are left unchanged; later candidates are
    # still inspected. No paid or production attempt is made by this loop.
    return sorted(candidates, key=candidates.get)


def collect(snapshot, site, policy, existing, inspect, prepare, *, now=None):
    """Independent per-article read-only audits, at most 18 successful proposals."""
    proposals, blocked = [], {}
    records = list(existing)
    for article in due_articles(snapshot, site, policy, records, now=now):
        if len(proposals) >= MAX_BATCH:
            break
        try:
            plan, stages, images = inspect(article)
            result = prepare(article, plan, stages, images, records)
            if result["status"] != "release_proposed":
                blocked[article] = result["status"]
                continue
            import json
            records.append(json.loads(result["files"][result["index"]]))
            proposals.append(result)
        except gate.PreflightBlocked as exc:
            blocked[article] = str(exc)
    return proposals, blocked
