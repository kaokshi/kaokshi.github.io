"""CLI regression tests for outcome advice; every article, ID and metric is synthetic."""
import copy
from datetime import datetime
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree as ET
import zipfile

from src.zen_dzen_xlsx import import_report
from tests.test_zen_dzen_xlsx import fixture

ROOT = Path(__file__).resolve().parents[1]
CHANNEL_ID = "a" * 24


def make_workbook(cohorts):
    """Repeat the real parser's minimal fixture with distinct rows and reconciled totals."""
    data = fixture(start="2026-11-01", end="2026-11-30")
    result = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as original, zipfile.ZipFile(result, "w") as new:
        for path in original.namelist():
            raw = original.read(path)
            if path.startswith("xl/worksheets/"):
                tree = ET.fromstring(raw)
                table = tree.find("sheetData")
                total, sample = table[-2:]
                table.remove(sample)
                for c in total:
                    key = c.get("r")[0]
                    if key >= "F":
                        # Only Dzen traffic is used for outcomes. Keep all-platform data
                        # conspicuously different so a source mix-up is observable.
                        multiplier = 10 if path.endswith("sheet1.xml") and key == "F" else 1
                        c.find("v").text = str(int(sample.find(f"c[@r='{key}5']/v").text)
                                               * len(cohorts) * multiplier)
                for index, (pub_id, group) in enumerate(cohorts, start=5):
                    row = copy.deepcopy(sample)
                    for c in row:
                        key = c.get("r")[0]
                        c.set("r", key + str(index))
                        if key == "A":
                            hour = 8 + group
                            stamp = datetime(2026, 11, 12, hour)
                            c.find("v").text = str((stamp - datetime(1899, 12, 30)).total_seconds() / 86400)
                        elif key == "E":
                            c.find("is/t").text = f"https://dzen.ru/media/id/{CHANNEL_ID}/{pub_id}"
                        elif key == "F" and path.endswith("sheet1.xml"):
                            c.find("v").text = str(int(c.find("v").text) * 10)
                    table.append(row)
                raw = ET.tostring(tree, encoding="utf-8")
            new.writestr(path, raw)
    return result.getvalue()


def sample(counts):
    cohorts, metadata = [], {}
    for group, values in enumerate(counts):
        label = f"synthetic-{group}"
        for successes in values:
            pub_id = f"{len(cohorts) + 1:024x}"
            cohorts.append((pub_id, group))
            metadata[pub_id] = {"topic": label, "cover": label, "headline": label,
                                "clicks": successes, "eligibleImpressions": 10,
                                "completions": successes, "starts": 10}
    book = make_workbook(cohorts)
    report = import_report(book, "science", CHANNEL_ID, period_days=30)
    assert not any(report["dzen_platform"]["total_minus_publication_sum"].values())
    return book, {"verified": True, "channel": "science", "snapshot_id": report["snapshot_id"],
                  "publications": metadata}


