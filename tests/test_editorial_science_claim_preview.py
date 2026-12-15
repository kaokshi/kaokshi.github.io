"""Small labelled synthetic matrix, including the actual non-executable QA entry."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from src import editorial_review as review
from src import editorial_science_draft_revision_review as route
from src.editorial_memory import digest
from src.editorial_routerai_receipts import decode_evidence
from src.editorial_science_claim_preview import PROFILE, preview_science_claims
from src.editorial_zen_core import CoreBlocked
from tests import test_editorial_science_draft_revision_review as fixture

RU = "Луна влияет на приливы."
EN = "The Moon's gravity drives ocean tides."
COAST = "The Moon's gravity drives ocean tides along the coast."
OTHER = "The shoreline and a funnel-shaped bay; shallow channels."


def document(text, **overrides):
    return {"text": text, "status": "accessible", "url": "https://example.org/synthetic-a", **overrides}


def audit(claim, quote, source="S1"):
    return {"issues": [], "claims": [{"claim": claim, "source": source, "quote": quote,
                                      "verdict": "supported"}]}


def preview(text, verdict, records):
    return preview_science_claims(text, verdict, visible_records=records, profile=PROFILE)


# Already-labeled simple assertions, both language directions, clean clause
# boundaries, currency of actual evidence, and a real contextual exception.
GOOD = (
    (RU, EN, EN),
    (RU, EN[:-1], EN),
    (RU, [EN], EN),
    (RU, "The Moon’s gravity drives ocean tides.", "The Moon’s gravity drives ocean tides."),
    ("Гравитация Луны вызывает морские приливы.", EN, EN),
    ("Притяжение Луны вызывает приливы.", EN, EN),
    ("Лунное притяжение воздействует на приливы.", EN, EN),  # reviewed synonym
    ("Лунная гравитация влияет на приливы.", EN, EN),
    ("Лунное тяготение порождает приливы.", EN, EN),
    ("Приливы вызваны гравитационным притяжением Луны.", EN, EN),
    ("Морские приливы обусловлены притяжением Луны.", EN, EN),
    ("Приливы возникают из-за притяжения Луны.", EN, EN),
    ("Луна влияет на приливы у берегов.", COAST, COAST),
    ("Луна влияет на приливы на Земле.", "The Moon's gravity affects ocean tides on Earth.",
     "The Moon's gravity affects ocean tides on Earth."),
    ("Луна влияет на приливы в океане.", "The Moon’s gravity affects tides in the ocean.",
     "The Moon’s gravity affects tides in the ocean."),
    (RU, "Tides are caused by the gravitational pull of the moon and the sun.",
     "Tides are caused by the gravitational pull of the moon and the sun."),
    (RU, "Tides are driven by the gravitational pull of the Moon.",
     "Tides are driven by the gravitational pull of the Moon."),
    (RU, EN, "What causes tides? " + EN),
    (RU, EN, "Wind alone is not the cause. " + EN + " What else affects the coast?"),
    (RU, EN[:1].lower() + EN[1:], "Contrary to a popular myth about wind, " + EN[:1].lower() + EN[1:]),
    (RU, EN[:1].lower() + EN[1:], "It is not the wind but " + EN[:1].lower() + EN[1:]),
    (RU, EN[:-1], EN[:-1] + ", not the wind."),
    (RU, EN, "Independent result. " + EN + " " + EN),
    (RU, "The Moon’s gravity drives ocean tides.", "Heading. The Moon’s gravity drives   ocean tides."),
)

# Known positives deliberately outside the admitted subset. The hold is
# measured here, not claimed to be a correct statement of falsity.
HOLDOUT = (
    ("Луна вызывает приливное движение воды.", EN, EN),
    (RU, "Ocean tides rise and fall in response to lunar gravity.",
     "Ocean tides rise and fall in response to lunar gravity."),
    (RU, EN[:-1], "What if The Moon's gravity drives ocean tides? " + EN),
    (RU, EN, "Some believe otherwise; " + EN),
    ("Притяжение Луны и Солнца вызывает приливы.", "Tides are caused by the gravitational pull of the moon and the sun.",
     "Tides are caused by the gravitational pull of the moon and the sun."),
)

NEGATIVE = (
    (RU, OTHER, OTHER),
    ("Луна не влияет на приливы.", EN, EN),
    (RU, "The Moon's gravity never drives ocean tides.", EN),
    (RU, EN, OTHER + " " + EN.replace("drives", "never drives")),
    (RU, EN[:-1], EN[:-1] + "?"),
    (RU, EN[:-1], EN[:-1] + "!?"),
    (RU, EN, "If " + EN),
    (RU, EN, "Myth: " + EN),
    (RU, EN[:-1], "It is false that " + EN[:-1] + " on Earth."),
    (RU, EN[:-1], "The assertion that " + EN[:-1] + " remains unverified."),
    (RU, EN[:-1], "“" + EN[:-1] + "” is false."),
    (RU, ["The Moon's gravity", "drives ocean tides"], EN),
    (RU, EN[:-1], EN[:-1]),
    (RU, EN[:-1], EN[:-1] + " depends"),
    (RU, "The Moon's gravity is correlated with ocean tides.", "The Moon's gravity is correlated with ocean tides."),
    ("Луна вызывает приливы.", "The Moon's gravity affects ocean tides.",
     "The Moon's gravity affects ocean tides."),
    ("Луна всегда влияет на приливы.", EN, EN),
    ("Луна влияет только на морские приливы.", EN, EN),
    ("Луна влияет на приливы в океане.", EN, EN),
    ("Луна влияет на приливы?", EN, EN),
    ("Луна может влиять на приливы.", EN, EN),
    (RU, EN[:-1], EN[:-1] + "…"),
    (RU, EN, EN + " This explanation is false."),
    (RU, EN, EN + " That claim was debunked."),
    (RU, EN, EN + " It was not established."),
    (RU, EN, EN + " We surveyed independent observations. This explanation was disproved."),
    (RU, EN, "Myth\n" + EN),
    (RU, EN, "The claim is disputed:\n" + EN),
    (RU, EN, EN + " " + EN[:-1] + " is not true."),
)


class ScienceClaimPreviewTest(TestCase):
    def test_scoped_positive_and_labelled_holds(self):
        for claim, quote, passage in GOOD:
            with self.subTest(claim=claim, quote=quote, passage=passage):
                verdict = audit(claim, quote)
                records = [document(passage)]
                before = deepcopy((verdict, records))
                result = preview(claim, verdict, records)
                self.assertEqual(result.status, "confirmed_relation", result.findings)
                self.assertEqual(len(result.verified), 1)
                self.assertEqual(result.findings, ())
                self.assertFalse(result.executable or result.publication_authorized)
                self.assertEqual(before, (verdict, records))
        for claim, quote, passage in HOLDOUT:
            with self.subTest(held_true=(claim, quote, passage)):
                result = preview(claim, audit(claim, quote), [document(passage)])
                self.assertEqual((result.status, result.verified), ("held", ()))
                self.assertTrue(result.findings)

    def test_contrasts_do_not_earn_evidence_from_vocabulary_or_the_wrong_claim(self):
        for claim, quote, passage in NEGATIVE:
            with self.subTest(claim=claim, quote=quote, passage=passage):
                result = preview(claim, audit(claim, quote), [document(passage)])
                self.assertEqual((result.status, result.verified), ("held", ()))
                self.assertTrue(result.findings)
        for text, claim in ((RU, RU[:-1]), (RU, "Луна влияет на приливы")):
            self.assertEqual(preview(text, audit(claim, EN), [document(EN)]).status, "confirmed_relation")
        changed = RU[:-1] + " только в одном заливе."
        script = RU[:-1] + "\nне подтверждено."
        for text in (changed, script, RU + " Это утверждение неверно.", "Миф\n" + RU,
                     RU + " Однако это неверно."):
            result = preview(text, audit(RU[:-1], EN), [document(EN)])
            self.assertEqual((result.status, result.verified), ("held", ()))

    def test_cited_visible_windows_only_and_no_new_workflow_version(self):
        verified = [document(EN), document(OTHER, url="https://example.net/synthetic-b")]
        for records, source in (
            (verified, "S2"),
            (verified, "S3"),
            ([document(EN, status="unavailable"), verified[0]], "S1"),
            ([document(EN, url="http://example.org/a"), verified[0]], "S1"),
            ([document(EN, url="https://example.org:8080/a")], "S1"),
            ([document("x" * review.WRITER_EXCERPT + " " + EN)], "S1"),
            ([document("x" * (review.WRITER_EXCERPT - len(EN)) + EN[:-1])], "S1"),
        ):
            with self.subTest(source=source, records=[len(r["text"]) for r in records]):
                result = preview(RU, audit(RU, EN, source), records)
                self.assertEqual((result.status, result.verified), ("held", ()))
        self.assertEqual(preview(RU, audit(RU, EN, "S2"), list(reversed(verified))).status,
                         "confirmed_relation")
        self.assertEqual(review.CURRENT_FACT_CHECKER, "v9")
        with self.assertRaisesRegex(ValueError, "version_unknown"):
            review.fact_evidence_for_version(PROFILE, RU, audit(RU, EN), verified)
        with self.assertRaisesRegex(ValueError, "profile_unknown"):
            preview_science_claims(RU, audit(RU, EN), visible_records=verified, profile="v9")

    def test_typed_v10_failures_survive_without_claiming_unrelated_entailment(self):
        claim = "Перепад превышал 15 километров."
        quote = "The difference was over 15 meters."
        records = [document(quote), document(EN)]
        bad = audit(claim, quote)
        v10 = review.preview_distance_evidence_v10(claim, bad, records)
        self.assertTrue(v10[1])
        self.assertEqual(preview(claim, bad, records).findings, tuple(v10[1]))
        mixed = audit(RU, EN, "S2")
        mixed["claims"].extend(bad["claims"])
        result = preview(RU + " " + claim, mixed, records)
        self.assertEqual(result.status, "held")
        self.assertTrue(set(v10[1]) <= set(result.findings))
        other = "Облака рассеивают свет."
        irrelevant = "Clouds scatter visible light."
        result = preview(other, audit(other, irrelevant), [document(irrelevant)])
        self.assertEqual((result.status, result.verified), ("not_assessed", ()))

    def test_closed_revision_entry_plus_profile_holds_three_old_false_approvals(self):
        run = fixture.RevisionTrace()
        run.setUp()
        self.addCleanup(run.doCleanups)
        selected = run.selected()
        records = decode_evidence(selected.records)
        reviewed = fixture.whole(edit=True).replace(fixture.CLAIM, RU)
        frozen_database = run.c.db.serialize()
        replies = dict(run.inputs["replies"])
        detector = {k: {"status": "completed", "data": {"score_percent": 20.0}} for k in fixture.MODEL_A}
        detector["ai_accent_detector"] = {"status": "completed", "data": {"ai_accent_score": .2}}
        for name, claim, quote, source in (
            ("clean", RU, EN, "S2"),
            ("misattributed", RU, records[3]["text"], "S4"),
            ("reversed", "Луна не влияет на приливы.", EN, "S2"),
            ("inserted", RU, EN.replace("drives", "never drives"), "S2"),
        ):
            with self.subTest(case=name):
                edited = reviewed.replace(RU, claim)
                proof = audit(claim, quote, source)
                with (fixture.length_policy("v3"), patch.object(review, "measure_text", return_value=detector),
                      patch.object(review, "grammar", return_value={"status": "completed", "issues": []})):
                    quality = review.qa(edited, "science", [], records, lambda *_: proof, lambda: 3600)
                self.assertEqual(quality["facts"]["status"], "completed")
                self.assertEqual(quality["issues"], [])
                quality["source_markdown_sha256"] = digest(edited)
                summary = {"text_sha256": digest(edited), "edited_from_sha256": digest(selected.text),
                           "fact_issues": [], "fact_evidence": quality["facts"]["evidence"], "issues": [],
                           "editorial_issues": [], "chars_without_spaces": quality["chars_without_spaces"]}
                visible = review.canonical(quality["article"])
                options = run.qa_opts(selected, edited, proof, quality, summary)
                self.assertEqual(route.verify_quality(selected, **options), digest(visible))
                self.assertFalse(selected.executable or selected.publication_authorized)
                self.assertEqual(preview(visible, proof, records).status, "confirmed_relation" if name == "clean" else "held")
                with self.assertRaises(CoreBlocked):
                    route.verify_quality(selected, **{**options, "checker": PROFILE})
                self.assertEqual(run.c.db.serialize(), frozen_database)
                self.assertEqual(run.inputs["replies"], replies)
