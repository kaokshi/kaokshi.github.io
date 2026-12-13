"""Read-only scheduling regression tests; no production or provider access."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

from src import editorial_release_schedule as schedule
from src import editorial_release_preflight as gate

NOW = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
SITE = {"publication_enabled": True, "auto_release_enabled": True,
        "auto_release_active_channels": ["science", "legends"]}
POLICY = {"future_rss_delivery": {"project_launched": True, "currently_active": True,
    "automatic_rss_delivery_after_launch": True, "owner_launch_at": "2026-12-07T12:00:00Z"}}


def job(i, *, channel="science", mode="autonomous", due="2026-12-08T11:00:00Z",
        completed=None, status="passed", prefix="scheduled"):
    key = f"{prefix}:fixture-{i}"
    ident = key + "/" + channel + "/1"
    stages = [{"id": name, "status": "passed"} for name in gate.STAGES]
    stages[-1].update(status=status, firstRecordedAt=(
        int(NOW.timestamp()*1000)-1000 if completed is None else completed))
    return {"id": key, "mode": mode, "releaseAt": due,
            "articles": [{"id": ident, "stages": stages}]}


class ReleaseScheduleTest(unittest.TestCase):
    def test_selects_only_due_completed_autonomous_scheduled_articles(self):
        good = job(1)
        snapshot = {"jobs": [good, job(2, mode="manual"), job(3, mode="semi_autonomous"),
                             job(4, due="2026-12-08T13:00:00Z"), job(5, status="blocked"),
                             job(6, completed=0), job(7, channel="cinema"),
                             job(8, prefix="agent"), job(9, due=None),
                             job(10, completed=int(NOW.timestamp()*1000)+1)]}
        self.assertEqual(schedule.due_articles(snapshot, SITE, POLICY, [], now=NOW),
                         [good["articles"][0]["id"]])

    def test_prelaunch_due_and_fractional_completion_stay_manual(self):
        rows = [job(1, due="2026-12-07T11:59:59Z"), job(2, completed=0), job(3, completed=True),
                job(4, completed=10**100), job(5, completed=int(NOW.timestamp() * 1000)-500)]
        policy = {"future_rss_delivery": {**POLICY["future_rss_delivery"],
                                          "owner_launch_at": "2026-12-08T11:59:59.500001Z"}}
        rows[4]["releaseAt"] = NOW.isoformat()
        self.assertEqual(schedule.due_articles({"jobs": rows}, SITE, policy, [], now=NOW), [])
        rows[4]["articles"][0]["stages"][-1]["firstRecordedAt"] += 1
        self.assertEqual(schedule.due_articles({"jobs": rows}, SITE, policy, [], now=NOW),
                         [rows[4]["articles"][0]["id"]])

    def test_prelaunch_and_already_transferred_do_not_dispatch(self):
        row = job(1)
        ident = row["articles"][0]["id"]
        snapshot = {"jobs": [row]}
        self.assertEqual(schedule.due_articles(snapshot, {**SITE, "publication_enabled": False},
                                              POLICY, [], now=NOW), [])
        self.assertEqual(schedule.due_articles(snapshot, SITE, POLICY,
                         [{"publish_source": {"article": ident}}], now=NOW), [])

    def test_missing_launch_timestamp_does_not_open_gate(self):
        policy = {"future_rss_delivery": dict(POLICY["future_rss_delivery"])}
        del policy["future_rss_delivery"]["owner_launch_at"]
        with self.assertRaisesRegex(gate.PreflightBlocked, "launch_boundary_missing"):
            schedule.active_channels(SITE, policy, NOW)

    def test_deterministic_order_and_independent_blocker(self):
        snapshot = {"jobs": [job(2), job(1)]}
        first, second = sorted(j["articles"][0]["id"] for j in snapshot["jobs"])
        seen = []
        def inspect(article):
            seen.append(article)
            if article == first:
                raise gate.PreflightBlocked("current_quality_evidence_missing")
            return {}, {}, {}
        def prepare(article, plan, stages, images, existing):
            return {"status": "release_proposed", "index": "fixture",
                    "files": {"fixture": json.dumps({"publish_source": {"article": article}}).encode()}}
        proposals, blocked = schedule.collect(snapshot, SITE, POLICY, [], inspect, prepare, now=NOW)
        self.assertEqual(seen, [first, second])
        self.assertEqual(blocked, {first: "current_quality_evidence_missing"})
        self.assertEqual(len(proposals), 1)

    def test_batch_cap_and_duplicate_detection_between_proposals(self):
        snapshot = {"jobs": [job(i) for i in range(25)]}
        seen = []
        def prepare(article, plan, stages, images, existing):
            seen.append(len(existing))
            return {"status": "release_proposed", "index": "fixture",
                    "files": {"fixture": json.dumps({"publish_source": {"article": article}}).encode()}}
        proposals, blocked = schedule.collect(snapshot, SITE, POLICY, [], lambda _: ({},{},{}),
                                              prepare, now=NOW)
        self.assertEqual(len(proposals), 18)
        self.assertEqual(seen, list(range(18)))
        self.assertFalse(blocked)


if __name__ == "__main__":
    unittest.main()
