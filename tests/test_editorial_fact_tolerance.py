"""Synthetic fixtures only: fact matching tolerates translated or stitched quotes
but still rejects names and numbers that no source contains."""
import unittest

from src.editorial_review import claim_anchored, fact_evidence, fact_evidence_for_version, quote_found

RECORD = {"url": "https://example.org/card", "status": "accessible",
          "text": "Фильм: Синтетический пример\nДаты первого показа (годы в карточке): 2031\n"
                  "Режиссёры: Иван Тестовый\nАктёры: Мария Пробная"}


def audit(claim, quote):
    return {"claims": [{"claim": claim, "source": "S1", "quote": quote, "verdict": "supported"}]}


class FactToleranceTest(unittest.TestCase):
    def test_translated_quote_is_accepted_when_names_and_numbers_are_sourced(self):
        claim = "В карточке указаны 2031 год, режиссёр Иван Тестовый и актриса Мария Пробная"
        verified, issues = fact_evidence("Текст. " + claim + ".", audit(claim, "Dates of first show: 2031, director"), [RECORD])
        self.assertEqual(issues, [])
        self.assertEqual(len(verified), 1)

    def test_invented_name_or_number_is_still_rejected(self):
        for claim in ("В карточке указан режиссёр Пётр Выдуманный", "Фильм вышел в 2029 году у режиссёра Иван Тестовый"):
            with self.subTest(claim=claim):
                _, issues = fact_evidence("Текст. " + claim + ".", audit(claim, "Something not in the source at all"), [RECORD])
                self.assertTrue(any(i.startswith("unsupported_claim") for i in issues))

    def test_numbers_present_in_sources_are_not_flagged(self):
        claim = "Режиссёр — Иван Тестовый"
        text = "Синтетический пример вышел в 2031 году. " + claim + "."
        _, issues = fact_evidence(text, audit(claim, "Режиссёры: Иван Тестовый"), [RECORD])
        self.assertEqual(issues, [])
        _, issues = fact_evidence(text.replace("2031", "2035"), audit(claim, "Режиссёры: Иван Тестовый"), [RECORD])
        self.assertTrue(any(i.startswith("unsupported_numeric_claim") for i in issues))

    def test_a_fact_must_match_the_cited_source_without_changing_paid_replay(self):
        claim = "Фильм вышел в 2031 году"
        verdict = audit(claim, "Dates of first show: 2031, director")
        for first in ({"url": "https://example.org/missing", "status": "unavailable"},
                      {**RECORD, "text": "Other title. Release 2034."}):
            self.assertTrue(fact_evidence_for_version("v2", claim, verdict, [first, RECORD])[0])
            self.assertFalse(fact_evidence(claim, verdict, [first, RECORD])[0])
        self.assertFalse(fact_evidence(claim, audit(claim, "." * 24), [RECORD])[0])
        self.assertFalse(quote_found("year: 2031", "year: 20310"))
        self.assertFalse(quote_found("...", "Some record"))

    def test_missing_or_unusable_cited_location_is_a_finding_not_an_exception(self):
        claim = "Фильм вышел в 2031 году"
        verdict = audit(claim, "Dates of first show: 2031, director")
        for record in ({k: v for k, v in RECORD.items() if k != "url"},
                       {**RECORD, "url": "http://example.org"},
                       {**RECORD, "url": "https://user@example.org/path"},
                       {**RECORD, "url": "https://example.org:8080/path"},
                       {**RECORD, "url": "https://example.org unsafe"},
                       {**RECORD, "url": ["malformed"]},
                       {**RECORD, "text": None}):
            verified, issues = fact_evidence(claim, verdict, [record])
            self.assertEqual(verified, [])
            self.assertIn("unsupported_claim: " + claim, issues)
            self.assertTrue(any(i.startswith("unsupported_numeric_claim") for i in issues))

    def test_helpers(self):
        self.assertTrue(quote_found("Режиссёры: Иван Тестовый", RECORD["text"]))
        self.assertFalse(quote_found("Режиссёры: Иван Другой Человек Совсем", RECORD["text"]))
        self.assertFalse(claim_anchored("без имён и чисел", RECORD["text"]))


    def test_short_rating_matches_full_claim_and_authoritative_field(self):
        record = {"url": "https://www.20thcenturystudios.com/movies/synthetic",
                  "status": "accessible", "text": "Synthetic record. Rated: PG-13 Runtime: 2h 25min"}
        claim = "с рейтингом PG-13"
        for quote in ("Rated: PG-13", ["Rated: PG-13"], "Rated: PG-13 "):
            with self.subTest(quote=quote):
                verified, issues = fact_evidence(claim, audit(claim, quote), [record])
                self.assertEqual(len(verified), 1)
                self.assertEqual(issues, [])
        self.assertTrue(fact_evidence_for_version("v1", claim, audit(claim, "Rated: PG-13"), [record])[1])

    def test_short_quote_cannot_use_heuristics_or_other_sources(self):
        record = {"url": "https://www.20thcenturystudios.com/movies/synthetic",
                  "status": "accessible", "text": "Synthetic record. Rated: PG-13 Runtime: 2h 25min"}
        for claim, quote, evidence in (
                ("с рейтингом PG-13", "PG-13", record),
                ("с рейтингом PG-13", "Rated: PG-13", {**record, "text": "Synthetic PG-13 example only."}),
                ("с рейтингом PG-13", "Rated: PG-13", {**record, "url": "https://20thcenturystudios.com.example.org"}),
                ("с рейтингом PG-13", "Rated: PG-13", {**record, "text": "Rated: PG-130"}),
                ("с рейтингом PG-13", "Rated: PG-13", {**record, "text": "Not Rated: PG-13"}),
                ("с рейтингом NC-17", "Rated: PG-13", record),
                ("другой факт 13", "Rated: PG-13", record)):
            with self.subTest(claim=claim, quote=quote, evidence=evidence):
                verified, issues = fact_evidence(claim, audit(claim, quote), [evidence, record])
                self.assertEqual(verified, [])
                self.assertIn("unsupported_claim: " + claim, issues)

    def test_exact_short_source_statement_is_generic(self):
        statement = "Water is solid."
        record = {"url": "https://www.usgs.gov/synthetic", "status": "accessible",
                  "text": "Synthetic example. " + statement + " Here ends the record."}
        self.assertEqual(fact_evidence(statement, audit(statement, statement), [record])[1], [])
        record["text"] = "Synthetic example. The claim that " + statement + " is false."
        self.assertTrue(fact_evidence(statement, audit(statement, statement), [record])[1])


