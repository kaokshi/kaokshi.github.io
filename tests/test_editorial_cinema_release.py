"""Cinema evidence stays behind release, identity and image-rights gates."""
from datetime import date, timedelta
import unittest


from src.editorial_cinema import evidence
from src.editorial_http import Blocked
from src.movie_autonomous_research import release_dates, release_years


class ActiveFilmCreditTests(unittest.TestCase):
    @staticmethod
    def statement(qid, rank="normal", role=None):
        row = {"rank": rank, "mainsnak": {"datavalue": {"value": {"id": qid}}}}
        if role:
            row["qualifiers"] = {"P453": [{"datavalue": {"value": {"id": role}}}]}
        return row

    def test_retired_role_does_not_move_to_a_current_credit_for_the_same_actor(self):
        from src.movie_autonomous_research import identity_lines

        movie = {"claims": {"P57": [self.statement("Q11", "deprecated"), self.statement("Q12")],
                            "P161": [self.statement("Q21", "deprecated", "Q31"),
                                     self.statement("Q22", "preferred", "Q32"),
                                     self.statement("Q22", "deprecated", "Q33")]}}
        requests = []

        def people(endpoint, params):
            requests.append(params["ids"])
            return {"entities": {key: {"labels": {"en": {"value": key}}} for key in params["ids"].split("|")}}

        _, directors, cast, roles, lines = identity_lines("Q1", movie, "Fixture", [2024], people)
        self.assertEqual(requests, ["Q12|Q22|Q32"])
        self.assertEqual(directors, ["Q12"])
        self.assertEqual(cast, ["Q22"])
        self.assertEqual(roles, [{"actor": "Q22", "character": "Q32"}])
        for retired in ("Q11", "Q21", "Q31", "Q33"):
            self.assertNotIn(retired, " ".join(lines))

    def test_retired_film_type_or_only_retired_people_do_not_admit_an_archive_movie(self):
        from src.editorial_cinema import archive_film_identity

        film = {"source_page": "https://commons.wikimedia.org/wiki/File:Film.webm",
                "original_title": "Fixture", "year": 2024}
        for field in ("P31", "P57", "P161"):
            claims = {"P31": [self.statement("Q11424")], "P57": [self.statement("Q12")],
                      "P161": [self.statement("Q22")],
                      "P10": [{"mainsnak": {"datavalue": {"value": "Film.webm"}}}]}
            claims[field][0]["rank"] = "deprecated"

            def get_json(endpoint, params):
                self.assertEqual(params["ids"], "Q1")
                return {"entities": {"Q1": {"labels": {"en": {"value": "Fixture"}}, "claims": claims}}}

            reason = "film_archive_identity_conflict" if field == "P31" else "film_metadata_incomplete"
            with self.subTest(field=field), self.assertRaisesRegex(Blocked, reason):
                archive_film_identity("Q1", film, get_json=get_json)

    def test_legacy_and_active_ids_survive_malformed_or_nonvalue_neighbours(self):
        from src.movie_autonomous_research import claim_ids, identity_lines

        legacy = self.statement("Q1")
        del legacy["rank"]
        unknown = self.statement("Q2")
        unknown["mainsnak"]["snaktype"] = "somevalue"
        valid = self.statement("Q3", "preferred", "Q4")
        valid["qualifiers"]["P453"][0]["snaktype"] = "novalue"
        claims = {"P161": [None, {"mainsnak": []}, legacy, unknown, self.statement("Q5", "deprecated"),
                           {"mainsnak": {"datavalue": None}}, valid, self.statement("Q6", "unsupported")]}
        movie = {"claims": claims}
        self.assertEqual(claim_ids(movie, "P161"), ["Q1", "Q3"])
        self.assertEqual(claim_ids({"claims": {"P31": None}}, "P31"), [])

        def people(endpoint, params):
            self.assertEqual(params["ids"], "Q1|Q3")
            return {"entities": {key: {"labels": {"en": {"value": key}}} for key in ("Q1", "Q3")}}

        _, _, cast, roles, _ = identity_lines("Q9", movie, "Fixture", [], people)
        self.assertEqual(cast, ["Q1", "Q3"])
        self.assertEqual(roles, [])


class ActiveFilmIdentifierTests(unittest.TestCase):
    @staticmethod
    def claim(value, rank="normal", kind="value"):
        return {"rank": rank, "mainsnak": {"snaktype": kind, "datavalue": {"value": value}}}

    def resolve(self, titles, ids):
        import json
        from src.editorial_cinema_sources import wikidata_candidates
        from src.movie_autonomous_research import movie_sources

        movie = {"id": "Q1", "labels": {"ru": {"value": "Пример"}, "en": {"value": "English label"}},
                 "sitelinks": {"ruwiki": {"title": "Пример (фильм)"}},
                 "claims": {"P31": [self.claim({"id": "Q11424"})],
                            "P577": [self.claim({"precision": 11, "time": "+2024-06-05T00:00:00Z"})],
                            "P1476": titles, "P345": ids}}
        payload = {"entities": {"Q1": movie}}
        calls = []

        def resolve(endpoint, params):
            calls.append(params["action"])
            if params["action"] == "wbsearchentities":
                return {"search": [{"id": "Q1"}]}
            if params["action"] == "wbgetentities":
                return payload
            return {"query": {"pages": [{"extract": ""}]}}

        film = movie_sources("discover", {"topic": "«Пример» (2024)"}, get_json=resolve)["film"]
        frames = wikidata_candidates(["Q1"], lambda *args, **kwargs: json.dumps(payload).encode())
        self.assertEqual(calls, ["wbsearchentities", "wbgetentities", "query"])
        self.assertEqual(film["original_title"], frames["Q1"]["original_title"])
        return film["original_title"], film["imdb_id"]

    def test_retired_or_blank_identifiers_cannot_displace_live_ones(self):
        titles = [self.claim({"text": "Displaced"}, "deprecated"), None,
                  self.claim({"text": " "}), self.claim({"text": "Valid title"}, "preferred")]
        ids = [self.claim("tt1234567", "deprecated"), self.claim("nm7654321"), self.claim("tt01234567")]
        self.assertEqual(self.resolve(titles, ids), ("Valid title", "tt01234567"))

    def test_only_retired_or_nonvalue_uses_existing_label_fallback_without_imdb(self):
        for rank, kind in (("deprecated", "value"), ("unsupported", "value"),
                           ("normal", "novalue"), ("normal", "somevalue")):
            with self.subTest(rank=rank, kind=kind):
                result = self.resolve([self.claim({"text": "Wrong"}, rank, kind)],
                                      [self.claim("tt1234567", rank, kind)])
                self.assertEqual(result, ("English label", None))

    def test_valid_unranked_claim_still_precedes_later_alternatives(self):
        title = {"mainsnak": {"datavalue": {"value": {"text": "Original"}}}}
        imdb = {"mainsnak": {"datavalue": {"value": "tt0000567"}}}
        result = self.resolve([title, self.claim({"text": "Alternative"})], [imdb, self.claim("tt7654321")])
        self.assertEqual(result, ("Original", "tt0000567"))

    def test_only_a_stated_active_date_can_establish_a_current_year_release(self):
        import json
        from src.editorial_cinema_sources import wikidata_candidates
        from src.movie_autonomous_research import movie_sources

        year = date.today().year
        stamp = {"time": f"+{year}-01-01T00:00:00Z", "precision": 11}
        claim = self.claim
        film = {"id": "Q1", "labels": {"en": {"value": "Fixture"}},
                "sitelinks": {"ruwiki": {"title": "Fixture"}},
                "claims": {"P31": [claim({"id": "Q11424"})]}}
        payload = {"entities": {"Q1": film}}

        def lookup(endpoint, params):
            if params["action"] == "wbsearchentities":
                return {"search": [{"id": "Q1"}]}
            self.assertEqual(params["action"], "wbgetentities")
            return payload

        def candidates():
            return wikidata_candidates(["Q1"], lambda *args, **kwargs: json.dumps(payload).encode())

        for row in (claim(stamp, kind="novalue"), claim(stamp, kind="somevalue"), claim(stamp, rank="unknown"),
                    claim({**stamp, "precision": 11.1}), claim({**stamp, "precision": 99}),
                    claim({**stamp, "time": f"+{year}-01-01Tbroken"}), None, {"mainsnak": []}):
            film["claims"]["P577"] = [row]
            with self.subTest(row=row):
                self.assertEqual(candidates(), {})
                self.assertEqual(release_dates(film), [])
                self.assertEqual(release_years(film), [])
                with self.assertRaisesRegex(Blocked, "ambiguous"):
                    movie_sources("discover", {"topic": f"«Fixture» ({year})"}, get_json=lookup)
        film["claims"]["P577"] = [claim(stamp, rank="preferred")]
        self.assertEqual(candidates()["Q1"]["year"], year)

    def test_invalid_possible_earlier_date_does_not_promote_a_later_reissue(self):
        claim = self.claim
        old = {"time": "+1998-00-00T00:00:00Z", "precision": 9}
        later = claim({"time": "+2024-06-05T00:00:00Z", "precision": 11})
        for row in (claim(old, rank="unknown"), claim({**old, "precision": "9"}),
                    claim({**old, "time": "+1998-00-00Tbad"})):
            with self.subTest(row=row):
                film = {"claims": {"P577": [row, later]}}
                self.assertEqual(release_years(film), [])
                self.assertEqual(release_dates(film), [])
        film = {"claims": {"P577": [claim(old), later, {"mainsnak": {"snaktype": "somevalue"}}]}}
        self.assertEqual(release_years(film), [1998, 2024])
        self.assertEqual(release_dates(film), ["2024-06-05"])


