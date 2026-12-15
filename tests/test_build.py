import sys
import unittest
from pathlib import Path
from datetime import datetime,timezone
from xml.etree import ElementTree as ET
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import build

# A published article keeps its own folder: two articles of one channel both
# name their images image-00.jpg..image-06.jpg.
NS = "a" * 64


def body(chars):
    """Synthetic article body of the requested length with its seven images."""
    text = "<p>" + "а" * chars + "</p>"
    return text + "".join(
        f'<figure><img src="/assets/science/{NS}/image-{n:02d}.jpg" alt=""></figure>'
        for n in range(7))

class WebsiteTest(unittest.TestCase):
    def test_three_channels(self):
        self.assertEqual(set(build.CHANNELS),{"cinema","legends","science"})
    def test_date_requires_timezone(self):
        with self.assertRaises(ValueError):
            build.parse_date("2026-12-01T20:00:00")
    def test_page_keeps_one_heading_with_or_without_an_embedded_title(self):
        import tempfile
        from unittest.mock import patch
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        title = 'Fixture & "title"'
        text = "<p>Unique synthetic paragraph.</p>"
        for heading in ("", "<h1>Fixture &amp; &quot;title&quot;</h1>",
                        '  <H1 id="embedded">Fixture &amp; <em>"title"</em></H1>',
                        '<h1><b>F</b>ixture &amp; "t<i>it</i>le"</h1>',
                        '<!-- lead --><h1>Fixture &amp; "title"</h1>',
                        '<section><h1>Fixture &amp; "title"</h1></section>'):
            original = heading + text
            record = {"channel": "science", "slug": "fixture",
                      "title": title, "date": now, "path": "/science/fixture/",
                      "body_html": original, "image_files": []}
            with self.subTest(heading=heading), tempfile.TemporaryDirectory() as folder, \
                    patch.object(build, "OUT", Path(folder)), \
                    patch.object(build, "read_posts", return_value=[record]):
                build.build(now=now)
                page = (Path(folder) / "science/fixture/index.html").read_text(encoding="utf-8")
                self.assertEqual(page.lower().count("<h1"), 1)
                self.assertIn(heading or "<h1>Fixture &amp; &quot;title&quot;</h1>", page)
                self.assertIn('<div class="article-body">' + original + '</div>', page)
                self.assertEqual(record["body_html"], original)

    def test_eligible_path_collision_stops_before_writing_and_only_claims_visible_posts(self):
        import json
        import tempfile
        from unittest.mock import patch

        now = datetime(2100, 1, 1, tzinfo=timezone.utc)
        common = {"channel": "science", "slug": "one-address", "title": "First", "status": "approved",
                  "publication_authorized": True, "release_hold": False, "body_html": body(3100),
                  "editorial_reviewed": True, "rights_reviewed": True, "ai_reviewed": True,
                  "publish_at": "2099-01-01T00:00:00+03:00",
                  "ai_checks": [{"provider": provider, "status": "completed", "report_ref": "fixture"}
                                for provider in ("modernbert", "lightgbm", "transformer", "ai_accent_detector")]}
        with tempfile.TemporaryDirectory() as folder, patch.object(build, "ARTICLES", Path(folder)), \
                patch.object(build, "OUT", Path(folder) / "site"), \
                patch.object(build, "article_assets_match", return_value=True), \
                patch.object(build, "config", return_value=({"publication_enabled": True}, "https://example.com")):
            records = [common, {**common, "status": "draft"}, {**common, "release_hold": True},
                       {**common, "publish_at": "2101-01-01T00:00:00Z"},
                       {**common, "body_html": "<h1>Wrong</h1>" + body(3100)},
                       {**common, "channel": "legends", "body_html": body(3100).replace("/science/", "/legends/")}]
            for i, record in enumerate(records):
                (Path(folder) / f"post-{i}.json").write_text(json.dumps(record))
            self.assertEqual({row["path"] for row in build.read_posts(now)},
                             {"/science/one-address/", "/legends/one-address/"})
            for date in ("2098-01-01T00:00:00Z", "2099-01-01T00:00:00+03:00", "2099-12-01T00:00:00Z"):
                (Path(folder) / "other.json").write_text(json.dumps({**common, "title": "Other", "publish_at": date}))
                with self.assertRaisesRegex(ValueError, "duplicate_publication_path"):
                    build.build(now=now)
                self.assertFalse(build.OUT.exists())

    def test_rss_identity_is_unique_within_but_not_across_feeds(self):
        import tempfile
        from unittest.mock import patch
        from src import rss_verify
        from PIL import Image

        cover = "https://example.com/assets/science/fixture.jpg"

        def item(key):
            text = build.dzen_feed.build_item(
                title="Fixture", link=f"https://example.com/science/{key}/", guid=f"item-{key}",
                date=datetime(2026, 12, 12, tzinfo=timezone.utc), description="Fixture",
                body_html='<p>Text.</p><figure><img src="' + cover + '" alt=""></figure>',
                cover_url=cover, cover_length=img.stat().st_size)
            return "<item>" + text + "</item>"

        def feed(*items):
            return build.dzen_feed.build_feed(title="Fixture", link="https://example.com/",
                                              description="Fixture", items=items)

        with tempfile.TemporaryDirectory() as folder, patch.object(rss_verify, "SITE", Path(folder)):
            feeds = Path(folder) / "feeds"
            feeds.mkdir()
            img = Path(folder) / "assets/science/fixture.jpg"
            img.parent.mkdir(parents=True)
            Image.new("RGB", (700, 12)).save(img, "JPEG")
            for key in rss_verify.FEEDS:
                (feeds / (key + ".xml")).write_text(feed(item("first"), item("second")))
            self.assertTrue(all(result["valid"] for result in rss_verify.validate().values()))
            for field, value in (("guid", "item-first"), ("link", "https://example.com/science/first/")):
                for wrong, reason in ((item("second").replace(value.replace("first", "second"), " " + value + " "),
                                        "duplicate"),
                                       (item("first").replace(value, " "), "missing"),
                                       (item("second").replace("</item>", f"<{field}>{value}</{field}></item>"),
                                        "ambiguous")):
                    with self.subTest(field=field, reason=reason):
                        (feeds / "science.xml").write_text(feed(item("first"), wrong))
                        result = rss_verify.validate()
                        self.assertEqual(result["science"], {"valid": False, "reason": f"{field}_{reason}"})
                        self.assertTrue(result["all"]["valid"])

    def test_conflicting_headlines_do_not_drop_a_valid_sibling_or_mutate_its_body(self):
        import json
        import tempfile
        from unittest.mock import patch

        now = datetime(2100, 1, 1, tzinfo=timezone.utc)
        common = {"channel": "science", "title": "Лёд", "status": "approved",
                  "publication_authorized": True, "release_hold": False,
                  "editorial_reviewed": True, "rights_reviewed": True,
                  "publish_at": "2099-01-01T00:00:00+03:00", "ai_reviewed": True,
                  "ai_checks": [{"provider": provider, "status": "completed", "report_ref": "fixture"}
                                for provider in ("modernbert", "lightgbm", "transformer", "ai_accent_detector")]}
        good = "<h1><strong>Л</strong>ёд</h1>" + body(3100)
        examples = {"good-item": good, "legacy-item": body(3100),
                    "wrong-item": "<h1>Снег</h1>" + body(3100),
                    "private-item": "<p data-private>Internal note</p>" + body(3100),
                    "hidden-item": body(3100) + "<div hidden>Internal note</div>",
                    "extra-item": "<h1>Лёд</h1>" + good,
                    "broken-item": "</h1>" + body(3100)}
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for slug, raw in examples.items():
                (folder / (slug + ".json")).write_text(json.dumps({**common, "slug": slug, "body_html": raw}))
            with patch.object(build, "ARTICLES", folder), patch.object(build, "article_assets_match", return_value=True), \
                    patch.object(build, "config", return_value=({"publication_enabled": True}, "https://example.com")):
                posts = build.read_posts(now)
        self.assertEqual({p["slug"]: p["body_html"] for p in posts},
                         {"good-item": good, "legacy-item": examples["legacy-item"]})

    def test_listing_and_meta_use_the_same_real_intro_without_title_contents_or_credit(self):
        import tempfile
        from unittest.mock import patch
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        intro = '<p>A &amp; B: <em>short</em>, &lt;literal&gt; and &quot;quoted&quot;.</p>'
        expected = 'A &amp; B: short, &lt;literal&gt; and &quot;quoted&quot;.'
        for prefix in ("", "<h1>Title</h1><h2>Оглавление</h2><p>Section</p>",
                       '<H1 id="embedded">Title</H1><h2>Оглавление</h2><ul><li>Section</li></ul>'):
            original = (prefix + "<figure><figcaption>Credit</figcaption></figure>" +
                        intro + "<h2>Section</h2><p>Other text.</p>")
            record = {"channel": "science", "slug": "fixture",
                      "title": "Title", "date": now, "path": "/science/fixture/",
                      "body_html": original, "image_files": []}
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as folder, \
                    patch.object(build, "OUT", Path(folder)), \
                    patch.object(build, "read_posts", return_value=[record]):
                build.build(now=now)
                listing = (Path(folder) / "science/index.html").read_text(encoding="utf-8")
                page = (Path(folder) / "science/fixture/index.html").read_text(encoding="utf-8")
                self.assertIn(f'<h2>Title</h2><p>{expected}</p>', listing)
                self.assertIn(f'<meta name="description" content="{expected}">', page)
                self.assertIn('<div class="article-body">' + original + '</div>', page)
                self.assertEqual(record["body_html"], original)

    def test_web_preview_cuts_at_a_word_boundary_and_never_escapes_twice(self):
        text = "abc " * 37 + "longer"
        preview = build.web_preview({"body_html": "<p>" + text + "</p>"})
        self.assertEqual(preview, text.rsplit(" ", 1)[0] + "…")
        self.assertLessEqual(len(preview), 150)
        self.assertEqual(build.web_preview({"body_html": "<p>" + "x" * 155 + "</p>"}), "x" * 149 + "…")
        self.assertEqual(build.web_preview({"body_html": "<p>&amp;lt; &amp;gt;</p>"}), "&lt; &gt;")
        self.assertEqual(build.web_preview({"body_html": "<p> </p><p>First<br>line.</p>"}), "First line.")
        self.assertEqual(build.web_preview({"body_html": "# Raw Markdown"}), "")

    def test_preview_ignores_non_prose_and_never_falls_back_to_private_fields(self):
        ignored = (
            '<meta name="description" content="metadata-canary">'
            '<nav><p>navigation-canary</p></nav><h1>title-canary</h1>'
            '<h2>Оглавление</h2><p>section-canary</p>'
            '<figure><img alt="alt-canary"><figcaption><p>caption-canary</p></figcaption></figure>'
            '<aside><p>source-canary</p></aside><p class="photo-caption">credit-canary</p>'
            '<div hidden><p>hidden-canary</p></div><p aria-hidden="true">aria-canary</p>'
            '<div style="display: none"><p>draft-canary</p></div>'
            '<script>const text = "<p>script-canary</p>";</script>'
            '<p class="meta">meta-canary</p><p>title: metadata-canary</p><p>__markdown-canary__</p>'
            '<p aria-hidden="TRUE">hidden-canary</p><p data-private>private-canary</p>'
            '<p>**markdown-canary**</p><p>![label](file-canary)</p><p># header-canary</p>'
        )
        post = {"body_html": ignored, "title": "title-canary", "description": "metadata-canary",
                "markdown": "# private-canary", "caption": "caption-canary", "source": "source-canary"}
        self.assertEqual(build.web_preview(post), "")
        self.assertEqual(build.description_of(post), "")
        post["body_html"] += '<p>Public <strong>intro</strong><span hidden>secret-canary</span>.</p>'
        self.assertEqual(build.web_preview(post), "Public intro.")
        self.assertEqual(build.description_of(post), "Public intro.")

    def test_feed_intro_keeps_the_section_and_paragraphs_not_the_contents_or_credit(self):
        for contents in ('<h2 class="toc">Оглавление</h2><p>TOC</p>',
                         '<h2><strong>Оглавление</strong></h2><ol><li>TOC</li></ol>',
                         '<h2>Оглавление</h2><ul><li><a href="#intro">TOC</a></li></ul>'):
            original = ('<H1 id="embedded">Название</H1>' + contents
                        + '<figure><img alt="Alt"><figcaption>Подпись</figcaption></figure>'
                        + '<h2 id="intro">Раздел</h2><p>Ц<em>е</em>лое &amp; часть.</p><p>Далее.</p>')
            post = {"body_html": original}
            with self.subTest(contents=contents):
                self.assertEqual(build.description_of(post), "Раздел Целое & часть. Далее.")
                self.assertEqual(build.web_preview(post), "Целое & часть.")
                self.assertEqual(post["body_html"], original)
        self.assertEqual(build.description_of({"body_html": "<p>" + "я" * 330 + "</p>"}), "я" * 320)

    def test_build_produces_three_valid_rss(self):
        build.build(datetime(2026,11,19,tzinfo=timezone.utc))
        for key in build.CHANNELS:
            rss=build.OUT/"feeds"/(key+".xml")
            root=ET.fromstring(rss.read_text("utf-8"))
            self.assertEqual(root.tag,"rss")
            self.assertEqual(root.attrib["version"],"2.0")
    def test_publication_globally_disabled(self):
        settings, _ = build.config()
        self.assertIs(settings.get("auto_release_enabled"), True)
        if settings.get("publication_enabled") is False:
            self.assertEqual(build.read_posts(datetime(2026,12,10,tzinfo=timezone.utc)), [])
        else:
            self.assertTrue(all(p["publication_authorized"] for p in build.read_posts(datetime(2026,12,10,tzinfo=timezone.utc))))
    def test_approved_article_requires_release_authorization(self):
        import unittest.mock as mock
        now = datetime(2100,1,1,tzinfo=timezone.utc)
        with mock.patch.object(build, "config", return_value=({"publication_enabled":True},"https://kaokshi.github.io")):
            self.assertTrue(all(p.get("publication_authorized") is True for p in build.read_posts(now)))

    def test_multi_provider_review_gate(self):
        import json
        import tempfile
        import unittest.mock as mock
        from pathlib import Path
        now = datetime(2100,1,1,tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            article = {
                "channel":"science", "slug":"check-example",
                "title":"Тестовое название",
                "body_html": body(3100),
                "status":"approved",
                "publication_authorized":True, "release_hold":False,
                "editorial_reviewed":True, "rights_reviewed":True,
                "publish_at":"2099-01-01T00:00:00+03:00",
                "image_files":[f"content/assets/science/{NS}/image-{n:02d}.jpg" for n in range(7)],
                "ai_score":0, "ai_check_provider":"ZeroGPT",
                "ai_reviewed":False, "ai_checks":[],
            }
            (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
            with mock.patch.object(build,"ARTICLES",folder), mock.patch.object(build,"BASE",folder), mock.patch.object(build,"config",return_value=({"publication_enabled":True},"https://kaokshi.github.io")), mock.patch.object(Path,"is_file",return_value=True):
                self.assertEqual(build.read_posts(now),[], "Legacy ai_score must never allow release")
                article["ai_reviewed"]=True
                article["ai_checks"]=[{"provider":"Copyleaks","status":"completed"}]
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(build.read_posts(now),[], "One provider must not be enough")
                article["ai_checks"].append({"provider":"GPTZero","status":"completed"})
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(build.read_posts(now), [], "Legacy two-provider checks cannot bypass ruBERT gate")
                article["ai_checks"] = [
                    {"provider": "transformer", "status": "completed",
                     "report_ref": "https://github.com/example/transformer"},
                    {"provider": "modernbert", "status": "completed", "report_ref": "https://github.com/example"},
                    {"provider": "lightgbm", "status": "completed", "report_ref": "https://github.com/example"},
                    {"provider": "ai_accent_detector", "status": "completed", "report_ref": "https://github.com/example"},
                ]
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(len(build.read_posts(now)), 1, "Approved item with confirmed reports may be eligible")
                article["body_html"] = body(6001)
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(build.read_posts(now), [], "6001 without exception justification must block release")
                article["length_exception_reason"] = "Подробность необходима для точного объяснения."
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(len(build.read_posts(now)), 1, "6001 with reason is allowed")
                article["body_html"] = body(7001)
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(build.read_posts(now), [], "7001 must block even when justified")
                article["body_html"] = body(6000)
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(len(build.read_posts(now)), 1, "Exactly 6000 characters is allowed")
                article["ai_checks"][0]["provider"] = "rubert_v4"
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(build.read_posts(now), [], "Legacy ruBERT cannot replace the new model")
                article["ai_checks"][0]["provider"] = "transformer"
                article["ai_checks"][1]["report_ref"] = ""
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(build.read_posts(now), [], "A missing comparison report must block release")

    def test_draft_not_published(self):
        self.assertTrue(all(p["status"] == "approved" for p in build.read_posts(datetime(2026,11,19,tzinfo=timezone.utc))))

    def test_feed_item_must_carry_every_image(self):
        """A feed item without its illustrations is incomplete material."""
        import json
        import tempfile
        import unittest.mock as mock
        from pathlib import Path
        now = datetime(2100,1,1,tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            article = {
                "channel":"science", "slug":"check-images",
                "title":"Тестовое название",
                "body_html": body(3100),
                "status":"approved",
                "publication_authorized":True, "release_hold":False,
                "editorial_reviewed":True, "rights_reviewed":True,
                "publish_at":"2099-01-01T00:00:00+03:00",
                "image_files":[f"content/assets/science/{NS}/image-{n:02d}.jpg" for n in range(7)],
                "ai_score":0, "ai_reviewed":True,
                "ai_checks":[
                    {"provider": p, "status": "completed", "report_ref": "https://github.com/example"}
                    for p in ("modernbert","lightgbm","transformer","ai_accent_detector")],
            }
            (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
            with mock.patch.object(build,"ARTICLES",folder), mock.patch.object(build,"BASE",folder), \
                 mock.patch.object(build,"config",return_value=({"publication_enabled":True},"https://kaokshi.github.io")), \
                 mock.patch.object(Path,"is_file",return_value=True):
                self.assertEqual(len(build.read_posts(now)), 1)
                # Text without the illustrations is not publishable material.
                article["body_html"] = "<p>" + "а" * 3100 + "</p>"
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(build.read_posts(now), [])
                # A repeated image does not count as the full set either.
                article["body_html"] = "<p>" + "а" * 3100 + "</p>" + "".join(
                    f'<figure><img src="/assets/science/{NS}/image-00.jpg" alt=""></figure>'
                    for _ in range(7))
                (folder/"test.json").write_text(json.dumps(article,ensure_ascii=False),encoding="utf-8")
                self.assertEqual(build.read_posts(now), [])
if __name__=="__main__":
    unittest.main()
