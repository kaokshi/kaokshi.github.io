"""Informational ledger estimates. Never reserve or dispatch from a forecast."""
from collections import defaultdict
from decimal import Decimal
from statistics import median
import re
import json

from .editorial_zen_core import STAGES, amount


def _uninterrupted(job):
    # A transition back to automatic mode cannot recover how long a
    # reviewer held the article. Use the same rule on both sides of the ETA.
    return job.get("mode") == "autonomous" and not job.get("modeRevision")


def estimates(core, snapshot, job_id, now):
    pending = defaultdict(Decimal)
    profiles = {}
    for key, raw in core.db.execute("SELECT id,intent FROM jobs"):
        plan = json.loads(raw)
        models = plan.get("editorialSettings", {}).get("models", {})
        profiles[key] = (models.get("hash"), plan.get("lengthPolicy", "v1"))
    recent = defaultdict(list)
    alerts = defaultdict(list)
    # Compare only earlier charges of the same kind. Keep corrections separate
    # from generation and do not mix the prices of different channel lanes.
    for article, op, stage, reason, main, reserve, actual in core.db.execute(
            "SELECT article,id,stage,reason,main,reserve,actual FROM spend ORDER BY rowid"):
        if actual is None:
            pending[article] += amount(main) + amount(reserve)
            continue
        price = amount(actual)
        if not price:
            continue
        step = re.sub(r"^image-[0-9]{2}-", "image-", op.rsplit("/", 1)[-1])
        owner, channel, _ = article.split("/")
        peers = recent[profiles.get(owner), channel, stage, reason, step]
        if owner == job_id and len(peers) >= 5:
            center = median(peers[-30:])
            deviation = median(abs(x-center) for x in peers[-30:])
            if price > max(2 * center, center + 3 * deviation):
                alerts[article].append(price)
        peers.append(price)
    samples = defaultdict(list)
    for job in snapshot["jobs"]:
        # As with request-level outliers, compare only the same pinned models,
        # reasoning, provider routes and length policy. Revisions alone do not
        # affect the hash. Manual pauses are not autonomous processing time.
        if job["id"] == job_id or profiles.get(job["id"]) != profiles[job_id]:
            continue
        timed = _uninterrupted(job)
        for article in job["articles"]:
            key = article["id"]
            stages = article["stages"]
            if key in pending or not all(s["status"] == "passed" for s in stages):
                continue
            cost = amount(article["meteredRub"])
            if cost > 0:
                times = [s.get("recordedAt") for s in stages] if timed else []
                samples[key.split("/")[1]].append((cost, times))
    result = {}
    job = next(j for j in snapshot["jobs"] if j["id"] == job_id)
    for article in job["articles"]:
        key = article["id"]
        history = samples[key.split("/")[1]]
        row = result[key] = {"sampleSize": len(history), "pendingRub": format(pending.get(key, 0), "f")}
        if alerts[key]:
            row["unusualRequests"] = len(alerts[key])
            row["largestUnusualRub"] = format(max(alerts[key]), "f")
        qa = next(s for s in article["stages"] if s["id"] == "qa")
        checks = qa.get("checks", {})
        if checks.get("contact_sheet_advisory") == "pending":
            row["contactSheetReview"] = True
        for slot in article["acceptedImageSlots"]:
            if checks.get(f"alternative_cover_{slot}") == "pending":
                row["suggestedCoverSlot"] = slot
        passed = sum(s["status"] == "passed" for s in article["stages"])
        if len(history) >= 3:
            typical = median(cost for cost, _ in history)
            row["typicalRub"] = format(typical, "f")
            row["highCost"] = amount(article["meteredRub"]) > 2 * typical
            if (0 < passed < len(STAGES) and article["stages"][passed]["status"] == "not_started"
                    and key not in pending and _uninterrupted(job)):
                times = [ts[-1] - ts[passed-1] for _, ts in history
                         if len(ts) == len(STAGES) and all(type(t) is int for t in ts)
                         and ts == sorted(ts) and ts[-1] > ts[passed-1]]
                if len(times) >= 3:
                    row["typicalMinutesLeft"] = max(1, round(median(times) / 60000))
        if passed < len(STAGES):
            stage = article["stages"][passed]
            since = stage.get("blockedAt")
            if type(since) is int and stage["status"] in ("failed", "blocked") and now >= since:
                row["blockedMinutes"] = (now - since) // 60000
    return result
