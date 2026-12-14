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

    def test_rating_authority_and_exact_code_are_required_for_every_quote_shape(self):
        field = "Rated: PG-13"
        page = "Synthetic record. Rated: PG-13 Runtime: 2h 25min"
        source = {"url": "https://www.20thcenturystudios.com/movies/synthetic",
                  "status": "accessible", "text": page}
        good = "с рейтингом PG-13"
        for quote in (field, [field], page, [page], [field, "Runtime: 2h 25min"]):
            with self.subTest(quote=quote):
                verified, issues = fact_evidence(good, audit(good, quote), [source])
                self.assertEqual(issues, [])
                self.assertEqual(verified, [{"claim": good, "source": source["url"],
                                             "quote": " … ".join(quote) if isinstance(quote, list) else quote}])
                for claim, record in (("с рейтингом R", source), ("с рейтингом PG", source),
                                      (good, {**source, "url": "https://example.invalid/review"}),
                                      (good, {**source, "url": "https://usgs.gov/fixture"}),
                                      (good, {**source, "text": page.replace("Rated:", "Not Rated:")}),
                                      (good, {**source, "text": page.replace("PG-13", "PG-130")})):
                    verified, issues = fact_evidence(claim, audit(claim, quote), [record, source])
                    self.assertEqual(verified, [])
                    self.assertIn("unsupported_claim: " + claim, issues)

    def test_rating_code_must_be_in_the_citation_not_just_elsewhere_on_the_page(self):
        claim = "с рейтингом PG-13"
        source = {"url": "https://www.paramount.com/fixture", "status": "accessible",
                  "text": "Release details: 13 days. Rated: PG-13 Runtime: 2h 25min"}
        for quote in ("Release details: 13 days.", ["Release details: 13 days."],
                      ["Rated: PG-13", "Rating: NC-17"], "Not Rated: PG-13 Runtime: 2h 25min"):
            with self.subTest(quote=quote):
                self.assertFalse(fact_evidence(claim, audit(claim, quote), [source])[0])

    def test_v3_paid_replay_keeps_its_historical_field_verdict_and_report(self):
        claim, quote = "с рейтингом R", "Rated: PG-13"
        record = {"url": "https://www.paramount.com/fixture", "status": "accessible",
                  "text": "Synthetic record. Rated: PG-13 Runtime: 2h 25min"}
        verdict = audit(claim, [quote])
        self.assertEqual(fact_evidence_for_version("v3", claim, verdict, [record]),
                         ([{"claim": claim, "source": record["url"], "quote": quote}], []))
        self.assertEqual(fact_evidence(claim, verdict, [record]), ([], ["unsupported_claim: " + claim]))

    def test_single_short_excerpt_array_cannot_bypass_statement_boundaries(self):
        claim = "Water is solid."
        record = {"url": "https://www.usgs.gov/synthetic", "status": "accessible",
                  "text": "Synthetic example. The claim that " + claim + " is false."}
        for quote in (claim, [claim]):
            self.assertFalse(fact_evidence(claim, audit(claim, quote), [record])[0])
            self.assertTrue(fact_evidence(claim, audit(claim, quote), [{**record, "text": claim}])[0])

    def test_decimal_signs_must_agree_in_claim_citation_and_source(self):
        for claimed, source, supported in (
                ("−5,8", "5.8", False), ("5,8", "-5.8", False), ("минус 5,8", "5.8", False),
                ("-5,8", "− 5.8", True), ("минус 5,8", "minus 5.8", True), ("+5,8", "5.8", True)):
            with self.subTest(claimed=claimed, source=source):
                claim = "Температура воды " + claimed + " °C"
                quote = "Температура воды " + source + " °C"
                record = {"url": "https://www.usgs.gov/fixture", "status": "accessible", "text": quote + "."}
                verified, issues = fact_evidence(claim, audit(claim, quote), [record])
                self.assertEqual(bool(verified), supported)
                self.assertEqual(not issues, supported)
                if not supported:
                    self.assertIn("unsupported_claim: " + claim, issues)
                    self.assertIn("unsupported_numeric_claim: " + claim, issues)
                    self.assertTrue(fact_evidence_for_version("v4", claim, audit(claim, quote), [record])[0])
                    self.assertFalse(quote_found(claim, quote))
                    self.assertFalse(claim_anchored(claim, quote))

    def test_other_temperature_or_percentage_elsewhere_is_not_the_cited_value(self):
        for first, second in (("20 °С", "12 °C"), ("20 градусов Цельсия", "12 degrees Celsius"),
                              ("20 °F", "12 degrees Fahrenheit"), ("20%", "12 процентов"),
                              ("20 процентов", "12 percent"), ("−20,5 °C", "−12.5 °C")):
            claim = "Контрольный показатель в первой точке " + first
            quote = "Контрольный показатель в первой точке " + second
            page = quote + ". Во второй точке зафиксировано " + first + "."
            record = {"url": "https://example.org/measure", "status": "accessible", "text": page}
            for excerpt in (quote, [quote], [quote, "Во второй точке"]):
                with self.subTest(claim=claim, excerpt=excerpt):
                    verdict = audit(claim, excerpt)
                    self.assertTrue(fact_evidence_for_version("v6", claim, verdict, [record])[0])
                    self.assertEqual(fact_evidence(claim, verdict, [record]), ([], ["unsupported_claim: " + claim]))
            self.assertEqual(fact_evidence(quote, audit(quote, quote), [record])[1], [])

    def test_the_same_number_cannot_change_its_explicit_unit_between_claim_quote_and_source(self):
        for left, right in (("35 °С", "35 °F"), ("35 °F", "35 °C"), ("35%", "35 °С"),
                            ("−12,5 °С", "−12.5 °F")):
            claim = "Первый показатель достиг " + left
            excerpt = "Контрольный показатель в первом помещении составил " + right
            page = excerpt + ". Другой показатель достиг " + left + "."
            for quote, text in ((excerpt, page), ([excerpt], page), (excerpt.replace(right, left), excerpt)):
                with self.subTest(claim=claim, quote=quote):
                    record = {"url": "https://example.org/fixture", "status": "accessible", "text": text}
                    args = claim, audit(claim, quote), [record]
                    self.assertTrue(fact_evidence_for_version("v7", *args)[0])
                    self.assertEqual(fact_evidence(*args), ([], ["unsupported_claim: " + claim]))

    def test_first_endpoint_keeps_the_cited_scale_despite_an_unrelated_reading(self):
        claim = "Температура достигла 15 °C"
        for scale, adjacent in (("°C", "15%"), ("°F", "15 °C")):
            excerpt = "Диапазон измерений составил 15–20 " + scale
            record = {"url": "https://example.org/fixture", "status": "accessible",
                      "text": excerpt + ". Второе значение: " + adjacent}
            verified, issues = fact_evidence(claim, audit(claim, excerpt), [record])
            self.assertEqual(bool(verified), scale == "°C")
            self.assertEqual(bool(issues), scale == "°F")

    def test_equivalent_scales_and_distinct_measurements_in_a_single_excerpt_are_preserved(self):
        for claim, excerpt in (("Температура достигла 35 °С", "The temperature reached 35 degrees Celsius"),
                               ("Температура достигла 35 °F", "Значение составило 35 градусов Фаренгейта"),
                               ("Влажность достигла 35%", "Влажность достигла 35 процентов при 35 °C"),
                               ("Температура достигла 35 °С", "Температура достигла 35 °C при влажности 35%"),
                               ("Температура достигла 35 °С", "Temperatures climbed to 95 °F (35 °C)"),
                               ("Температура достигла 95 °F", "Температура достигла 35 °C или 95 °F"),
                               ("Температура упала до −40 °С", "Temperature fell to −40 °F (−40 °C)")):
            record = {"url": "https://example.org/fixture", "status": "accessible", "text": excerpt}
            self.assertEqual(fact_evidence(claim, audit(claim, excerpt), [record])[1], [])

    def test_shared_unit_ranges_and_decimal_comma_are_preserved(self):
        for value, source in (("15 °С", "15–20 °C"), ("20 процентов", "15–20 percent"),
                              ("−20,5 °С", "−20.5 °C")):
            claim = "Показатель достигал " + value
            quote = "Контрольный показатель " + source
            record = {"url": "https://example.org/measure", "status": "accessible", "text": quote}
            self.assertEqual(fact_evidence(claim, audit(claim, quote), [record])[1], [])

    def test_omitted_measurements_and_claims_cut_before_the_scale_cannot_hide_a_conflict(self):
        anchor = "Проверку проводила группа инженеров."
        for claimed, documented in (("35 °C", "35 °F"), ("35%", "35 °С"),
                                    ("−12,5 °F", "−12.5 °C"), ("15 °F", "15–20 °C")):
            sentence = "Контрольный показатель достиг " + claimed + "."
            excerpt = "Окончательный показатель тестов " + documented + "."
            source = {**RECORD, "text": anchor + " " + excerpt}
            for shortened in (False, True):
                verdict = audit(anchor, anchor)
                if shortened:
                    partial = sentence.removesuffix(".").split(" °")[0].removesuffix("%")
                    verdict["claims"].extend(audit(partial, excerpt)["claims"])
                args = anchor + " " + sentence, verdict, [source]
                with self.subTest(claimed=claimed, shortened=shortened):
                    self.assertEqual(fact_evidence_for_version("v8", *args)[1], [])
                    self.assertEqual(fact_evidence(*args)[1], ["unsupported_measurement_unit: " + sentence])

    def test_distinct_units_do_not_cross_pages_or_use_unavailable_sources(self):
        anchor = "Проверку проводила группа инженеров."
        check = audit(anchor, anchor)
        for claimed, documented in (("35 °С", "95 °F (35 °C)"), ("−40 °C", "−40 °F (−40 °С)"),
                                    ("15 °C", "15–20 degrees Celsius"), ("35%", "35 процентов при 35 °C"),
                                    ("35 °C", "35 °F. В другом помещении: 35 °C.")):
            sentence = "Итог измерения: " + claimed
            args = anchor + " " + sentence, check
            first = {**RECORD, "text": anchor + " 15 °F, 35 °F, −40 °F"}
            second = {**RECORD, "url": "https://example.org/other", "text": documented}
            with self.subTest(claimed=claimed):
                self.assertEqual(fact_evidence(*args, [first, second])[1], [])
                for invalid in ({"status": "unavailable"}, {"url": "not-a-url"}):
                    self.assertEqual(fact_evidence(*args, [first, {**second, **invalid}])[1],
                                     ["unsupported_measurement_unit: " + sentence])
        # Do not apply a trailing unit to a different page's final number.
        first = {**RECORD, "text": anchor + " 15–"}
        second = {**RECORD, "url": "https://example.org/other", "text": "20 °F"}
        self.assertEqual(fact_evidence(anchor + " Температура: 15 °C", check, [first, second])[1], [])

    def test_opposite_sign_elsewhere_cannot_rescue_the_cited_excerpt(self):
        claim = "Температура воды −5,8 °C"
        quote = "Температура воды 5,8 °C"
        record = {"url": "https://www.usgs.gov/fixture", "status": "accessible",
                  "text": quote + ". Температура воздуха −5,8 °C."}
        for excerpt in (claim, quote, [claim]):
            self.assertIn("unsupported_claim: " + claim, fact_evidence(claim, audit(claim, excerpt), [record])[1])
        self.assertFalse(quote_found(claim, record["text"]))
        self.assertTrue(quote_found(quote, record["text"]))
        self.assertEqual(fact_evidence(quote, audit(quote, quote), [record])[1], [])
        heading = "Синтетическое контрольное наблюдение"
        record["text"] = heading + ". " + quote + "."
        _, issues = fact_evidence(heading + ". " + claim + ".", audit(heading, heading), [record])
        self.assertEqual(issues, ["unsupported_numeric_claim: " + claim + "."])

    def test_ordinary_hyphens_ranges_and_dates_are_not_negative_numbers(self):
        from src.editorial_review import numbers

        self.assertEqual(numbers("PG-13, COVID-19; 2024-2025; 2031–2032; 2019-10-12; - 7."),
                         {"13", "19", "2024", "2025", "2031", "2032", "2019", "10", "12", "7"})
        self.assertEqual(numbers("−0,5 °C; –2; -3.4; минус 8; MINUS 4; − 12; +10"),
                         {"-0.5", "-2", "-3.4", "-8", "-4", "-12", "10"})

    def test_private_recheck_does_not_count_changed_sign_or_partial_number_as_a_match(self):
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from src.editorial_memory import digest, json_bytes
        from src.editorial_private_review import recheck_sources

        quote = "Температура воды −5,8"
        url = "https://www.usgs.gov/fixture"
        source = {"url": url, "text": quote, "status": "accessible"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            item = root / "articles" / "fixture"
            for name in ("inputs", "delivery", "quality"):
                (item / name).mkdir(parents=True)
            (item / "inputs" / "sources.json").write_bytes(json_bytes([source]))
            (item / "fixture.md").write_text(quote, encoding="utf-8")
            (item / "delivery" / "manifest.json").write_bytes(json_bytes(
                {"article": "fixture", "text_sha256": digest(quote)}))
            qa = json_bytes({"text_sha256": digest(quote), "facts": {
                "status": "completed", "evidence": [{"quote": quote, "source": url}]}})
            (item / "quality" / (digest(qa) + ".json")).write_bytes(qa)
            for fresh, expected in (("Температура воды 5.8", "quote_requires_review"),
                                    ("Температура воды −5.81", "quote_requires_review"),
                                    ("Температура воды -5.8", "quote_normalized_match")):
                with self.subTest(fresh=fresh), patch("src.editorial_review.sources",
                                                      return_value=[{**source, "text": fresh}]) as read:
                    counts = recheck_sources(root)
                    self.assertEqual(counts[expected], 1)
                    read.assert_called_once()

    def test_structured_credit_needs_the_people_in_the_right_field_and_excerpt(self):
        director = "Режиссёры: Иван Тестовый"
        cast = "Актёры (не имена персонажей): Мария Пробная"
        record = {**RECORD, "text": director + "\n" + cast}
        for claim, quote in (("Режиссёр — Мария Пробная", director),
                             ("Режиссёры: Пётр Выдуманный", director),
                             ("Актёр — Иван Тестовый", cast),
                             ("Режиссёр — Иван Тестовый", cast),
                             ("Режиссёр — Мария Пробная", [director, cast]),
                             ("Актриса — Мария Пробная", ["Режиссёры: Мария Пробная"])):
            with self.subTest(claim=claim, quote=quote):
                row = audit(claim, quote)
                self.assertEqual(fact_evidence(claim, row, [record]), ([], ["unsupported_claim: " + claim]))
                self.assertTrue(fact_evidence_for_version("v5", claim, row, [record])[0])
        for claim, quote in (("Режиссёр — Иван Тестовый", director),
                             ("Режиссер: Иван Тестовый", [cast, director]),
                             ("Актриса — Мария Пробная", cast),
                             ("Актриса — Мария Пробная", "Cast: Мария Пробная")):
            with self.subTest(claim=claim, quote=quote):
                self.assertEqual(fact_evidence(claim, audit(claim, quote), [record])[1], [])

    def test_catalogue_credit_never_recombines_people_or_character_names(self):
        director = "Режиссёры: Пётр Тестовый, Иван Образцовый"
        cast = "Актёры (не имена персонажей): Иван Образцовый, Мария Пробная"
        characters = "Актёры и роли по отдельным утверждениям Wikidata P161/P453: Мария Пробная — Ева Пример"
        record = {**RECORD, "text": "\n".join([director, cast, characters])}
        for claim, quote, supported in (
                ("Режиссёр — Петр Образцовый", director, False),
                ("Режиссёры: Пётр Тестовый и Мария Пробная", [director, cast], False),
                ("Режиссёр — Иван Образцовый", cast, False),
                ("Режиссёр — Иван Образцовый", "Режиссёры: Пётр Тестовый", False),
                ("Режиссёр — Иван Образцов", director, False),
                ("Актриса — Ева Пример", characters, False),
                ("Режиссёр — Петр Тестовый", director, True),
                ("Режиссёры: Пётр Тестовый и Иван Образцовый", director, True),
                ("Режиссёр — Иван Образцовый", director, True),
                ("Актёр — Иван Образцовый", cast, True)):
            with self.subTest(claim=claim, quote=quote):
                verified, issues = fact_evidence(claim, audit(claim, quote), [record])
                self.assertEqual(bool(verified), supported)
                self.assertEqual(not issues, supported)

    def test_citing_a_bare_name_must_not_move_it_to_another_credit(self):
        person = "Иван Александрович Образцовый"
        record = {**RECORD, "text": "Режиссёры: " + person + "\nАктёры: Мария Пробная"}
        claim = "Режиссёр — " + person
        self.assertEqual(fact_evidence(claim, audit(claim, person), [record])[1], [])
        wrong = "Актёр — " + person
        self.assertFalse(fact_evidence(wrong, audit(wrong, person), [record])[0])
        self.assertFalse(fact_evidence(claim, audit(claim, [person, "Актёр — " + person]), [record])[0])

    def test_flattened_credit_keeps_initials_and_free_prose_outside_the_rule(self):
        record = {**RECORD, "text": "Film: Fixture Title. Release dates (years): 2031. "
                                    "Directors: J. J. Sample. Cast: Other Person."}
        for claim, quote, supported in (
                ("Director: J. J. Sample", "Directors: J. J. Sample.", True),
                ("Режиссёр — Other Person", "Directors: J. J. Sample.", False),
                ("Актёр — Other Person", record["text"], True),
                ("Актёр — J. J. Sample", [record["text"]], False),
                ("Режиссёр — other person", "Directors: J. J. Sample.", False)):
            with self.subTest(claim=claim):
                verified, _ = fact_evidence(claim, audit(claim, quote), [record])
                self.assertEqual(bool(verified), supported)
        prose = "В фильме Иван Тестовый впервые решил попробовать себя в режиссуре."
        claim = "Режиссёр — Иван Тестовый"
        self.assertEqual(fact_evidence(claim, audit(claim, prose), [{**record, "text": prose}])[1], [])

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
