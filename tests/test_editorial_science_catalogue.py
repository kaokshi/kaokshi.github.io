"""Synthetic fixtures only: the science catalogue never authors its own topics."""
import json
import unittest

from src.editorial_science_catalogue import (angle_for, build_candidates, catalogue_digest,
                                             clean_text, page_description, page_title,
                                             store_catalogue)
from src.editorial_routerai import UnsafeToTest

DOMAINS = ("nasa.gov", "noaa.gov", "nps.gov", "esa.int")


def page(title, description, body="Source body " * 120):
    return (f"<html><head><title>{title}</title>"
            f"<meta name='description' content='{description}'></head>"
            f"<body><nav>Suggested Searches</nav>"
            f"<div class='entry-content'><p>{body}</p></div></body></html>").encode()


def records(urls, domains, status="accessible", text="Source body " * 120):
    return [{"url": url, "status": status, "body_sha256": "a" * 64, "text": text}
            for url in urls]


class ScienceCatalogueTest(unittest.TestCase):
    def test_a_topic_needs_accessible_sources_and_illustrations(self):
        entry = {"title": "Mars", "url": "https://science.nasa.gov/solar-system/mars/",
                 "confirm": "https://science.nasa.gov/earth/", "subject": "Mars",
                 "query": "mars planet surface craters rover"}
        rows = build_candidates(
            DOMAINS, [entry],
            photos=lambda query: [{"rights_status": "license_metadata_verified"}] * 3,
            fetch_page=lambda url, domains: page("Mars - NASA Science", "A short teaser."),
            verify=lambda urls, domains: records(urls, domains))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["photos"], 3)
        self.assertEqual(rows[0]["sources"],
                         ["https://science.nasa.gov/solar-system/mars/", "https://science.nasa.gov/earth/"])
        # The angle is written from the source text, not from a teaser.
        self.assertIn("Source body", rows[0]["angle_source"])

    def test_an_unreachable_source_or_thin_illustration_set_is_refused(self):
        entry = {"title": "Mars", "url": "https://science.nasa.gov/solar-system/mars/",
                 "confirm": "https://science.nasa.gov/earth/", "subject": "Mars",
                 "query": "mars planet surface craters rover"}
        fetch_page = lambda url, domains: page("Mars - NASA Science", "A short teaser.")
        verify = lambda urls, domains: records(urls, domains)
        self.assertEqual(build_candidates(DOMAINS, [entry], photos=lambda q: [],
                                          fetch_page=fetch_page, verify=verify), [])
        self.assertEqual(build_candidates(DOMAINS, [entry], photos=lambda q: [{}],
                                          fetch_page=fetch_page, verify=verify), [])
        # A second primary source that does not answer leaves the topic unusable.
        def broken(urls, domains):
            return records(urls, domains, status="unavailable")
        self.assertEqual(build_candidates(DOMAINS, [entry], photos=lambda q: [{}] * 3,
                                          fetch_page=fetch_page, verify=broken), [])

    def test_the_angle_must_be_a_russian_json_object(self):
        candidate = {"publisher_title": "Mars - NASA Science", "angle_source": "Source body",
                     "source_page": "https://science.nasa.gov/solar-system/mars/"}
        def answer(text):
            return {"choices": [{"finish_reason": "stop",
                                 "message": {"content": text}}]}
        good = answer('{"title":"Почему Марс красный","angle":"Железо в пыли окисляется, и именно это окрашивает поверхность Марса в красно-бурый цвет."}')
        row = angle_for(candidate, "token", None, lambda model, prompt: good)
        self.assertEqual(row["title"], "Почему Марс красный")
        for bad in ('{"title":"Mars","angle":"Железо в пыли окисляется, и именно это окрашивает поверхность."}',
                    '{"title":"Коротко","angle":"Железо в пыли окисляется, и именно это окрашивает поверхность."}',
                    '{"title":"Почему Марс красный","angle":"Мало."}',
                    '{"title":"Почему Марс красный"}',
                    'not json',
                    '{"title":"Почему Марс красный","angle":"Железо в пыли окисляется, и это окрашивает Марс.","extra":1}'):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    angle_for(candidate, "token", None, lambda model, prompt, bad=bad: answer(bad))
        truncated = {"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}
        with self.assertRaises(ValueError):
            angle_for(candidate, "token", None, lambda model, prompt: truncated)

    def test_the_catalogue_is_stored_privately_and_keeps_the_topic_contract(self):
        rows = [{"title": "Почему Марс красный", "angle": "Железо окисляется.",
                 "sources": ["https://science.nasa.gov/solar-system/mars/"], "photos": 4}]

        class Store:
            def __init__(self):
                self.data = {}
                self.reads = []
            def read(self, name):
                self.reads.append(name)
                return self.data.get(name), None
            def write(self, name, payload, rev):
                self.data[name] = payload

        store = Store()
        report = store_catalogue(store, rows)
        self.assertEqual(report, {"written": 1, "changed": True})
        # The catalogue never lands in the public repository.
        self.assertEqual(store.reads, ["sources/science.json"])
        written = json.loads(store.data["sources/science.json"])
        self.assertEqual(set(written[0]), {"title", "angle", "sources"})
        self.assertEqual(written[0]["title"], "Почему Марс красный")
        # Writing the same topics again is not a change.
        self.assertEqual(store_catalogue(store, rows), {"written": 1, "changed": False})
        with self.assertRaises(ValueError):
            store_catalogue(store, [])

    def test_page_text_is_extracted_and_unescaped(self):
        html = page("Facts About Earth", "Earth&#039;s only inhabited planet.")
        self.assertEqual(page_title(html.decode()), "Facts About Earth")
        self.assertEqual(page_description(html.decode()), "Earth's only inhabited planet.")
        self.assertEqual(clean_text("a  b\n c &amp; d"), "a b c & d")

    def test_the_digest_changes_with_the_topics(self):
        first = [{"title": "A", "sources": ["https://x/"]}]
        self.assertEqual(catalogue_digest(first), catalogue_digest([{"title": "A", "sources": ["https://x/"]}]))
        self.assertNotEqual(catalogue_digest(first), catalogue_digest([{"title": "B", "sources": ["https://x/"]}]))


if __name__ == "__main__":
    unittest.main()
