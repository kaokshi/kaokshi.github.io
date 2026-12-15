"""Private post-launch comparison. Use channel-bound Studio reports and verified metadata."""
import argparse
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path

from .zen_dzen_xlsx import import_report
from .editorial_zen_core import amount


def ratio(a, b):
    return round(float(a / b), 5) if b else None


def analyze(report, metadata):
    if (report.get("channel_binding") != "expected_id_matched" or report.get("source") != "dzen_studio_xlsx"
            or metadata.get("channel") != report["channel"] or metadata.get("verified") is not True
            or metadata.get("snapshot_id") != report["snapshot_id"]):
        raise ValueError("unverified_outcome_binding")
    sheet = report["dzen_platform"]
    if any(sheet["total_minus_publication_sum"].values()):
        raise ValueError("unreconciled_studio_totals")
    groups = defaultdict(list)
    for pub in sheet["publications"]:
        meta = metadata["publications"].get(pub["id"])
        if not meta:
            continue
        if not isinstance(meta.get("topic"), str) or not meta["topic"].strip():
            raise ValueError("invalid_topic")
        metrics = pub["metrics"]
        # The Studio field combines reads and views. It cannot establish completions.
        item = {"opens": metrics["opens"], "impressions": metrics["impressions"],
                "views": metrics["reads_and_views"], "minutes": metrics["watch_minutes"]}
        if "confirmedRub" in meta:
            item["cost"] = amount(meta["confirmedRub"])
        for numerator, denominator in (("clicks", "eligibleImpressions"), ("completions", "starts")):
            if numerator in meta or denominator in meta:
                a, b = meta.get(numerator), meta.get(denominator)
                if type(a) is not int or type(b) is not int or not 0 <= a <= b:
                    raise ValueError("invalid_verified_counts")
                item.update({numerator: a, denominator: b})
        hour = datetime.fromisoformat(pub["published_at_excel_local"]).hour
        groups["hour", str(hour)].append(item)
        groups["topic", meta["topic"]].append(item)
        for key in ("cover", "headline"):
            if isinstance(meta.get(key), str) and meta[key].strip():
                groups[key, meta[key]].append(item)
    rows = []
    for (dimension, label), entries in sorted(groups.items()):
        def rate(a, b):
            if not all(a in e and b in e for e in entries):
                return None
            return ratio(sum(e[a] for e in entries), sum(e[b] for e in entries))
        rows.append({"dimension": dimension, "group": label, "publications": len(entries),
                     "opensPerImpression": rate("opens", "impressions"), "ctr": rate("clicks", "eligibleImpressions"),
                     "completionRate": rate("completions", "starts"), "minutesPerReadOrView": rate("minutes", "views"),
                     "rubPerReadOrView": rate("cost", "views")})
    suggestions = []
    for dimension in ("topic", "hour", "cover", "headline"):
        metric = "ctr" if dimension in ("cover", "headline") else "completionRate"
        dimension_rows = [r for r in rows if r["dimension"] == dimension]
        # Missing metadata or labels cannot silently restrict the comparison to
        # a subset of the channel report. The groups are still descriptive.
        if sum(r["publications"] for r in dimension_rows) != len(sheet["publications"]):
            continue
        eligible = [r for r in dimension_rows if r["publications"] >= 5]
        # An otherwise comparable group without a verified rate must not
        # be dropped to make a different group look like the winner.
        if len(eligible) < 2 or any(r[metric] is None for r in eligible):
            continue
        best = max(eligible, key=lambda r: r[metric])
        if best[metric] > min(r[metric] for r in eligible):
            suggestions.append({"dimension": dimension, "metric": metric,
                                "candidateForExperiment": best["group"]})
    return {"channel": report["channel"], "groups": rows, "experiments": suggestions,
            "publicationAuthorized": False, "productionModified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("metadata", type=Path)
    parser.add_argument("--channel-id", required=True)
    parser.add_argument("--days", type=int, required=True)
    args = parser.parse_args()
    meta = json.loads(args.metadata.read_bytes(), parse_float=Decimal)
    report = import_report(args.workbook.read_bytes(), meta["channel"], args.channel_id, period_days=args.days)
    print(json.dumps(analyze(report, meta), ensure_ascii=False))


if __name__ == "__main__":
    main()
