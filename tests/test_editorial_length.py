"""The same display-length boundaries apply to editing and release."""
import unittest

from src.editorial_length import check_article_length, check_html_length, check_length
from src.editorial_review import canonical, parse_article, structural_checks


class LengthTests(unittest.TestCase):
    def test_only_a_machine_generated_bibliography_is_excluded(self):
        body = "<p>" + "я" * 6000 + "</p><h2>Научные источники</h2>"
        self.assertEqual(check_article_length(body + "<p>https://example.org/article</p>"), (6000, None))
        self.assertGreater(check_article_length(body + "<p>Additional prose</p>")[0], 6000)

    def test_exact_bounds_with_and_without_exception(self):
        reason = "Нужно объяснить, почему сравнение двух измерений меняет вывод."
        for n, expected in ((2999, "short_text"), (3000, None), (6000, None),
                            (6001, "length_exception_reason_missing"),
                            (7000, "length_exception_reason_missing"), (7001, "long_text")):
            text = "я" * n
            with self.subTest(n=n):
                self.assertEqual(check_length(text), (n, expected))
                self.assertEqual(check_html_length(f"<p>{text}</p>"), (n, expected))
                allowed = None if 3000 <= n <= 7000 else expected
                self.assertEqual(check_html_length(f"<p>{text}</p>", reason), (n, allowed))
                self.assertEqual(check_length(text, " \u00a0"), (n, expected))

    def test_html_counts_visible_decoded_body(self):
        html = '<head><title>Hidden</title></head><p>' + ('я' * 2999) + '&amp;&nbsp;</p>'
        html += '<script>hidden</script><figure><img alt="unrelated"><figcaption>Caption</figcaption></figure>'
        self.assertEqual(check_html_length(html), (3000, None))

    def test_editor_metadata_excluded_from_hashable_text_and_checked(self):
        raw = "я" * 6001
        draft = parse_article(raw + "\n<!-- length_exception_reason: Для сравнения нужна вторая сцена. -->")
        self.assertEqual(canonical(draft), raw)
        report = structural_checks(draft, [])
        self.assertEqual(report["chars_without_spaces"], 6001)
        self.assertEqual(report["length_exception_reason"], "Для сравнения нужна вторая сцена.")
        self.assertFalse(any(issue.startswith("article_length") for issue in report["issues"]))
        self.assertTrue(any(issue.startswith("article_length") for issue in structural_checks(parse_article(raw), [])["issues"]))

    def test_the_article_length_ignores_the_title_and_the_contents(self):
        # The body of an article repeats its title and its table of contents.
        # Those repeat what the article already says, so they are not part of
        # its text: the same article must have the same length whether it is
        # measured in the pipeline or in the site build.
        text = "я" * 3200
        body = "<h1>Заголовок статьи</h1><h2>Оглавление</h2>"
        body += "<p>Первый раздел</p><p>Второй раздел</p>"
        body += "<h2>Первый раздел</h2><p>" + text + "</p>"
        body += "<h2>Второй раздел</h2><p>" + text + "</p>"
        # The prose and the headings of the sections stay; the title and the
        # table of contents, which repeat them, do not. The measurement
        # counts the characters without whitespace, so the space inside a
        # heading does not count.
        expected = 6400 + len("Первыйраздел") + len("Второйраздел")
        measured, issue = check_article_length(body)
        self.assertEqual(measured, expected)
        # The article is longer than the standard maximum, so it needs the
        # reason of its order.
        self.assertEqual(issue, "length_exception_reason_missing")
        self.assertEqual(check_article_length(body, "Нужны обе сцены."), (expected, None))
        # The contents in the form of a list of links are excluded as well.
        listed = body.replace("<p>Первый раздел</p><p>Второй раздел</p>",
                              "<ul><li><a href=\"#a\">Первый раздел</a></li>"
                              "<li><a href=\"#b\">Второй раздел</a></li></ul>")
        self.assertEqual(check_article_length(listed, "Нужны обе сцены."), (expected, None))
        # The plain measurement of the body counts everything.
        self.assertGreater(check_html_length(body)[0], expected)
