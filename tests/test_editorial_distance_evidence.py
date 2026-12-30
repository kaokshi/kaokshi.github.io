"""Versioned whole-unit evidence on typed, synthetic measurements."""
from unittest import TestCase

from src.editorial_review import (
    CURRENT_FACT_CHECKER, LEGACY_FACT_CHECKERS, fact_evidence, fact_evidence_for_version,
    preview_distance_evidence_v10,
)
from src.editorial_routerai_two_articles import correction_fact_checkers
from src.editorial_zen_core import CoreBlocked


def document(text, *, status="accessible"):
    return {"text": text, "status": status, "url": "https://example.org/synthetic-measurements"}


def audit(claim, quote):
    return {"claims": [{"claim": claim, "source": "S1", "quote": quote, "verdict": "supported"}]}


class DistanceEvidenceTest(TestCase):
    def assert_supported(self, claim, quote):
        verified, issues = preview_distance_evidence_v10(claim, audit(claim, quote), [document(quote)])
        self.assertEqual(issues, [])
        self.assertEqual(len(verified), 1)

    def test_exact_conversions_keep_direction_sign_and_precision(self):
        for claim, quote in (
            ("Перепад превышал 0,015 километра", "The difference was over 15 meters."),
            ("В журнал внесли ровно 15 метров", "The record shows exactly 0.015 km."),
            ("На фото объект длиной 1,5 км", "The object extends for 1\u202f500 metres."),
            ("Станция на отметке −15 метров", "Station elevation: −0.015 kilometres."),
            ("В журнал внесли отметки 0,015–0,020 км", "The markers span 15–20 metres."),
            ("В отчёте указана высота 15 метров", "The report lists the measured height as 15 m."),
            ("Ожидание заняло 15 минут", "The observed delay was 15 mins."),
        ):
            with self.subTest(claim=claim, quote=quote):
                self.assert_supported(claim, quote)

    def test_wrong_units_numbers_signs_or_dimensions_do_not_match(self):
        for claim, quote in (
            ("Перепад превысил 15 км", "The difference was over 15 meters."),
            ("Перепад превысил 16 м", "The difference was over 15 metres."),
            ("Перепад превысил 15 м", "The difference was over 15 kilometers."),
            ("Перепад превысил 15 м", "The recorded interval lasted 15 minutes."),
            ("Ожидание заняло 15 минут", "The marking is at 15 m."),
            ("Ожидание заняло 15 мин", "Длина берега 15 метров."),
            ("Станция на отметке −15 м", "Station elevation: 0.015 kilometres."),
            ("Перепад превысил 0,01500000000000000000001 км", "The difference was over 15 meters."),
            ("Перепад превысил 1 метр", "The difference was over 1,000 m."),
            ("Перепад превысил 15 метров", "The equipment ran for 1h 15m."),
        ):
            with self.subTest(claim=claim, quote=quote):
                verdict = audit(claim, quote)
                first, issues = preview_distance_evidence_v10(claim, verdict, [document(quote)])
                self.assertEqual(first, [])
                self.assertIn("unsupported_claim: " + claim, issues)

    def test_another_reading_cannot_override_the_exact_citation(self):
        claim = "Уровень поднялся на 15 километров"
        exact = "The maximum change in local water height was 15 meters."
        page = document(exact + " The nearby road has a length of 15 kilometers.")
        altered = exact.replace("meters", "kilometers")
        for quote in (exact, altered, [exact, "The nearby road"], [altered, "a length"]):
            with self.subTest(quote=quote):
                self.assertEqual(preview_distance_evidence_v10(claim, audit(claim, quote), [page]),
                                 ([], ["unsupported_claim: " + claim]))

    def test_speed_area_or_prefix_never_stand_for_length(self):
        claim = "Расстояние составило 15 метров"
        for compound in ("15 m/s", "15 m per second", "15 м / с", "15 m²", "15 m^2", "15 min"):
            quote = "The recorded value was " + compound
            page = document(quote + ". An unrelated measurement shows 15 m.")
            with self.subTest(compound=compound):
                for candidate in (quote, "The recorded value was 15 m"):
                    self.assertFalse(preview_distance_evidence_v10(claim, audit(claim, candidate), [page])[0])

    def test_omitted_and_shortened_measurements_still_need_typed_support(self):
        heading = "Проверку проводила независимая станция."
        sentence = "Перепад воды составил 15 км."
        excerpt = "The approximate difference was 15 meters."
        page = document(heading + " " + excerpt)
        for auto in (audit(heading, heading), audit("Перепад воды составил 15", excerpt)):
            self.assertEqual(preview_distance_evidence_v10(heading + " " + sentence, auto, [page])[1],
                             ["unsupported_measurement_unit: " + sentence])
        # Do not let an omitted scale match a different available source when
        # the auditor cited a direct and conflicting measurement.
        same_number = document("An unrelated ridge extends for 15 km.")
        self.assertEqual(preview_distance_evidence_v10(heading + " " + sentence,
                                      audit("Перепад воды составил 15", excerpt), [page, same_number])[1],
                         ["unsupported_measurement_unit: " + sentence])
        self.assertEqual(preview_distance_evidence_v10(heading + " " + sentence, audit(heading, heading),
                                       [page, {**same_number, "status": "unavailable"}])[1],
                         ["unsupported_measurement_unit: " + sentence])

    def test_conversion_will_not_validate_an_unrelated_identical_numeral(self):
        claim = "Расстояние 0,015 км; влажность 0,015%"
        reference = "The observed distance is 15 meters."
        _, issues = preview_distance_evidence_v10(claim, audit(claim, reference), [document(reference)])
        self.assertIn("unsupported_numeric_claim: " + claim, issues)

    def test_bare_measurement_does_not_weaken_short_citation_rules(self):
        claim = "Высота волны составила 15 метров"
        quote = "15 m"
        # The source contains a distance, but not the asserted wave height.
        source = {**document("A ladder extends for 15 m."),
                  "url": "https://oceanservice.noaa.gov/synthetic"}
        self.assertEqual(preview_distance_evidence_v10(claim, audit(claim, quote), [source]),
                         ([], ["unsupported_claim: " + claim]))

    def test_english_multi_group_length_is_one_whole_measurement(self):
        self.assert_supported("Датчик зафиксировал 17 203 426 метров",
                              "The sensor recorded 17,203,426 meters.")
        self.assert_supported("Датчик зафиксировал −17203426500 м",
                              "The sensor recorded −17,203,426.5 kilometers.")
        quote = "The measured distance was 17,203,426 kilometers."
        # A shorter excerpt that starts just after a comma is still a substring
        # of the page. It does not contain the full typed measurement.
        for citation in (quote, "426 kilometers.", "203,426 kilometers."):
            claim = "Датчик зафиксировал 426 километров"
            self.assertFalse(preview_distance_evidence_v10(claim, audit(claim, citation), [document(quote)])[0])

    def test_punctuated_or_ambiguous_suffix_does_not_supply_a_length(self):
        for literal in ("17,20,426 meters", "1,23,426 meters", "17.203.426 meters",
                        "17,203,426 м", "2,,426 meters", ".426 meters", "17,203,426 m/s",
                        "1,426 meters", "01,203,426 meters", "17,203,426.5.426 meters"):
            quote = "The measured value was " + literal
            with self.subTest(literal=literal):
                for n in ("426", "17203426"):
                    claim = "Датчик зафиксировал " + n + " метров"
                    self.assertFalse(preview_distance_evidence_v10(claim, audit(claim, quote), [document(quote)])[0])

    def test_paid_checker_v9_retains_the_original_findings(self):
        claim = "Перепад превысил 15 километров"
        quote = "The recorded tidal range exceeded 15 meters."
        args = claim, audit(claim, quote), [document(quote)]
        historical = ([{"claim": claim, "source": args[2][0]["url"], "quote": quote}], [])
        self.assertEqual(fact_evidence_for_version("v9", *args), historical)
        self.assertEqual(fact_evidence(*args), historical)
        self.assertIn("unsupported_claim: " + claim, preview_distance_evidence_v10(*args)[1])
        self.assertEqual(CURRENT_FACT_CHECKER, "v9")
        self.assertEqual(correction_fact_checkers(None, paid=True), LEGACY_FACT_CHECKERS)
        self.assertEqual(correction_fact_checkers(b'{"version":"v9"}', paid=True), ("v9",))
        self.assertEqual(correction_fact_checkers(None, paid=False), ("v9",))
        with self.assertRaisesRegex(ValueError, "fact_checker_version_unknown"):
            fact_evidence_for_version("v10", *args)
        for paid in (True, False):
            with self.assertRaisesRegex(CoreBlocked, "correction_fact_checker_invalid"):
                correction_fact_checkers(b'{"version":"v10"}', paid=paid)