class EditorialOutcomeCoverageTests(unittest.TestCase):
    def run_cli(self, book, metadata, *, channel_id=CHANNEL_ID, day_count=30, failure=None):
        with tempfile.TemporaryDirectory() as dir_name:
            root = Path(dir_name)
            workbook, manifest = root / "report.xlsx", root / "metadata.json"
            workbook.write_bytes(book)
            manifest.write_text(json.dumps(metadata), encoding="utf-8")
            out = subprocess.run(
                [sys.executable, "-B", "-m", "src.zen_editorial_outcomes", str(workbook), str(manifest),
                 "--channel-id", channel_id, "--days", str(day_count)],
                cwd=ROOT, capture_output=True, text=True, timeout=15, check=False,
            )
        if failure is not None:
            self.assertNotEqual(out.returncode, 0)
            self.assertEqual(out.stdout, "")
            self.assertIn(failure, out.stderr)
            return
        self.assertEqual(out.returncode, 0, out.stderr)
        result = json.loads(out.stdout)
        self.assertIs(result["publicationAuthorized"], False)
        self.assertIs(result["productionModified"], False)
        return result

    def test_partial_report_keeps_descriptive_data_but_cannot_reverse_the_recommendation(self):
        # Across all 20 publications A=40%, B=60%. Omitting half the report
        # makes the remaining groups look like A=80%, B=40% (still 5 each).
        book, meta = sample(([8] * 5 + [0] * 5, [4] * 5 + [8] * 5))
        full = self.run_cli(book, meta)
        self.assertEqual(
            {r["dimension"]: r["candidateForExperiment"] for r in full["experiments"]},
            {"topic": "synthetic-1", "hour": "9", "cover": "synthetic-1", "headline": "synthetic-1"},
        )
        topics = [r for r in full["groups"] if r["dimension"] == "topic"]
        self.assertEqual([r["completionRate"] for r in topics], [.4, .6])
        self.assertEqual([r["opensPerImpression"] for r in topics], [.2, .2])
        identifiers = list(meta["publications"])
        for remove in (identifiers[5:10] + identifiers[15:20], [identifiers[0]]):
            with self.subTest(missing=len(remove)):
                clipped = dict(meta, publications={
                    k: v for k, v in meta["publications"].items() if k not in remove
                })
                partial = self.run_cli(book, clipped)
                self.assertEqual(partial["experiments"], [])
                descriptions = [g for g in partial["groups"] if g["dimension"] == "topic"]
                self.assertEqual(sum(r["publications"] for r in descriptions), 20 - len(remove))
                self.assertEqual(len(descriptions), 2)
                if len(remove) == 10:
                    self.assertEqual([r["completionRate"] for r in descriptions], [.8, .4])
                    self.assertEqual([r["opensPerImpression"] for r in descriptions], [.2, .2])

    def test_optional_labels_do_not_discard_publications_from_that_comparison_only(self):
        book, meta = sample(([2] * 5, [6] * 5, [8] * 5))
        for row in meta["publications"].values():
            if row["topic"] == "synthetic-2":
                del row["cover"]
                del row["headline"]
        report = self.run_cli(book, meta)
        self.assertEqual(
            {r["dimension"]: r["candidateForExperiment"] for r in report["experiments"]},
            {"topic": "synthetic-2", "hour": "10"},
        )
        covers = [r for r in report["groups"] if r["dimension"] == "cover"]
        self.assertEqual(len(covers), 2)
        self.assertEqual([r["ctr"] for r in covers], [.2, .6])

    def test_unavailable_rate_in_a_comparable_group_cannot_create_a_winner(self):
        for reason in ("counts missing", "no eligible impressions"):
            with self.subTest(reason=reason):
                book, meta = sample(([2] * 5, [6] * 5, [8] * 5))
                for row in meta["publications"].values():
                    if row["topic"] == "synthetic-2":
                        if reason == "counts missing":
                            del row["clicks"]
                            del row["eligibleImpressions"]
                        else:
                            row.update(clicks=0, eligibleImpressions=0)
                report = self.run_cli(book, meta)
                self.assertEqual(
                    {r["dimension"]: r["candidateForExperiment"] for r in report["experiments"]},
                    {"topic": "synthetic-2", "hour": "10"},
                )
                covers = [r for r in report["groups"] if r["dimension"] == "cover"]
                self.assertEqual([r["ctr"] for r in covers], [.2, .6, None])

    def test_known_small_group_is_not_eligible_but_does_not_hide_report_coverage(self):
        book, meta = sample(([2] * 5, [6] * 5, [9] * 4))
        report = self.run_cli(book, meta)
        self.assertEqual(
            {r["dimension"]: r["candidateForExperiment"] for r in report["experiments"]},
            {"topic": "synthetic-1", "hour": "9", "cover": "synthetic-1", "headline": "synthetic-1"},
        )
        self.assertEqual(len(report["groups"]), 12)

    def test_metadata_snapshot_and_channel_still_have_to_match(self):
        book, meta = sample(([2] * 5, [6] * 5))
        self.run_cli(book, dict(meta, snapshot_id="f" * 64), failure="unverified_outcome_binding")
        self.run_cli(book, dict(meta, verified=False), failure="unverified_outcome_binding")
        self.run_cli(book, meta, channel_id="c" * 24, failure="channel_binding_mismatch")
        self.run_cli(book, meta, day_count=1, failure="unexpected_report_period")
        self.run_cli(fixture(all_only=True, start="2026-11-01", end="2026-11-30"),
                     meta, failure="missing_sheet")


if __name__ == "__main__":
    unittest.main()