class FilmTitleAndYearTests(unittest.TestCase):
    def test_only_a_year_outside_the_title_constrains_the_release(self):
        from src.movie_autonomous_research import movie_identity

        for topic, title, year in (("«1917» (2019)", "1917", 2019),
                                   ("Бегущий по лезвию 2049 (2017)", "Бегущий по лезвию 2049", 2017),
                                   ('обзор фильма "2012" (2009)', "2012", 2009),
                                   ('«Код "Красный"» (2024)', 'Код "Красный"', 2024),
                                   ("«2012»", "2012", None), ("1917", "1917", None),
                                   ("Обзор фильма Пример — 2022", "Пример", 2022)):
            with self.subTest(topic=topic):
                self.assertEqual(movie_identity(topic), (title, year))

    def test_ambiguous_release_or_second_quoted_title_stops_before_a_request(self):
        from src.movie_autonomous_research import movie_sources

        for topic in ("«2012» (2009) (2010)", "«1917» и «2012» (2019)", "«2012 (2009)"):
            with self.subTest(topic=topic), self.assertRaisesRegex(Blocked, "unambiguous"):
                movie_sources("discover", {"topic": topic}, get_json=lambda *_: self.fail("ambiguous lookup"))

    def test_numeric_title_selects_the_right_film_not_a_same_name_wrong_year(self):
        from src.movie_autonomous_research import movie_sources

        def film(qid, year):
            def row(value):
                return {"mainsnak": {"datavalue": {"value": value}}}

            return {"id": qid, "labels": {"ru": {"value": "2012"}},
                    "sitelinks": {"ruwiki": {"title": "2012 (" + str(year) + ")"}},
                    "claims": {"P31": [row({"id": "Q11424"})],
                               "P577": [row({"precision": 11, "time": f"+{year}-06-05T00:00:00Z"})]}}

        calls = []

        def lookup(endpoint, params):
            calls.append(params["action"])
            if params["action"] == "wbsearchentities":
                self.assertEqual(params["search"], "2012")
                return {"search": [{"id": "Q1"}, {"id": "Q2"}]}
            if params["action"] == "wbgetentities":
                return {"entities": {"Q1": film("Q1", 2012), "Q2": film("Q2", 2009)}}
            self.assertEqual(params["titles"], "2012 (2009)")
            return {"query": {"pages": []}}

        result = movie_sources("discover", {"topic": "«2012» (2009)"}, get_json=lookup)
        self.assertEqual(result["film"]["qid"], "Q2")
        self.assertEqual(calls, ["wbsearchentities", "wbgetentities", "query"])
        for topic in ("«2012»", "«2012» (2010)"):
            calls.clear()
            with self.subTest(topic=topic), self.assertRaisesRegex(Blocked, "ambiguous"):
                movie_sources("discover", {"topic": topic}, get_json=lookup)
            self.assertEqual(calls, ["wbsearchentities", "wbgetentities"])