if __name__ == "__main__":
    unittest.main()


class OwnerReleaseTest(unittest.TestCase):
    def test_release_request_is_parsed_strictly(self):
        import sys
        sys.path.insert(0, "telegram-control")
        from production_runner import owner_releases
        from src.editorial_zen_core import CoreBlocked
        self.assertEqual(owner_releases(None, "", "agent:x"), [])
        for bad in ("cinema/1:visual_plan", "music/1:plan:x", "cinema/1:plan:Bad-Reason"):
            with self.subTest(bad=bad), self.assertRaises(CoreBlocked):
                owner_releases(None, bad, "agent:x")
        with self.assertRaisesRegex(CoreBlocked, "release_requires_pilot_job"):
            owner_releases(None, "cinema/1:visual_plan:qwen_text_or_source_qa_failed", "")


class PilotOneRunTest(unittest.TestCase):
    def test_pilot_cycle_takes_one_stage_of_every_article(self):
        import sys
        sys.path.insert(0, "telegram-control")
        import production_runner as runner
        self.assertEqual((runner.PILOT_PER_CYCLE, runner.PILOT_MINUTES, runner.PILOT_AUTO_PASSES), (6, 150, 40))
        import inspect
        self.assertEqual(inspect.signature(runner.dispatch_cycle).parameters["per_cycle"].default, 2)
        self.assertEqual(inspect.signature(runner.dispatch_passes).parameters["minutes"].default, 25)


class ParallelLaneLedgerTest(unittest.TestCase):
    """Owner decision 2026-11-29: an unknown charge stops only its own channel."""
    def test_unsettled_request_blocks_only_its_channel(self):
        from src.editorial_zen_core import Core, CoreBlocked
        core = Core(":memory:")
        self.addCleanup(core.db.close)
        core.submit({"id": "lanes", "plan": {"items": [{"channel": c, "count": 1} for c in ("cinema", "legends", "science")],
                                             "day": None, "instructions": ""}})
        core.reserve_call("lanes/legends/1/plan", "lanes/legends/1", "plan", "new_article", 2)
        self.assertTrue(core.unsettled_in("legends"))
        self.assertFalse(core.unsettled_in("cinema"))
        core.reserve_call("lanes/cinema/1/plan", "lanes/cinema/1", "plan", "new_article", 2)
        with self.assertRaisesRegex(CoreBlocked, "unsettled_request"):
            core.reserve_call("lanes/legends/1/plan-2", "lanes/legends/1", "plan", "new_article", 2)
        self.assertTrue(core.budget(core.day())["unsettledRequest"])
