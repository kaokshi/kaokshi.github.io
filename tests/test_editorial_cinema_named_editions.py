"""Fresh editorial evidence: a labelled installment is not its parent film."""
import unittest
from unittest.mock import Mock, patch

from src.editorial_http import Blocked
from src.editorial_routerai_two_articles import CINEMA_SOURCE_BLOCKERS
from tests.test_editorial_cinema_release import CinemaEvidenceContextTests as _Fixtures

# Avoid importing the original suite into discovery a second time.
article, select = _Fixtures.article, _Fixtures.select
del _Fixtures


class LabelledEditionTests(unittest.TestCase):
    def test_explicit_wrong_installment_is_not_independent_evidence(self):
        peer = article("https://www.paramount.com/first", "A")
        for suffix in ("Part I", "Part One", "Chapter Two", "Episode Three", "Volume Four",
                       "Часть вторая", "Глава первая", "Эпизод третий", "Том второй"):
            for detailed in (False, True):
                alien = article("https://www.rogerebert.com/reviews/other","B",
                                "Synthetic Fixture: "+suffix+" (2024)")
                fetch = Mock(return_value=[peer,alien])
                with self.subTest(suffix=suffix,detailed=detailed), patch(
                        "src.editorial_cinema.review_source_urls",return_value=[]):
                    with self.assertRaisesRegex(Blocked, "cinema_review_title_outside_excerpt"):
                        select(self,[peer,alien],detailed=detailed,fetch=fetch)
                    fetch.assert_called_once()
        self.assertNotIn("cinema_review_title_outside_excerpt",CINEMA_SOURCE_BLOCKERS)

    def test_full_installment_title_still_matches_and_ordinary_prose_is_neutral(self):
        from src.editorial_cinema import _title_in_window, cinema_search_key
        for title in ("Synthetic Fixture: Part I","Synthetic Fixture: Part One","Часть вторая"):
            self.assertTrue(_title_in_window(title+" (2024)",[cinema_search_key(title)],6000,year=2024))
            self.assertFalse(_title_in_window(title+" (2001)",[cinema_search_key(title)],6000,year=2024))
        for suffix in (" one (2024)",", a chapter about two (2024)",". Part One (2024)",
                       ". Chapter Two (2024)"," | Том второй (2024)"):
            self.assertTrue(_title_in_window("Synthetic Fixture"+suffix,["synthetic fixture"],6000,year=2024))
