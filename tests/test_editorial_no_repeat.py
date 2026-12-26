"""The duplicate-topic guard must recognise a covered subject by its cause too.

An anchor like ("свет", "мор") stands for the article about the glowing sea.
The subject can be named by the glow ("свет", "светится") or by its cause
("биолюминесценция"). A guard that only matches the glow lets the pipeline
propose a second article on exactly the same subject.
"""
import unittest

from src.editorial_no_repeat import topic_duplicate_reason


class TopicDuplicateGuardTests(unittest.TestCase):
    def test_glowing_sea_is_covered_when_named_by_the_glow(self):
        self.assertEqual(
            topic_duplicate_reason("science", "Море, которое светится ночью"),
            "previously_covered_subject")

    def test_glowing_sea_is_covered_when_named_by_its_cause(self):
        self.assertEqual(
            topic_duplicate_reason("science", "Биолюминесценция в морском планктоне"),
            "previously_covered_subject")

    def test_generic_sea_topic_stays_allowed(self):
        self.assertIsNone(
            topic_duplicate_reason("science", "Глубины океана и его обитатели"))

    def test_covered_single_word_topics_are_rejected(self):
        self.assertEqual(
            topic_duplicate_reason("science", "Тихоходки под микроскопом"),
            "previously_covered_subject")
        self.assertEqual(
            topic_duplicate_reason("cinema", "Прибытие: разбор фильма"),
            "previously_covered_subject")

    def test_empty_topic_is_reported_separately(self):
        self.assertEqual(topic_duplicate_reason("science", "  "), "topic_empty")


class MissingFloorLiftTests(unittest.TestCase):
    # Synthetic comparator fixtures. They are not article proposals.
    old = "Лифт на этаж, которого нет: кнопка, которую нажимают только ночью"

    def test_historical_pair_not_only_title_similarity(self):
        for title in (
            "Пассажиры лифта ищут несуществующий этаж",
            "На несуществующем этаже останавливается лифт",
            "Кто вызвал лифт на этаж, которого не существует?",
        ):
            with self.subTest(title=title):
                self.assertEqual(topic_duplicate_reason("legends", title, [self.old]), "near_previous_topic")
                self.assertEqual(topic_duplicate_reason("legends", self.old, [title]), "near_previous_topic")

    def test_prior_is_required(self):
        self.assertIsNone(topic_duplicate_reason("legends", "Несуществующий этаж и кабина лифта",
                                                 ["В подвале пропала лестница"]))

    def test_unrelated_lifts_or_missing_objects_are_not_covered(self):
        for title in (
            "В лифте оставили старый кошелек",
            "На несуществующий этаж ведет лестница",
            "На последнем этаже закрыли лифт, которого больше нет",
            "Несуществующий этаж рядом с лифтерской",
        ):
            with self.subTest(title=title):
                self.assertIsNone(topic_duplicate_reason("legends", title, [self.old]))

    def test_evaluate_channel_stops_after_replayed_plan(self):
        # A recorded plan is the only allowed input. Never touch a provider.
        import json
        from decimal import Decimal
        from src.editorial_routerai_two_articles import UnsafeToTest, evaluate_channel

        class Recorded:
            image_price = Decimal(0)
            stages = []

            def chat(self, channel, stage, *args, **kwargs):
                self.stages.append(stage)
                if stage != "plan":
                    raise AssertionError("Unexpected paid stage " + stage)
                return json.dumps({"title": "Пассажиры лифта ищут несуществующий этаж",
                                   "assignment": "Synthetic plan fixture.", "source_topic": ""})

        spend = Recorded()
        saved = []
        with self.assertRaisesRegex(UnsafeToTest, "^duplicate_topic$"):
            evaluate_channel("legends", spend, lambda name, blob: saved.append(name),
                             {"articles": {}}, None, None, [], ([self.old], []), None)
        self.assertEqual(spend.stages, ["plan"])
        self.assertEqual(saved, ["legends/qwen-plan.json"])

    def test_scope_and_exact_match_precedence(self):
        for channel in ("science", "cinema"):
            self.assertIsNone(topic_duplicate_reason(channel, "Пассажиры лифта ищут несуществующий этаж",
                                                     [self.old]))
        self.assertEqual(topic_duplicate_reason("legends", self.old, [self.old]), "exact_previous_title")


if __name__ == "__main__":
    unittest.main()