class FilmEntityBindingTests(unittest.TestCase):
    def setUp(self):
        def row(value):
            return {"mainsnak": {"datavalue": {"value": value}}}

        self.archive = {"source_page": "https://commons.wikimedia.org/wiki/File:Film.webm",
                        "original_title": "Fixture", "year": 2024}
        self.movie = {"id": "Q1", "labels": {"en": {"value": "Fixture"}},
                      "sitelinks": {"ruwiki": {"title": "Fixture"}},
                      "claims": {"P31": [row({"id": "Q11424"})], "P10": [row("Film.webm")],
                                 "P577": [row({"precision": 11, "time": "+2024-06-05T00:00:00Z"})],
                                 "P57": [row({"id": "Q2"})],
                                 "P161": [{**row({"id": "Q3"}),
                                           "qualifiers": {"P453": [{"datavalue": {"value": {"id": "Q4"}}}]}}]}}
        self.people = {qid: {"id": qid, "labels": {"en": {"value": qid}}} for qid in ("Q2", "Q3", "Q4")}
        self.calls = []

    def lookup(self, endpoint, params):
        self.calls.append(params["action"])
        if params["action"] == "wbsearchentities":
            return {"search": [{"id": "Q1"}]}
        if params["action"] == "wbgetentities":
            return {"entities": {"Q1": self.movie} if params["ids"] == "Q1" else self.people}
        self.fail("unexpected request")

    def studio_lookup(self, *, qid="Q27660145", year=2025, label="Snow White", work="Disney's Snow White",
                      language="en", ambiguous=False, extra=False, missing_id=False):
        # Public studio identity; synthetic transport, credits and release statements.
        from functools import partial
        from src.editorial_cinema import _film_metadata

        statement = ActiveFilmIdentifierTests.claim
        titles = [statement({"language": language, "text": work})]
        if extra:
            titles.append(statement({"language": "en", "text": "Other"}))
        record = {**self.movie, "id": qid, "labels": {"ru": {"value": "Белоснежка"},
                  "en": {"language": "en", "value": label}}, "aliases": {"en": [{"value": "Snow White"}]},
                  "claims": {**self.movie["claims"], "P1476": titles,
                             "P577": [statement({"precision": 11, "time": f"+{year}-03-21T00:00:00Z"})]}}
        if missing_id:
            del record["id"]
        rows = {qid: record}
        if ambiguous:
            rows["Q51"] = {**record, "id": "Q51"}

        def lookup(endpoint, params):
            if params["action"] == "wbsearchentities":
                return {"search": [{"id": key} for key in rows]}
            self.assertEqual(params["action"], "wbgetentities")
            return {"entities": self.people if params["props"] == "labels" else rows}

        return partial(_film_metadata, get_json=lookup)

    def test_studio_release_label_keeps_the_catalogue_binding_and_both_publishers(self):
        from unittest.mock import Mock
        from src.editorial_cinema import review_source_urls, validate_evidence_binding

        plan = {"qid": "Q27660145", "film_title": "Белоснежка", "year": 2025, "original_title": "Snow White",
                "format": "review", "spoilers": False}
        urls = review_source_urls(plan)
        self.assertEqual(len(urls), 2)
        reviews = [CinemaEvidenceContextTests.article(u, str(i), "Snow White (2025)") for i, u in enumerate(urls)]
        for work in ("Disney's Snow White", "Disney’s Snow White"):
            fetch = Mock(return_value=reviews)
            result = evidence({**plan, "sources": urls}, {}, resolver=self.studio_lookup(work=work),
                              fetch=fetch, require_review_sources=2)
            fetch.assert_called_once()
            validate_evidence_binding(plan, result)
            self.assertEqual(result["records"][1:], reviews)
            self.assertEqual(result["film"]["original_title"], "Snow White")
            self.assertEqual(result["film"]["wikidata_work_title"], work)
            self.assertFalse(result["spoilers"])
        with self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
            evidence(plan, {}, resolver=self.studio_lookup(), fetch=lambda *_: reviews[:1], require_review_sources=2)

    def test_studio_pair_does_not_authorize_an_alias_remake_or_ambiguous_record(self):
        conflict = "movie_original_title_conflict"
        for source, change, reason in (
                ({"qid": "Q50"}, {}, "movie_catalog_id_conflict"), ({"year": 2024}, {}, "ambiguous"),
                ({"ambiguous": True}, {}, "ambiguous"), ({"qid": "Q50"}, {"qid": "Q50"}, conflict),
                ({"year": 2024}, {"year": 2024}, conflict), ({"label": "Other"}, {}, conflict),
                ({"language": "ru"}, {}, conflict), ({"extra": True}, {}, conflict),
                ({"missing_id": True}, {}, conflict), ({"work": "Disney's Snow White II"}, {}, conflict),
                ({"label": "Other", "work": "Disney's Other"}, {"original_title": "Other"}, conflict),
                ({}, {"original_title": "White"}, conflict), ({}, {"qid": None}, conflict)):
            plan = {"qid": "Q27660145", "film_title": "Белоснежка", "year": 2025,
                    "original_title": "Snow White", "format": "review", "spoilers": False, **change}
            with self.subTest(source=source, change=change), self.assertRaisesRegex(Blocked, reason):
                evidence(plan, {}, resolver=self.studio_lookup(**source), fetch=self.fail, require_review_sources=2)

    def test_editorial_identity_does_not_depend_on_an_unused_plot_request(self):
        from io import BytesIO
        import json
        from unittest.mock import Mock, patch
        from urllib.parse import parse_qs, urlsplit
        from src.movie_autonomous_research import movie_sources

        def respond(req, timeout):
            uri = urlsplit(req.full_url)
            self.assertEqual(uri.hostname, "www.wikidata.org")
            params = {k: v[0] for k, v in parse_qs(uri.query).items()}
            return BytesIO(json.dumps(self.lookup(uri.hostname, params)).encode())

        def research(endpoint, params):
            if params["action"] == "query":
                return {"query": {"pages": [{"extract": "== Сюжет ==\nНе использовать в обзоре."}]}}
            return self.lookup(endpoint, params)

        full = movie_sources("discover", {"topic": "«Fixture» (2024)"}, get_json=research)
        self.assertEqual(full["documents"][1]["text"], "Не использовать в обзоре.")
        self.calls.clear()
        url = "https://www.paramount.com/fixture"
        plan = {"film_title": "Fixture", "qid": "Q1", "year": 2024, "format": "retelling",
                "spoilers": True, "sources": [url]}
        fetch = Mock(return_value=[{"status": "accessible", "url": url, "text": "Fixture film notes"}])
        with patch("src.movie_autonomous_research.urlopen", side_effect=respond):
            result = evidence(plan, {}, fetch=fetch)
            self.assertEqual(self.calls, ["wbsearchentities", "wbgetentities", "wbgetentities"])
            old = evidence(plan, {}, resolver=lambda *_: full, fetch=fetch)
            self.assertEqual(result, old)
            self.assertEqual(result["format"], "review")
            self.assertFalse(result["spoilers"] or result["detailed_plot_evidence"])
            with self.assertRaisesRegex(Blocked, "film_independent_source_unavailable"):
                evidence(plan, {}, fetch=lambda *_: [])
            del self.movie["sitelinks"]
            with self.assertRaisesRegex(Blocked, "ambiguous"):
                evidence(plan, {}, fetch=self.fail)

    def test_conflicting_or_missing_film_never_reaches_other_sources(self):
        import json
        from src.editorial_cinema import archive_film_identity
        from src.editorial_cinema_sources import wikidata_candidates
        from src.movie_autonomous_research import identity_lines, movie_sources

        original = self.movie
        for fields in ({"id": "Q9"}, {"id": None}, {"missing": ""}, {"invalid": ""}):
            self.movie = {**original, **fields}
            self.calls.clear()
            with self.subTest(fields=fields), self.assertRaises(Blocked):
                movie_sources("discover", {"topic": "«Fixture» (2024)"}, get_json=self.lookup)
            self.assertEqual(self.calls, ["wbsearchentities", "wbgetentities"])
            with self.assertRaisesRegex(Blocked, "film_archive_identity_conflict"):
                archive_film_identity("Q1", self.archive, get_json=self.lookup)
            with self.assertRaisesRegex(Blocked, "movie_catalog_id_conflict"):
                identity_lines("Q1", self.movie, "", [2024], self.lookup)
            self.assertEqual(len(self.calls), 3)
            payload = json.dumps({"entities": {"Q1": self.movie}}).encode()
            self.assertEqual(wikidata_candidates(["Q1"], lambda *args, **kwargs: payload), {})

    def test_conflicting_actor_director_or_role_is_not_credited(self):
        from src.editorial_cinema import archive_film_identity
        from src.movie_autonomous_research import identity_lines

        for qid in self.people:
            with self.subTest(qid=qid):
                row = self.people[qid]
                row["id"] = "Q9"
                _, directors, actors, roles, lines = identity_lines("Q1", self.movie, "", [2024], self.lookup)
                self.assertNotIn(qid, " ".join(lines))
                if qid in ("Q2", "Q3"):
                    with self.assertRaisesRegex(Blocked, "film_metadata_incomplete"):
                        archive_film_identity("Q1", self.archive, get_json=self.lookup)
                if qid in ("Q3", "Q4"):
                    self.assertEqual(roles, [])
                self.assertEqual(directors, [] if qid == "Q2" else ["Q2"])
                self.assertEqual(actors, [] if qid == "Q3" else ["Q3"])
                row["id"] = qid

    def test_legacy_label_map_is_usable_but_new_still_candidates_require_an_id(self):
        import json
        from src.editorial_cinema import archive_film_identity
        from src.editorial_cinema_sources import wikidata_candidates

        del self.movie["id"]
        for row in self.people.values():
            del row["id"]
        film = archive_film_identity("Q1", self.archive, get_json=self.lookup)["film"]
        self.assertEqual((film["directors"], film["cast"]), (["Q2"], ["Q3"]))
        payload = json.dumps({"entities": {"Q1": self.movie}}).encode()
        self.assertEqual(wikidata_candidates(["Q1"], lambda *args, **kwargs: payload), {})


