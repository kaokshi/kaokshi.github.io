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


if __name__ == "__main__":
    unittest.main()
