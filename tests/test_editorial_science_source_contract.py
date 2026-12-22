"""Offline synthetic coverage and the real stage boundary; no HTTP/model calls."""
import unittest
from unittest.mock import Mock, patch

from src import editorial_science_source_contract as c
from src.editorial_review import fact_evidence, source_context, WRITER_EXCERPT
from src.editorial_length import length_policy
from src.editorial_memory import json_bytes
from src.editorial_zen_core import CoreBlocked


def row(url, text):
    return {"url": url, "text": text, "status": "accessible"}


def profile():
    prefix = "A page furniture sentence. " * 120
    return [
        row(c.MARS, prefix + "Iron minerals in the Martian dirt oxidize. "
            "With a radius of 2,106 miles (3,390 kilometers), Mars is about half the size of Earth. "
            "From an average distance of 142 million miles, it orbits the Sun. "
            "A year on Mars lasts 669.6 sols. End."),
        row(c.SEASONS, prefix + "A very similar axial tilt produces seasons. "
            "Northern spring is 194 sols and northern fall is about 142 sols. "
            "The thin atmosphere traps very little heat."),
        row(c.CLOCK, prefix + "A Mars solar day has a period of 24 hours 39 minutes. "
            "Because of orbital eccentricity seasons have unequal lengths. "
            "The Mars tropical year is 668.5921 sol."),
    ]


def audited(claim, quote, source="S1"):
    return {"claims": [{"claim": claim, "source": source, "quote": quote, "verdict": "supported"}]}


class ScienceContractTest(unittest.TestCase):
    def test_select_whole_late_passages_without_mutating_sources(self):
        full = profile()
        historical = source_context(full)
        self.assertNotIn("194 sols", historical)
        views = c.views(full)
        for i, token in enumerate(("minerals", "194 sols", "668.5921")):
            self.assertIn(token, views[i]["text"])
            self.assertLessEqual(len(views[i]["text"]), WRITER_EXCERPT)
            self.assertTrue(all(x in full[i]["text"] for x in views[i]["text"].split("\n[…]\n")))
        self.assertNotIn("669.6", source_context(views))
        self.assertIn("669.6", full[0]["text"])
        self.assertEqual(source_context(views), source_context(c.views(full)))

    def test_drift_missing_long_or_question_only_blocks_before_draft(self):
        for replacement in ("", "Northern spring is how long?",
                            "Northern fall is 194 sols and northern spring is 142 sols.",
                            "Northern spring is not 194 sols and northern fall is about 142 sols.",
                            "Northern spring is " + "x" * WRITER_EXCERPT + "."):
            docs = profile()
            docs[1]["text"] = docs[1]["text"].replace(
                "Northern spring is 194 sols and northern fall is about 142 sols.", replacement)
            with self.subTest(replacement=replacement[:40]), self.assertRaisesRegex(CoreBlocked, "source_context"):
                c.views(docs)
        unavailable = profile()
        unavailable[1] = {"url": c.SEASONS, "status": "unavailable"}
        with self.assertRaisesRegex(CoreBlocked, "missing"):
            c.views(unavailable)
        with self.assertRaisesRegex(CoreBlocked, "scope"):
            c.views(profile()[::-1])

    def test_only_exact_profile_substituted_and_legacy_rows_untouched(self):
        old = {"title":"fixture", "sources":[c.MARS, "https://science.nasa.gov/earth/facts/"]}
        self.assertEqual(c.bind_sources(old)["sources"], [c.MARS, c.SEASONS, c.CLOCK])
        self.assertNotIn(c.CLOCK, old["sources"])
        other = dict(old, sources=old["sources"][::-1])
        self.assertIs(c.bind_sources(other), other)

    def test_grouped_literal_verified_only_in_same_dimension_and_source(self):
        claim = "Радиус Марса составляет 3390 километров"
        quote = "With a radius of 2,106 miles (3,390 kilometers), Mars is about half the size of Earth."
        with self.subTest(valid=True):
            ds = [row(c.MARS, quote)]
            self.assertTrue(fact_evidence(claim, audited(claim, quote), ds)[1])
            verified, issues = c.fact_review(fact_evidence, claim + ".", audited(claim, quote), ds)
            self.assertEqual(issues, [])
            self.assertEqual(verified, [{"claim": claim, "source": c.MARS, "quote": quote}])
        for doc, cited in ((quote.replace("2,106","4,700"), quote.replace("2,106","4,700")),
                           (quote.replace("kilometers","meters"),quote.replace("kilometers","meters")),
                           (quote.replace("3,390","−3,390"),quote.replace("3,390","−3,390")),
                           (quote.replace("3,390","3.390"),quote.replace("3,390","3.390")),
                           (quote.replace("), Mars", "), Earth"),quote.replace("), Mars", "), Earth")),
                           (quote.replace("of Earth.", "of Earth?"),quote[:-1]),
                           ("It is incorrect that " + quote, quote),
                           ("Another measurement gives 3390 kilometers. " + quote, quote.replace("3,390","3,391"))):
            with self.subTest(doc=doc):
                self.assertIn("unsupported_claim: " + claim,
                              c.fact_review(fact_evidence,claim,audited(claim,cited),[row(c.MARS,doc)])[1])
        for changed in ("Радиус Марса составляет 3391 километров",
                        "Радиус Марса составляет 3390 километров, а диаметр равен 999999 километров"):
            self.assertTrue(c.fact_review(fact_evidence,changed,audited(claim,quote),[row(c.MARS,quote)])[1])
        self.assertTrue(c.fact_review(fact_evidence,claim,audited(claim,quote),
                                     [row(c.SEASONS,quote)])[1])

    def test_no_rounding_unknown_sol_units_or_freshening_paid_history(self):
        claim = "Солнечный свет проходит путь за 8,35 минуты"
        doc = row(c.CLOCK, "One Way Light Time to Sun 8.350022 minutes.")
        values = (claim, audited(claim,doc["text"]), [doc])
        self.assertEqual(c.fact_review(fact_evidence,*values), fact_evidence(*values))
        cp = Mock(next_stage="plan")
        saved = {"requests/plan-length-retry.generation.json":b"old"}
        cp.read.side_effect = saved.get
        cp.save.side_effect = saved.__setitem__
        with length_policy("v3"):
            self.assertFalse(c.pinned(cp,"science",create=True))
            self.assertFalse(c.pinned(cp,"cinema",create=True))
            cp.save.assert_not_called()
            saved.clear()
            self.assertTrue(c.pinned(cp,"science",create=True))
            cp.save.assert_called_once()
            saved[c.KEY] = b"wrong"
            with self.assertRaisesRegex(CoreBlocked, "invalid"):
                c.pinned(cp,"science")
            del saved[c.KEY]
            saved["inputs/history.json"] = json_bytes({"scienceEvidencePolicy":1})
            with self.assertRaisesRegex(CoreBlocked, "missing"):
                c.pinned(cp,"science")