class ArchiveDescriptionBindingTests(unittest.TestCase):
    commons = "https://commons.wikimedia.org/wiki/File:Film_One.webm"
    archive = "https://archive.org/details/film-one"
    description = "A sufficiently long synthetic description for the fixture film."

    def read(self, url, payload, **kwargs):
        import json
        from hashlib import sha256
        from unittest.mock import patch
        from src.editorial_cinema import archive_source_record

        raw = json.dumps(payload).encode()
        with patch("src.editorial_cinema.request", return_value=raw) as fetch:
            try:
                result = archive_source_record(url, **kwargs)
                self.assertEqual(result["body_sha256"], sha256(raw).hexdigest())
                return result
            finally:
                fetch.assert_called_once()

    def test_commons_description_requires_one_matching_file_and_one_record(self):
        info = {"extmetadata": {"ImageDescription": {"value": self.description},
                                "LicenseShortName": {"value": "Public domain"}}}
        page = {"ns": 6, "title": "File:Film One.webm", "imageinfo": [info]}
        for url in (self.commons, self.commons.replace("_", "%20")):
            result = self.read(url, {"query": {"pages": [page]}})
            self.assertEqual(result["url"], url)
            self.assertIn(self.description, result["text"])
        for pages in ([{**page, "title": "File:Other.webm"}], [page, page], [{**page, "ns": 0}],
                      [{**page, "imageinfo": [info, info]}], [{**page, "missing": ""}], [], [None]):
            with self.subTest(pages=pages), self.assertRaisesRegex(Blocked, "film_archive_identity_conflict"):
                self.read(self.commons, {"query": {"pages": pages}})

    def test_selected_commons_frames_must_all_point_to_the_rechecked_original(self):
        asset = "https://upload.wikimedia.org/wikipedia/commons/a/a1/Film_One.webm"
        info = {"url": asset, "descriptionurl": self.commons, "size": 1200, "mime": "video/webm",
                "extmetadata": {"ImageDescription": {"value": self.description},
                                "LicenseShortName": {"value": "Public domain"}}}
        page = {"ns": 6, "title": "File:Film One.webm", "imageinfo": [info]}
        payload = {"query": {"pages": [page]}}
        row = {"license": "Public domain", "asset_url": asset,
               "license_url": "https://commons.wikimedia.org/wiki/Commons:Licensing#Public_domain"}
        equivalent = {**row, "asset_url": asset.replace("_", "%20")}
        result = self.read(self.commons, payload, expected_rights=[row, equivalent])
        self.assertIn(self.description, result["text"])
        for bad in (None, asset.replace("One", "Two"), asset.replace("/a/a1/", "/b/b2/"),
                    asset.replace("upload.", "commons."), asset + "?preview=1", asset + "#other"):
            with self.subTest(bad=bad), self.assertRaisesRegex(Blocked, "film_archive_asset_unavailable"):
                rows = [row] * 6 + [{**row, "asset_url": bad}]
                self.read(self.commons, payload, expected_rights=rows)

    def test_archive_description_requires_matching_movie_identifier(self):
        data = {"identifier": "film-one", "title": "Film One", "mediatype": "movies",
                "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/",
                "description": self.description}
        self.assertIn(self.description, self.read(self.archive, {"metadata": data})["text"])
        for delta in ({"identifier": "other"}, {"identifier": None}, {"mediatype": "texts"}):
            with self.subTest(delta=delta), self.assertRaisesRegex(Blocked, "film_archive_identity_conflict"):
                self.read(self.archive, {"metadata": {**data, **delta}})

    def test_rights_are_rechecked_before_use_not_only_on_the_original_lookup(self):
        for delta in ({"Restrictions": {"value": "Restricted"}}, {"AttributionRequired": {"value": "true"}},
                      {"LicenseShortName": None}, {"LicenseUrl": {"value": "https://example.invalid"}}):
            meta = {"ImageDescription": {"value": self.description}, "LicenseShortName": {"value": "Public domain"},
                    **delta}
            page = {"ns": 6, "title": "File:Film One.webm", "imageinfo": [{"extmetadata": meta}]}
            with self.subTest(delta=delta), self.assertRaisesRegex(Blocked, "film_archive_rights_conflict"):
                self.read(self.commons, {"query": {"pages": [page]}})
        approved = {"license": "Public Domain Mark", "license_url": "https://creativecommons.org/publicdomain/mark/1.0/",
                    "asset_url": "https://archive.org/download/film-one/Full.mp4"}
        files = [{"name": "Full.mp4", "size": "1700"}]
        data = {"identifier": "film-one", "title": "Film One", "mediatype": "movies", "description": self.description}
        for url in (None, "https://creativecommons.org/licenses/by/4.0/", "https://creativecommons.org/publicdomain/zero/1.0/"):
            with self.subTest(url=url), self.assertRaisesRegex(Blocked, "film_archive_rights_conflict"):
                payload = {"metadata": {**data, "licenseurl": url}, "files": files}
                self.read(self.archive, payload, expected_rights=(approved,))
        data["licenseurl"] = approved["license_url"]
        result = self.read(self.archive, {"metadata": data, "files": files}, expected_rights=(approved,))
        self.assertIn(self.description, result["text"])

    def test_unstated_or_retired_link_cannot_bind_a_film_to_either_archive(self):
        from src.editorial_cinema import archive_film_identity

        for field, url, name in (("P10", self.commons, "Film One.webm"), ("P724", self.archive, "film-one")):
            for rank, kind in (("deprecated", "value"), ("unknown", "value"),
                               ("normal", "novalue"), ("normal", "somevalue")):
                claims = {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q11424"}}}}],
                          field: [{"rank": rank, "mainsnak": {"snaktype": kind, "datavalue": {"value": name}}}]}
                payload = {"entities": {"Q1": {"id": "Q1", "claims": claims, "labels": {"en": {"value": "Fixture"}}}}}
                with self.subTest(field=field, rank=rank, kind=kind), self.assertRaisesRegex(
                        Blocked, "film_archive_identity_conflict"):
                    archive_film_identity("Q1", {"source_page": url, "original_title": "Fixture"},
                                          get_json=lambda *_: payload)


