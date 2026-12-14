"""Offline: exact events must not change order when anchoring a cinema section."""
from decimal import Decimal
import json
import unittest
from unittest.mock import Mock, patch

from src import editorial_routerai_two_articles as two
from src.editorial_length import length_policy


class SectionChronologyTest(unittest.TestCase):
    before = "Арина нашла карту до того, как Марк открыл дверь башни."
    same_order = "Марк открыл дверь башни после того, как Арина нашла карту."
    reversed_order = "Арина нашла карту после того, как Марк открыл дверь башни."
    backwards = "Марк открыл дверь башни до того, как Арина нашла карту."
    first_then = "Сначала Марк открыл дверь башни, затем Арина нашла карту."
    reversed_first_then = "Сначала Арина нашла карту, затем Марк открыл дверь башни."
    source_fact = "В комнате светится зелёный фонарь."

    def example(self, section=None):
        return {"intro": ["Вступление о старой башне."], "sections": [
            {"heading": label, "paragraphs": [paragraph]} for label, paragraph in (
                ("События", section or self.before),
                ("Сцена", self.source_fact),
                ("Наблюдение", "За окном пустая площадь."),
                ("Место", "Камера держится у высокой двери."),
                ("Смысл", "Видны трещины в серой стене."),
                ("Решение", "На столе лежит старая карта."))]}

    def audit(self, article, anchor):
        images = [{"subject": "Opening tower door", "brief": "Cover frame from opening",
                   "anchor": article["intro"][0]}]
        images += [{"subject": f"Distinct movie scene {i}", "brief": f"Verified fixture {i}",
                    "anchor": anchor if i == 1 else section["paragraphs"][0]}
                   for i, section in enumerate(article["sections"], 1)]
        return {"style": "Storyboard", "issues": [], "images": images,
                "claims": [{"claim": self.source_fact, "source": "S2", "quote": self.source_fact,
                            "verdict": "supported"}]}

    def test_exact_clause_order_allows_before_after_equivalence_not_inversion(self):
        for citation, section in ((self.before, self.before), (self.same_order, self.before),
                                  (self.before, self.same_order), (self.same_order, self.same_order)):
            two.require_cinema_temporal_anchor(citation, section)
        for anchor in (self.reversed_order, self.backwards):
            with self.subTest(anchor=anchor), self.assertRaisesRegex(two.UnsafeToTest,
                                                                    "cinema_section_chronology_unverified"):
                two.require_cinema_temporal_anchor(anchor, self.before)
        # A contrary second occurrence does not establish a unique order.
        with self.assertRaisesRegex(two.UnsafeToTest, "cinema_section_chronology_unverified"):
            two.require_cinema_temporal_anchor(self.same_order, self.before + " " + self.reversed_order)

    def test_ambiguous_or_unparsed_timing_requires_verbatim_evidence(self):
        denied = "Арина не нашла карту до того, как Марк открыл дверь башни."
        reference = "Он нашёл карту до того, как Марк открыл дверь башни."
        alternatives = [(self.reversed_first_then, self.first_then),
                        ("Марк открыл дверь башни после того, как он нашёл карту.", reference),
                        ("Марк открыл дверь башни после того, как Арина не нашла карту.", denied),
                        ("Арина находит карту перед тем, как Марк открывает дверь башни.", self.before),
                        ("Под старой лампой Арина нашла карту до ухода Марка.", self.before)]
        for anchor, section in alternatives:
            with self.subTest(anchor=anchor), self.assertRaisesRegex(two.UnsafeToTest,
                                                                    "cinema_section_chronology_unverified"):
                two.require_cinema_temporal_anchor(anchor, section)
        for exact in (self.first_then, denied, reference):
            two.require_cinema_temporal_anchor(exact, exact)
        # The opt-in is not a new strict parser for ordinary visual descriptions.
        two.require_cinema_temporal_anchor("На столе старая карта", "На столе лежит старая карта.")

    @staticmethod
    def add_pin(state):
        state[two.CINEMA_SECTION_CHRONOLOGY] = two.json_bytes({"schema": "zen-core/cinema-section-chronology-v1"})

    def test_initial_plan_only_holds_reversed_opt_in_without_buying_a_new_qa_call(self):
        class ReachedIllustration(RuntimeError):
            pass

        qid = "Q81234567"
        film = {"title": "Synthetic Fixture", "original_title": "Synthetic Fixture", "year": 2024, "qid": qid}
        plan = {**film, "film_title": film["title"], "title": "История о старой башне",
                "assignment": "Подготовь пробную рецензию.", "format": "review", "spoilers": False}
        verified = {"film": film, "format": "review", "spoilers": False, "records": [
            {"url": "https://www.wikidata.org/wiki/" + qid, "text": "Test film", "status": "accessible"},
            {"url": "https://www.paramount.com/story-fixture", "text": self.source_fact, "status": "accessible"}]}
        article = self.example()
        cases = ((False, self.reversed_order), (True, self.reversed_order), (True, self.same_order))
        for policy, opted, anchor in ((v, *case) for v in ("v2", "v3") for case in cases):
            hold = opted and anchor == self.reversed_order
            with self.subTest(policy=policy, opted=opted, hold=hold):
                state = {"inputs/title-audit-contract.json": two.json_bytes({"schema": "zen-core/title-audit-contract-v1"}),
                         two.CINEMA_CONTRACT: two.json_bytes({"schema": "zen-core/cinema-review-source-v3"}),
                         two.CINEMA_REVIEW_OPTIONS: two.json_bytes([film])}
                if opted:
                    self.add_pin(state)
                session = Mock(article="temporal-proof/cinema/1", mode="autonomous")
                session.read.side_effect = state.get
                session.save.side_effect = state.__setitem__
                session.cinema_registry.return_value = {qid: film}
                session.cinema_correction_options.return_value = None
                session.cinema_evidence.return_value = verified
                session.editorial_replay_state.return_value = (set(), False)
                spend = Mock(image_price=Decimal(0))
                spend.chat.side_effect = AssertionError("unexpected paid visual-plan correction or image")
                resume = {"plan": json.dumps(plan), "draft": "draft", "edited": "edited", "audit": self.audit(article, anchor)}
                with (length_policy(policy), patch.object(two, "review_source_reader", return_value=Mock()),
                      patch.object(two, "registered_stills", return_value=[{"sha256": str(i)} for i in range(7)]),
                      patch.object(two, "check_text", side_effect=lambda *a, **k: (article, {"issues": []})),
                      patch.object(two, "grammar", return_value={"status": "completed", "issues": []}),
                      patch.object(two, "illustrate", side_effect=ReachedIllustration) as illustrate,
                      self.assertRaises(ReachedIllustration if not hold else two.UnsafeToTest) as result):
                    two.evaluate_channel("cinema", spend, Mock(), {"articles": {}}, None, None, [], ([], []), resume,
                                         checkpoints=session)
                spend.chat.assert_not_called()
                if hold:
                    self.assertEqual(str(result.exception), "cinema_section_chronology_unverified")
                    session.approve_visual_plan.assert_not_called()
                    illustrate.assert_not_called()
                else:
                    illustrate.assert_called_once()
                    self.assertEqual(illustrate.call_args.args[7][1]["anchor"], anchor)
                self.assertEqual(two.CINEMA_SECTION_CHRONOLOGY in state, opted)

    def test_final_repair_checks_timing_without_changing_the_saved_request(self):
        article = self.example()
        scenes = self.audit(article, self.before)["images"]
        film = {"original_title": "Synthetic Film", "year": 2024}
        failure = {1: {"stage": "cinema/image-01-attempt-4", "reason": "synthetic missing fit"}}
        state = {}
        reply = {"images": [{"slot": 1, "subject": "Arina with the map", "brief": "Visible action",
                             "anchor": self.reversed_order}]}

        def repair(final):
            session = Mock()
            session.read.side_effect = state.get
            session.save.side_effect = state.__setitem__
            spend = Mock()
            spend.chat.return_value = json.dumps(reply)
            with length_policy("v3"):
                result = two.cinema_image_repair(spend, session, article, "Synthetic title", film, scenes,
                                                 failure, Decimal(0), final=final)
            return result, spend.chat.call_args

        old, original_request = repair(True)
        self.assertEqual(old[1]["anchor"], self.reversed_order)
        before = dict(state)
        repeated, request = repair(True)
        self.assertEqual(repeated, old)
        self.assertEqual(request, original_request)
        self.assertEqual(state, before)
        self.assertNotIn(two.CINEMA_SECTION_CHRONOLOGY, state)

        # A different, explicitly opted-in synthetic contract keeps the same
        # model request but refuses an unsupported reply before any image use.
        archived = state
        state = dict(archived)
        self.add_pin(state)
        for final in (False, True):
            with self.subTest(final=final), self.assertRaisesRegex(two.UnsafeToTest,
                                                                 "cinema_section_chronology_unverified"):
                repair(final)
        reply["images"][0]["anchor"] = self.same_order
        accepted, current_request = repair(True)
        self.assertEqual(accepted[1]["anchor"], self.same_order)
        self.assertEqual(current_request, original_request)
        self.assertEqual(archived, before)
