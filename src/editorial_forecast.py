"""Informational ledger estimates. Never reserve or dispatch from a forecast."""
from collections import defaultdict
from decimal import Decimal
from statistics import median

from .editorial_zen_core import STAGES, amount


def estimates(core, snapshot, job_id, now):
    pending = defaultdict(Decimal)
    for article, main, reserve in core.db.execute("SELECT article,main,reserve FROM spend WHERE actual IS NULL"):
        pending[article] += amount(main) + amount(reserve)
    samples = defaultdict(list)
    for job in snapshot["jobs"]:
        if job["id"] == job_id:
            continue
        for article in job["articles"]:
            key = article["id"]
            stages = article["stages"]
            if key in pending or not all(s["status"] == "passed" for s in stages):
                continue
            cost = amount(article["meteredRub"])
            if cost > 0:
                samples[key.split("/")[1]].append((cost, [s.get("recordedAt") for s in stages]))
    result = {}
    job = next(j for j in snapshot["jobs"] if j["id"] == job_id)
    for article in job["articles"]:
        key = article["id"]
        history = samples[key.split("/")[1]]
        row = result[key] = {"sampleSize": len(history), "pendingRub": format(pending.get(key, 0), "f")}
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
                    and key not in pending and job["mode"] == "autonomous"):
                times = [ts[-1] - ts[passed-1] for _, ts in history
                         if all(type(t) is int for t in ts) and ts == sorted(ts) and ts[-1] > ts[passed-1]]
                if len(times) >= 3:
                    row["typicalMinutesLeft"] = max(1, round(median(times) / 60000))
        if passed < len(STAGES):
            stage = article["stages"][passed]
            since = stage.get("blockedAt")
            if type(since) is int and stage["status"] in ("failed", "blocked") and now >= since:
                row["blockedMinutes"] = (now - since) // 60000
    return result