class CinemaEvidenceContextTests(unittest.TestCase):
    """The author receives a catalogue record and at most two editorial excerpts."""
    @staticmethod
    def article(url, label="A", title="Synthetic Fixture"):
        from src.editorial_memory import digest

        text = f"{title}: {label}. " + "fixture " * 158
        return {"url": url, "status": "accessible", "text": text, "body_sha256": digest(text)}

    def select(self, rows, *, detailed=False, depth=2, fetch=None):
        title, qid = "Synthetic Fixture", "Q81234567"
        plan = {"film_title": title, "original_title": title, "qid": qid, "year": 2024,
                "format": "retelling" if detailed else "review", "spoilers": detailed,
                "sources": [row["url"] for row in rows]}
        identity = {"film": {"qid": qid, "title": title, "original_title": title,
                             "years": [2024], "cast": ["Actor"], "directors": ["Director"]},
                    "documents": [{"url": "https://www.wikidata.org/wiki/" + qid, "text": "Catalogue"}]}
        registry = {qid: {"plot_sources": [{"url": url, "reviewed": True, "version_year": 2024,
                                           "kind": "complete_plot"} for url in plan["sources"]]}} if detailed else {}
        return evidence(plan, registry, resolver=lambda *_: identity, fetch=fetch or (lambda *_: rows),
                        require_review_sources=depth)

    def test_second_publisher_reaches_the_actual_writer_window_without_expanding_it(self):
        from src.editorial_review import source_context

        rows = [self.article(f"https://www.rogerebert.com/reviews/{i}", str(i)) for i in range(4)]
        rows.append(self.article("https://www.paramount.com/fixture", "B"))
        for detailed in (False, True):
            with self.subTest(detailed=detailed):
                result = self.select(rows, detailed=detailed)
                self.assertIs(result["spoilers"], detailed)
                self.assertEqual(result["records"][1:3], [rows[0], rows[4]])
                self.assertLessEqual(len(result["records"]), 6 if detailed else 5)
                context = source_context(result["records"])
                self.assertIn("S3 " + rows[4]["url"], context)
                self.assertNotIn(rows[1]["url"], context)
                self.assertNotIn("S4 ", context)

    def test_publisher_aliases_and_byte_identical_mirrors_never_unlock_spoilers(self):
        a = self.article("https://www.paramount.com/one", "A")
        for b in (self.article("https://paramount.com/two", "B"),
                  self.article("https://press.paramount.com/two", "B"),
                  self.article("https://www.rogerebert.com/reviews/one", "A")):
            with self.subTest(url=b["url"]):
                with self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
                    self.select([a, b])
                result = self.select([a, b], detailed=True, depth=0)
                self.assertEqual(result["format"], "review")
                self.assertFalse(result["spoilers"])
                self.assertFalse(result["detailed_plot_evidence"])

    def test_syndicated_text_with_different_markup_does_not_authorize_spoilers_or_two_reviews(self):
        from src.editorial_memory import digest

        a = self.article("https://www.paramount.com/first", "A")
        b = self.article("https://www.rogerebert.com/reviews/other", "A")
        b.update(body_sha256=digest("other page template"), text=b["text"].replace(" ", "   "))
        with self.assertRaisesRegex(Blocked, "cinema_review_excerpt_duplicate"):
            self.select([a, b])
        with self.assertRaisesRegex(Blocked, "cinema_review_excerpt_duplicate"):
            self.select([a, b], detailed=True)
        for depth in (0, 1):
            result = self.select([a, b], detailed=True, depth=depth)
            self.assertEqual(result["format"], "review")
            self.assertFalse(result["spoilers"])
        c = self.article("https://www.rogerebert.com/reviews/third", "B")
        for detailed in (False, True):
            result = self.select([a, b, c], detailed=detailed)
            self.assertEqual(result["records"][1:3], [a, c])
            self.assertIs(result["spoilers"], detailed)

    def test_newly_held_pair_never_starts_an_extra_lookup_or_a_paid_replacement(self):
        from unittest.mock import Mock, patch
        from src.editorial_routerai_two_articles import cinema_evidence_with_replacement

        a = self.article("https://www.paramount.com/first", "A")
        b = self.article("https://www.rogerebert.com/reviews/other", "B")
        b["text"] = a["text"]
        rows = [a, b]
        fetch = Mock(return_value=rows)
        checkpoints = Mock(mode="autonomous", next_stage="plan")
        checkpoints.read.return_value = None
        checkpoints.cinema_evidence.side_effect = lambda *_: self.select(rows, detailed=True, fetch=fetch)
        spend = Mock()
        with (patch("src.editorial_cinema.review_source_urls", side_effect=AssertionError("extra lookup")),
              self.assertRaisesRegex(Blocked, "cinema_review_excerpt_duplicate")):
            cinema_evidence_with_replacement(spend, checkpoints, {"qid": "Q1"}, [{"qid": "Q2"}], {},
                                             Mock(), [], 0, enabled=True)
        fetch.assert_called_once()
        checkpoints.cinema_unused_options.assert_not_called()
        checkpoints.save.assert_not_called()
        spend.chat.assert_not_called()

    def test_a_difference_just_outside_the_writer_window_does_not_confirm_a_second_plot_source(self):
        for depth, limit in ((0, 2000), (1, 6000), (2, 6000)):
            for length in (limit - 1, limit):
                a = self.article("https://www.paramount.com/first", "A")
                b = self.article("https://www.rogerebert.com/reviews/other", "B")
                shared = "Synthetic Fixture. ".ljust(length, "x")
                a["text"], b["text"] = shared + "A", shared + "B"
                with self.subTest(depth=depth, length=length):
                    if depth == 2 and length == limit:
                        with self.assertRaisesRegex(Blocked, "cinema_review_excerpt_duplicate"):
                            self.select([a, b], detailed=True, depth=depth)
                    else:
                        result = self.select([a, b], detailed=True, depth=depth)
                        self.assertIs(result["spoilers"], length < limit)

    def test_title_only_after_the_excerpt_never_unlocks_a_plot_or_an_extra_request(self):
        from unittest.mock import Mock, patch
        from src.editorial_routerai_two_articles import CINEMA_SOURCE_BLOCKERS

        self.assertNotIn("cinema_review_title_outside_excerpt", CINEMA_SOURCE_BLOCKERS)
        for depth, limit in ((0, 2000), (1, 6000), (2, 6000)):
            a = self.article("https://www.paramount.com/first", "A")
            b = self.article("https://www.rogerebert.com/reviews/other", "B")
            b["text"] = ("Another movie. " * 480)[:limit] + " Synthetic Fixture. Footer."
            c = self.article("https://www.rogerebert.com/reviews/third", "C")
            fetch = Mock(return_value=[a, b])
            with self.subTest(depth=depth), patch("src.editorial_cinema.review_source_urls",
                                                  return_value=["https://www.bbc.com/extra"]):
                if depth == 2:
                    with self.assertRaisesRegex(Blocked, "cinema_review_title_outside_excerpt"):
                        self.select([a, b], detailed=True, depth=depth, fetch=fetch)
                else:
                    review = self.select([a, b], detailed=True, depth=depth, fetch=fetch)
                    self.assertFalse(review["spoilers"])
                    self.assertEqual(review["records"][1:], [a])
                fetch.assert_called_once()
                complete = self.select([a, b, c], detailed=True, depth=depth)
                self.assertTrue(complete["spoilers"])
                self.assertEqual(complete["records"][1:], [a, c])

    def test_wrong_edition_in_an_excerpt_never_counts_as_a_second_publisher(self):
        from unittest.mock import Mock, patch
        from src.editorial_routerai_two_articles import CINEMA_SOURCE_BLOCKERS

        self.assertNotIn("cinema_review_title_outside_excerpt", CINEMA_SOURCE_BLOCKERS)
        a = self.article("https://www.paramount.com/first", "A")
        b = self.article("https://www.rogerebert.com/reviews/other", "B")
        c = self.article("https://www.rogerebert.com/reviews/third", "C")
        name = "Synthetic Fixture"
        for depth, limit in ((0, 2000), (1, 6000), (2, 6000)):
            for suffix in (" (2001)", " [ 2001 ]", " (2001 film)", " [Фильм, ２００１]",
                           " II (2024)", " 2 (2024)", ": Part II (2024)", " II (2024 movie)"):
                # The correct mention after the excerpt cannot repair a title
                # whose explicit edition falls just beyond the boundary.
                for pad in ("", "Another movie. ".ljust(limit - len(name))):
                    b["text"] = pad + name + suffix + (" plot." * 1100) + name + " (2024)"
                    fetch = Mock(return_value=[a, b])
                    with self.subTest(depth=depth, suffix=suffix, edge=bool(pad)), patch(
                            "src.editorial_cinema.review_source_urls", return_value=["https://www.bbc.com/extra"]):
                        if depth == 2:
                            with self.assertRaisesRegex(Blocked, "cinema_review_title_outside_excerpt"):
                                self.select([a, b], detailed=True, depth=depth, fetch=fetch)
                        else:
                            result = self.select([a, b], detailed=True, depth=depth, fetch=fetch)
                            self.assertFalse(result["spoilers"])
                            self.assertEqual(result["records"][1:], [a])
                        fetch.assert_called_once()
                        result = self.select([a, b, c], detailed=True, depth=depth)
                        self.assertTrue(result["spoilers"])
                        self.assertEqual(result["records"][1:], [a, c])

    def test_registered_review_and_numbered_title_keep_the_correct_occurrence(self):
        from unittest.mock import patch
        from src.editorial_cinema import _title_in_window, cinema_search_key

        a = self.article("https://www.paramount.com/first", "A")
        b = self.article("https://www.rogerebert.com/reviews/other", "B", "Synthetic Fixture (2001)")
        with patch("src.editorial_cinema.review_source_urls", return_value=[b["url"]]):
            with self.assertRaisesRegex(Blocked, "cinema_review_title_outside_excerpt"):
                self.select([a], fetch=lambda urls, _: [r for r in (a, b) if r["url"] in urls])
        for label in ("Synthetic Fixture (2024)", "Synthetic Fixture © (2001)", "Synthetic Fixture (2024 film)",
                      "Synthetic Fixture (2001 votes)", "Synthetic Fixture (фильм, 2024)",
                      "Synthetic Fixture (2001 film) vs. Synthetic Fixture (фильм, 2024)",
                      "Synthetic Fixture 3 times", "Synthetic Fixture (2001) vs. Synthetic Fixture (2024)"):
            with self.subTest(label=label):
                result = self.select([a, self.article(b["url"], "B", label)], detailed=True)
                self.assertTrue(result["spoilers"])
        for title in ("North II", "North 2", "North (2001)", "North 2049"):
            self.assertTrue(_title_in_window(title + " (2024)", [cinema_search_key(title)], 6000, year=2024))
            self.assertFalse(_title_in_window(title + " (1998)", [cinema_search_key(title)], 6000, year=2024))

    def test_cutoff_cannot_create_a_complete_title_that_only_occurs_later(self):
        a = self.article("https://www.paramount.com/first", "A")
        b = self.article("https://www.rogerebert.com/reviews/other", "B")
        title = "Synthetic Fixture"
        for suffix in ("s", "ⓢ", "2", "\u0301", ".", " "):
            b["text"] = "Review ".ljust(6000 - len(title)) + title + suffix + " Footer: " + title
            with self.subTest(suffix=suffix):
                if suffix in (".", " "):
                    self.assertEqual(self.select([a, b])["records"][1:3], [a, b])
                else:
                    with self.assertRaisesRegex(Blocked, "cinema_review_title_outside_excerpt"):
                        self.select([a, b])

    def test_registered_reviews_also_need_the_title_in_the_excerpt(self):
        from unittest.mock import patch

        a = self.article("https://www.paramount.com/first", "A")
        b = self.article("https://www.rogerebert.com/reviews/registered", "B")
        b["text"] = "Other story. " * 500 + "Synthetic Fixture"
        with patch("src.editorial_cinema.review_source_urls", return_value=[b["url"]]):
            def fetch(urls, _):
                return [r for r in (a, b) if r["url"] in urls]

            with self.assertRaisesRegex(Blocked, "cinema_review_title_outside_excerpt"):
                self.select([a], fetch=fetch)
            with self.assertRaisesRegex(Blocked, "cinema_review_title_outside_excerpt"):
                self.select([], depth=1, fetch=fetch)
            self.assertEqual(self.select([a], depth=1, fetch=fetch)["records"][1:], [a])

    def test_a_valid_pair_survives_an_earlier_syndicated_copy(self):
        first = self.article("https://www.paramount.com/one", "A")
        second = self.article("https://paramount.com/two", "B")
        mirror = self.article("https://www.rogerebert.com/reviews/one", "A")
        result = self.select([first, second, mirror])
        self.assertEqual(result["records"][1:], [second, mirror])

    def test_catalogue_and_submitted_urls_are_read_once_even_after_a_refusal(self):
        from unittest.mock import patch

        a = self.article("https://www.paramount.com/one", "A")
        b = self.article("https://www.rogerebert.com/reviews/two", "B")
        stopped = {"url": "https://www.bbc.com/refused", "status": "unavailable"}
        source = {r["url"]: r for r in (a, stopped, b)}
        calls = []

        def fetch(urls, _domains):
            calls.extend(urls)
            return [source[url] for url in urls]

        with patch("src.editorial_cinema.review_source_urls", return_value=list(source)):
            result = self.select([a, stopped], fetch=fetch)
        self.assertEqual(calls, list(source))
        self.assertEqual(result["records"][1:], [a, b])

    def test_review_fallback_respects_only_explicit_refusals_for_the_current_verification(self):
        from unittest.mock import patch
        from src.editorial_http import provider_http_error

        title = "Synthetic Fixture"
        film = {"title": title, "original_title": title, "qid": "Q81234567", "years": [2024],
                "cast": ["Actor"], "directors": ["Director"]}
        identity = {"film": film, "documents": [{"url": "https://www.wikidata.org/wiki/Q81234567",
                                                 "text": "Catalogue"}]}
        host = "https://www.paramount.com/"
        plan = {"film_title": title, "year": 2024, "format": "review", "spoilers": False,
                "sources": [host + "submitted"]}
        registered = [host + "registered", "https://www.rogerebert.com/story", "https://www.bbc.com/movie"]

        for code in (401, 402, 403, 429, 404):
            def request(url, *_args, **_kwargs):
                if url.startswith(host):
                    raise provider_http_error(code)
                return ("<p>" + self.article(url, url)["text"] + "</p>").encode()

            with self.subTest(code=code), patch("src.editorial_review.request", side_effect=request) as get, \
                    patch("src.editorial_cinema.review_source_urls", return_value=registered):
                for _ in range(2):
                    result = evidence(plan, {}, resolver=lambda *_: identity, require_review_sources=2)
                    self.assertEqual([r["url"] for r in result["records"][1:3]], registered[1:])
                    self.assertFalse(result["spoilers"])
                expected = plan["sources"] + (registered if code == 404 else registered[1:])
                self.assertEqual([call.args[0] for call in get.call_args_list], expected * 2)

    def test_registered_urls_keep_the_existing_five_page_limit(self):
        from src.editorial_cinema import review_sources

        rows = [self.article(f"https://www.rogerebert.com/reviews/{i}", str(i)) for i in range(7)]
        film = {"qid": "Q1", "original_title": "Synthetic Fixture", "year": 2024}
        registry = {"Q1": {**film, "urls": [r["url"] for r in rows]}}
        calls = []

        def fetch(urls, _domains):
            calls.extend(urls)
            return [r for r in rows if r["url"] in urls]

        self.assertEqual(review_sources(film, fetch=fetch, registry=registry, prefetched=rows[:2]), rows[:5])
        self.assertEqual(calls, [r["url"] for r in rows[2:5]])

    def test_title_match_is_by_complete_words_not_substrings_or_empty_normalization(self):
        from src.editorial_cinema import review_sources

        a = self.article("https://www.paramount.com/one", "A")
        b = self.article("https://www.rogerebert.com/reviews/two", "B", "Synthetic Fixtures")
        with self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
            self.select([a, b])
        self.assertEqual(self.select([a, b], depth=1)["records"][1:], [a])
        for title, wrong, valid in (("Synthetic Fixture", "Synthetic Fixtures", "SYNTHETIC: Fixture"),
                                    ("Белый клён", "Белый кленок", "БЕЛЫЙ КЛЕН"),
                                    ("映画", "別物", "映画"), ("कला", "कली", "कला"),
                                    ("Été", "Té", "E\u0301te\u0301")):
            with self.subTest(title=title):
                film = {"qid": "Q1", "original_title": title, "year": 2024}
                registry = {"Q1": {**film, "urls": [a["url"], b["url"]]}}
                rows = [{**a, "text": f"{wrong} (2024)"}, {**b, "text": f"«{valid}» (2024)"}]
                self.assertEqual(review_sources(film, fetch=lambda *_: rows, registry=registry), rows[1:])

    def test_distinct_title_marks_do_not_supply_a_second_plot_publisher(self):
        from unittest.mock import Mock, patch

        name, wrong = "नई कला", "नई कली"
        urls = ["https://www.paramount.com/fixture", "https://www.rogerebert.com/reviews/fixture"]
        plan = {"film_title": name, "original_title": name, "qid": "Q1", "year": 2024,
                "sources": urls, "format": "retelling", "spoilers": True}
        identity = {"film": {"qid": "Q1", "title": name, "original_title": name, "years": [2024],
                             "cast": ["Actor"], "directors": ["Director"]},
                    "documents": [{"url": "https://www.wikidata.org/wiki/Q1", "text": "Metadata"}]}
        registry = {"Q1": {"plot_sources": [{"url": url, "reviewed": True, "version_year": 2024,
                                              "kind": "complete_plot"} for url in urls]}}
        one = self.article(urls[0], "A", name)
        for title in (name, wrong):
            fetch = Mock(return_value=[one, self.article(urls[1], "B", title)])
            result = evidence(plan, registry, resolver=lambda *_: identity, fetch=fetch)
            self.assertIs(result["spoilers"], title == name)
            self.assertEqual(len(result["records"]), 3 if title == name else 2)
            fetch.assert_called_once()
        with patch("src.editorial_cinema.review_source_urls", return_value=["https://www.paramount.com/other"]):
            for depth in (1, 2):
                fetch = Mock(return_value=[one, self.article(urls[1], "B", wrong)])
                if depth == 2:
                    with self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
                        evidence(plan, registry, resolver=lambda *_: identity, fetch=fetch, require_review_sources=depth)
                else:
                    result = evidence(plan, registry, resolver=lambda *_: identity, fetch=fetch, require_review_sources=depth)
                    self.assertEqual(result["records"][1:], [one])
                    self.assertFalse(result["spoilers"])
                fetch.assert_called_once()
        with self.assertRaisesRegex(Blocked, "movie_original_title_conflict"):
            evidence({**plan, "original_title": wrong}, registry, resolver=lambda *_: identity, fetch=self.fail)

    def test_gallery_and_catalogue_metadata_are_not_independent_editorial_text(self):
        a = self.article("https://www.paramount.com/one", "A")
        for extra in (self.article("https://press.disney.co.uk/Gallery/fixture", "B"),
                      {**self.article("https://www.rogerebert.com/reviews/one", "B"),
                       "kind": "archive_media_metadata"}):
            with self.subTest(url=extra["url"]), self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
                self.select([a, extra])


    def test_disney_branded_republications_are_not_two_independent_evidence_records(self):
        press = self.article("https://press.disney.co.uk/press-kit/fixture", "Regional credits and same plot")
        independent = self.article("https://www.rogerebert.com/reviews/fixture", "Separate critical reading")
        editions = [self.article("https://www.20thcenturystudios.com/movies/fixture", "Studio blurb"),
                    self.article("https://press.searchlightpictures.com/fixture", "Publicity kit"),
                    self.article("https://www.searchlightpictures.com/fixture", "Territory film page")]
        for variant in editions:
            self.assertNotEqual(press["body_sha256"], variant["body_sha256"])
            self.assertNotEqual(press["text"], variant["text"])
            for pair in ([press, variant], [variant, press]):
                with self.subTest(publisher=variant["url"], first=pair[0]["url"]):
                    with self.assertRaisesRegex(Blocked, "cinema_review_publisher_not_independent"):
                        self.select(pair)
                    with self.assertRaisesRegex(Blocked, "cinema_review_publisher_not_independent"):
                        self.select(pair, detailed=True)
                    historical = self.select(pair, detailed=True, depth=0)
                    self.assertFalse(historical["spoilers"])
                    self.assertEqual(self.select(pair + [independent])["records"][1:3], [pair[0], independent])
        with self.assertRaisesRegex(Blocked, "cinema_review_publisher_not_independent"):
            self.select(editions[:2])
        # The existing same-imprint test still has its ordinary depth outcome.
        same_origin = self.article("https://www.searchlightpictures.com/other/fixture", "Second studio page")
        with self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
            self.select([editions[1], same_origin])

    def assert_source_hold_without_spend(self, rows, reason, *, depth, detailed):
        from unittest.mock import Mock, patch
        from src.editorial_routerai_two_articles import cinema_evidence_with_replacement

        option = {"qid": "Q2", "title": "Replacement", "original_title": "Replacement", "year": 2024}
        alternative = {"film": {**option, "years": [2024]}, "format": "review", "spoilers": False,
                       "records": [self.article("https://www.wikidata.org/wiki/Q2"), rows[0]]}
        reader = Mock(return_value=rows)
        checkpoints = Mock(mode="autonomous", next_stage="plan")
        checkpoints.read.return_value = None
        checkpoints.cinema_evidence.side_effect = lambda *_: self.select(rows, depth=depth,
                                                                         detailed=detailed, fetch=reader)
        checkpoints.cinema_unused_options.return_value = [option]
        verify = Mock(return_value=alternative)
        spend = Mock()
        spend.chat.side_effect = AssertionError("unexpected paid correction")
        with (patch("src.editorial_cinema.review_source_urls", return_value=[]),
              self.assertRaisesRegex(Blocked, reason)):
            cinema_evidence_with_replacement(spend, checkpoints, {"qid": "Q1"}, [option], {},
                                             verify, [], 0, enabled=True)
        reader.assert_called_once()
        checkpoints.read.assert_called_once_with("inputs/cinema-source-replacement.json")
        verify.assert_not_called()
        checkpoints.cinema_unused_options.assert_not_called()
        checkpoints.save.assert_not_called()
        spend.chat.assert_not_called()

    def test_new_source_mismatch_does_not_dispatch_an_alternative_paid_plan(self):
        press = self.article("https://press.disney.co.uk/press-kit/fixture", "Local layout")
        imprint = self.article("https://www.20thcenturystudios.com/movies/fixture", "Studio layout")
        media = self.article("https://press.disney.co.uk/fixture-assets", "Carousel controls")
        review = self.article("https://www.theguardian.com/film/fixture", "Signed critique")
        for reason, rows, depths in (("cinema_review_publisher_not_independent", [press, imprint], (2,)),
                                     ("cinema_review_media_not_independent", [review, media], (2,)),
                                     ("cinema_review_media_not_independent", [media], (1, 2))):
            for depth in depths:
                for detailed in (False, True):
                    with self.subTest(reason=reason, depth=depth, detail=detailed):
                        self.assert_source_hold_without_spend(rows, reason, depth=depth, detailed=detailed)

    def test_new_family_and_media_holds_do_not_weaken_outside_excerpt_or_wrong_edition(self):
        from src.editorial_memory import digest

        press = self.article("https://press.disney.co.uk/press-kit/fixture", "Local layout")
        review = self.article("https://www.theguardian.com/film/fixture", "Signed critique")
        for url, peer in (("https://www.20thcenturystudios.com/movies/fixture", press),
                          ("https://press.disney.co.uk/fixture-assets", review)):
            for text in ("Other material. " * 480 + "Synthetic Fixture",
                         self.article(url, "Another version", "Synthetic Fixture (2001 film)")["text"]):
                source = {**self.article(url), "text": text, "body_sha256": digest(text)}
                for detailed in (False, True):
                    with self.subTest(url=url, outside=len(text) > 6000, detail=detailed):
                        self.assert_source_hold_without_spend([peer, source], "cinema_review_title_outside_excerpt",
                                                              depth=2, detailed=detailed)

    def test_registered_media_is_diagnosed_but_never_returned_with_a_valid_review_pair(self):
        from unittest.mock import patch

        media = self.article("https://press.disney.co.uk/fixture-assets", "Carousel")
        review = self.article("https://www.theguardian.com/film/fixture", "Signed critique")
        press = self.article("https://movies.disney.com/fixture", "Studio synopsis")

        def fetch(urls, _domains):
            return [row for row in (media, review, press) if row["url"] in urls]

        with patch("src.editorial_cinema.review_source_urls", return_value=[media["url"]]):
            with self.assertRaisesRegex(Blocked, "cinema_review_media_not_independent"):
                self.select([review], fetch=fetch)
            result = self.select([review, press], fetch=fetch)
            self.assertEqual(result["records"][1:], [review, press])

    def test_snow_white_registered_disney_and_guardian_remain_independent(self):
        from unittest.mock import Mock
        from src.editorial_cinema import review_source_urls, validate_evidence_binding

        title, qid = "Snow White", "Q27660145"
        plan = {"film_title": title, "original_title": title, "qid": qid, "year": 2025,
                "format": "review", "spoilers": False, "sources": []}
        identity = {"film": {"qid": qid, "title": title, "original_title": "Disney’s Snow White",
                             "years": [2025], "cast": ["Rachel Zegler"], "directors": ["Marc Webb"]},
                    "verified_english_titles": (title, "Disney’s Snow White"),
                    "documents": [{"url": "https://www.wikidata.org/wiki/" + qid, "text": "Test film metadata"}]}
        urls = [
            "https://movies.disney.com/snow-white-2025",
            "https://www.theguardian.com/film/2025/mar/19/snow-white-review-live-action-musical-rachel-zegler-gal-gadot",
        ]
        self.assertEqual(review_source_urls(plan), urls)
        rows = [self.article(url, label, title) for url, label in zip(urls, ("Studio", "Independent"))]
        reader = Mock(side_effect=lambda requested, _: [r for r in rows if r["url"] in requested])
        result = evidence(plan, {}, resolver=lambda *_: identity, fetch=reader, require_review_sources=2)
        self.assertFalse(result["spoilers"])
        self.assertEqual(result["records"][1:], rows)
        self.assertEqual([call.args[0] for call in reader.call_args_list], [[], urls])
        validate_evidence_binding(plan, result)

    def test_regional_photo_grids_and_repeated_alts_are_not_editorial_proof(self):
        from unittest.mock import Mock
        from src.editorial_cinema import DISNEY_PRESS, STUDIO_DOMAINS
        from src.editorial_review import sources

        text = (
            "<h1>Synthetic Fixture Assets</h1><p>" + "public gallery interface " * 22 + "</p>"
            + '<img alt="REPEATED PHOTO LABEL" src="https://unused.invalid/scene.jpg">' * 11
        ).encode()
        reader = Mock(return_value=text)
        other = self.article("https://www.rogerebert.com/reviews/fixture", "Independent review")
        for url in ("https://press.disney.co.uk/fixture-assets",
                    "https://press.disney.co.uk/FIXTURE%2DAssets/?view=media",
                    "https://press.disney.co.uk/gallery/fixture"):
            with self.subTest(url=url):
                row = sources([url], (*STUDIO_DOMAINS, DISNEY_PRESS), reader=reader)[0]
                self.assertEqual(row["status"], "accessible")
                self.assertNotIn("REPEATED PHOTO LABEL", row["text"])
                reason = ("cinema_review_source_depth_missing" if "/gallery/" in url
                          else "cinema_review_media_not_independent")
                with self.assertRaisesRegex(Blocked, reason):
                    self.select([other, row])
        for url in ("https://www.disney.sg/movies/fixture",
                    "https://www.disney.id/movies/fixture"):
            with self.subTest(url=url):
                reader.reset_mock()
                regional = sources([url], (*STUDIO_DOMAINS, DISNEY_PRESS), reader=reader)[0]
                self.assertEqual(regional["status"], "unavailable")
                reader.assert_not_called()
                with self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
                    self.select([other, self.article(url, "Regional copy")])
        # A real press release inside a press-kit path is not a standalone carousel.
        control = self.article("https://press.disney.co.uk/press-kit/fixture-assets", "Text press kit")
        self.assertEqual(self.select([other, control])["records"][1:3], [other, control])


class CinemaReleaseTests(unittest.TestCase):
    def test_catalog_excludes_unconfirmed_and_future_releases(self):
        future = date.today() + timedelta(days=20)
        plan = {"film_title": "Тест фильма", "year": future.year,
                "format": "review", "spoilers": False}
        identity = {"film": {"years": [future.year], "directors": ["Director"], "cast": ["Cast"],
                             "release_dates": [future.isoformat()]}}
        with self.assertRaisesRegex(Blocked, "film_release_not_confirmed"):
            evidence(plan, {}, resolver=lambda *_: identity)

    def test_original_release_boundary_and_rerelease(self):
        from unittest.mock import Mock

        plan = {"film_title": "Synthetic fixture", "year": 1998,
                "format": "review", "spoilers": False}
        resolver = Mock()
        with self.assertRaisesRegex(Blocked, "film_original_release_before_minimum"):
            evidence(plan, {}, resolver=resolver)
        resolver.assert_not_called()

        plan["year"] = 1999
        film = {"qid": "Q1", "title": "Synthetic fixture", "original_title": "Synthetic fixture",
                "years": [1999, 1998], "directors": ["Director"], "cast": ["Cast"]}
        resolver.return_value = {"film": film, "documents": [{"text": "Synthetic catalogue fixture"}]}
        source = {"url": "https://www.paramount.com/fixture", "status": "accessible",
                  "text": "Independent source fixture about Synthetic fixture"}
        fetch = Mock(return_value=[source])
        with self.assertRaisesRegex(Blocked, "film_original_release_before_minimum"):
            evidence(plan, {}, resolver=resolver, fetch=fetch)
        fetch.assert_not_called()

        film["years"] = [2025, 1999]
        self.assertEqual(evidence(plan, {}, resolver=resolver, fetch=fetch)["film"]["year"], 1999)
        with self.assertRaisesRegex(Blocked, "film_original_release_year_mismatch"):
            evidence({**plan, "year": 2025}, {}, resolver=resolver, fetch=fetch)

    def test_synthetic_film_requires_independent_source_and_limits_plot_detail(self):
        plan = {"film_title": "Synthetic fixture", "year": 1999, "format": "retelling",
                "spoilers": True, "sources": ["https://www.paramount.com/fixture"]}
        film = {"qid": "Q1", "title": "Synthetic fixture", "original_title": "Synthetic fixture",
                "years": [1999], "cast": ["Actor"], "directors": ["Director"]}
        def resolve(*_):
            return {"film": film, "documents": [{"text": "Synthetic catalogue fixture"}]}
        source = {"status": "accessible", "url": plan["sources"][0],
                  "text": "Independent source fixture about Synthetic fixture"}
        result = evidence(plan, {}, resolver=resolve, fetch=lambda *_: [source])
        self.assertEqual(result["format"], "review")
        self.assertFalse(result["spoilers"])
        self.assertFalse(result["detailed_plot_evidence"])
        with self.assertRaisesRegex(Blocked, "film_independent_source_unavailable"):
            evidence(plan, {}, resolver=resolve, fetch=lambda *_: [])

    def test_release_date_requires_day_precision_and_valid_calendar(self):
        def claim(value, precision, rank="normal"):
            return {"rank": rank, "mainsnak": {"datavalue": {"value": {"time": value, "precision": precision}}}}
        entity = {"claims": {"P577": [claim("+1998-06-05T00:00:00Z", 11),
            claim("+1998-00-00T00:00:00Z", 9), claim("+1998-02-30T00:00:00Z", 11),
            claim("+1998-06-04T00:00:00Z", 11, "deprecated")]}}
        self.assertEqual(release_dates(entity), ["1998-06-05"])
        self.assertEqual(release_years(entity), [1998, 1998, 1998])

    def test_strict_review_requires_editorial_text_beyond_the_photo_gallery(self):
        gallery = "https://press.disney.co.uk/gallery/synthetic-fixture"
        review = "https://www.rogerebert.com/reviews/synthetic-fixture"
        plan = {"film_title": "Synthetic fixture", "year": 2024, "format": "review",
                "spoilers": False, "sources": [gallery, review]}
        identity = {"film": {"qid": "Q1", "title": "Synthetic fixture", "original_title": "Synthetic fixture",
                             "years": [2024], "directors": ["Director"], "cast": ["Cast"]},
                    "documents": [{"text": "Synthetic catalogue fixture"}]}
        gallery_record = {"status": "accessible", "url": gallery, "text": "Synthetic fixture gallery"}
        review_record = {"status": "accessible", "url": review, "text": "Synthetic fixture review"}
        with self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
            evidence(plan, {}, resolver=lambda *_: identity, fetch=lambda *_: [gallery_record],
                     require_review_sources=True)
        result = evidence(plan, {}, resolver=lambda *_: identity,
                          fetch=lambda *_: [gallery_record, review_record], require_review_sources=True)
        self.assertEqual(result["records"][1:], [review_record])
        duplicate_publisher = {**review_record, "url": "https://www.rogerebert.com/reviews/fixture-2"}
        with self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
            evidence(plan, {}, resolver=lambda *_: identity,
                     fetch=lambda *_: [gallery_record, review_record, duplicate_publisher], require_review_sources=2)
        studio_record = {**review_record, "url": "https://www.paramount.com/fixture",
                         "text": "Synthetic fixture production notes"}
        result = evidence(plan, {}, resolver=lambda *_: identity,
                          fetch=lambda *_: [review_record, studio_record], require_review_sources=2)
        self.assertEqual(result["records"][1:], [review_record, studio_record])

    def test_registered_review_sources_require_exact_identity_and_ignore_gallery(self):
        from src.editorial_cinema import review_sources

        review = "https://www.rogerebert.com/reviews/synthetic-fixture"
        gallery = "https://press.disney.co.uk/gallery/synthetic-fixture"
        film = {"qid": "Q1", "original_title": "Synthetic fixture", "year": 2024}
        registry = {"Q1": {"original_title": "Synthetic fixture", "year": 2024, "urls": [gallery, review]}}
        rows = [{"status": "accessible", "url": url, "text": "Synthetic fixture"} for url in (gallery, review)]
        self.assertEqual(review_sources(film, lambda *_: rows, registry=registry), rows[1:])
        self.assertEqual(review_sources({**film, "year": 2025}, lambda *_: rows, registry=registry), [])

    def test_private_still_has_provenance_without_a_rights_requirement(self):
        from src.editorial_cinema import fetch_still, registered_stills
        from src.editorial_memory import digest

        film = {"qid": "Q1", "original_title": "Fixture", "year": 2001}
        still = {"original_title": "Fixture", "year": 2001, "scene": "Synthetic fixture",
                 "source_type": "official_press", "sha256": digest(b"still"),
                 "source_page": "https://www.paramount.com/fixture", "asset_url": "https://www.paramount.com/still.jpg"}
        self.assertEqual(registered_stills(film, {"Q1": {"stills": [still]}}), [still])
        raw, metadata = fetch_still(still, film, downloader=lambda *_, **__: b"still")
        self.assertEqual(raw, b"still")
        self.assertEqual(metadata["rights_status"], "not_checked")
        with self.assertRaisesRegex(Blocked, "film_still_sha_mismatch"):
            fetch_still(still, film, downloader=lambda *_, **__: b"wrong")
        with self.assertRaisesRegex(Blocked, "url_outside_allowed_sources"):
            fetch_still({**still, "source_page": "https://other.example/fixture"}, film)


    def test_disney_press_gallery_pairs_with_the_expected_image_origin(self):
        from src.editorial_cinema import fetch_still
        from src.editorial_memory import digest

        film = {"qid": "Q1", "year": 2025}
        row = {"source_type": "official_press",
               "source_page": "https://press.disney.co.uk/gallery/fixture",
               "asset_url": "https://lumiere-a.akamaihd.net/v1/images/fixture.jpeg",
               "sha256": digest(b"synthetic"), "attribution": "Fixture"}
        content, metadata = fetch_still(row, film, downloader=lambda *_, **__: b"synthetic")
        self.assertEqual(content, b"synthetic")
        self.assertEqual(metadata["attribution"], "Fixture")
        self.assertEqual(metadata["rights_status"], "not_checked")
        for asset in ("https://lumiere-a.akamaihd.net/unrelated.jpg", "https://paramount.com/image.jpg"):
            with self.assertRaisesRegex(Blocked, "film_press_asset_outside_gallery"):
                fetch_still({**row, "asset_url": asset}, film)

    def test_searchlight_press_stills_keep_exact_film_tenant_and_skip_set_photos(self):
        from unittest.mock import patch
        from src.editorial_cinema import SEARCHLIGHT_MEDIA_ROOT, fetch_still
        from src.editorial_cinema_press import searchlight_stills

        source = "https://press.searchlightpictures.com/test-film"
        cdn = "https://cdn.craft.cloud"
        root = cdn + SEARCHLIGHT_MEDIA_ROOT
        valid = root + "test-film/one.jpg"
        def slide(url, caption):
            return (f'<img src="{url}"/><div class="swiper-lazy-preloader"></div></div>'
                    f'<div class="caption swiper-no-swiping">{caption}</div>')
        body = "".join((slide(valid, "Actor in Test Film. Photo by Fixture. © 2025"),
                       slide(root + "another-film/two.jpg", "Actor in Test Film. © 2025"),
                       slide(root + "test-film/three.jpg", "Actor on the set of Test Film. © 2025"),
                       slide(root + "test-film/four.jpg", "Actor in Test Film. © 2024")))
        def download(url, *_args, **_kwargs):
            return {source: body.encode(), valid: b"synthetic bytes"}[url]
        film = {"qid": "Q1", "original_title": "Test Film", "year": 2025}
        with patch("src.editorial_cinema_press.review_source_urls", return_value=[source]):
            rows = searchlight_stills(film, fetch=download, decode=lambda _: None)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["asset_url"], valid)
        raw, meta = fetch_still(rows[0], film, downloader=download)
        self.assertEqual(raw, b"synthetic bytes")
        self.assertEqual(meta["film_id"], "Q1")
        self.assertEqual(meta["rights_status"], "not_checked")
        with self.assertRaisesRegex(Blocked, "film_press_asset_outside_gallery"):
            fetch_still({**rows[0], "asset_url": root + "another-film/one.jpg"}, film, downloader=download)
