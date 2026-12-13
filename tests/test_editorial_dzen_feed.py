"""Synthetic fixtures only: the Dzen feed contract and the site feed builder."""
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import build
import editorial_dzen_feed as feed


NS = "a" * 64


def body(chars=3100, images=7):
    """A synthetic body with the Dzen layout: title, contents, sections, images."""
    base = "/assets/science/" + NS
    parts = ['<h1>Заголовок статьи</h1>', '<h2>Оглавление</h2>']
    parts.append('<p>Первый раздел</p>')
    parts.append('<p>Второй раздел</p>')
    parts.append('<figure><img src="' + base + '/image-00.jpg" alt="Обложка"></figure>')
    parts.append("<p>" + "а" * chars + "</p>")
    parts.append("<h2>Первый раздел</h2>")
    parts.append('<figure><img src="' + base + '/image-01.jpg" alt=""></figure>')
    parts.append("<p>Текст первого раздела.</p>")
    parts.append("<h2>Второй раздел</h2>")
    parts.append('<figure><img src="' + base + '/image-02.jpg" alt=""></figure>')
    parts.append("<p>Текст второго раздела.</p>")
    for index in range(3, images):
        parts.append("<h2>Раздел %d</h2>" % index)
        parts.append('<figure><img src="' + base + '/image-%02d.jpg" alt=""></figure>' % index)
        parts.append("<p>Текст раздела %d.</p>" % index)
    return "".join(parts)


class DzenItemTest(unittest.TestCase):
    def item(self, **kwargs):
        options = dict(
            title="Заголовок статьи",
            link="https://kaokshi.github.io/science/example-article/",
            guid="https://kaokshi.github.io/science/example-article/",
            date=datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            description="Описание материала.",
            body_html=body(),
            cover_url="https://kaokshi.github.io/assets/science/image-00.jpg",
            cover_length=12345)
        options.update(kwargs)
        return feed.build_item(**options)

    def test_the_item_carries_every_element_dzen_requires(self):
        item = self.item()
        for element in ("title", "link", "guid", "pubDate", "description", "enclosure"):
            self.assertIn(f"<{element}", item)
        self.assertIn("<pubDate>Mon, 07 Dec 2026 10:00:00 +0000</pubDate>", item)
        # The publication method, the format, the indexing and the commenting
        # mode all travel in category.
        for value in ("native-draft", "format-article", "index", "comment-all"):
            self.assertIn(f"<category>{value}</category>", item)
        self.assertEqual(feed.check_item(item), [])

    def test_the_headline_is_duplicated_inside_the_body(self):
        item = self.item()
        body = re.search(r"<!\[CDATA\[(.*?)\]\]>", item, re.S).group(1)
        # Dzen ignores the title element, so the body must start with it.
        self.assertTrue(body.startswith("<h1>Заголовок статьи</h1>"))
        self.assertEqual(body.count("<h1>"), 1)

    def assert_headline_checks(self, fragment, codes):
        from src.rss_verify import item_problems

        parsed = ET.fromstring('<item xmlns:content="http://purl.org/rss/1.0/modules/content/">' + fragment + "</item>")
        self.assertEqual(feed.check_item(fragment), codes)
        self.assertEqual(item_problems(parsed), codes)

    def test_card_entities_are_decoded_once_and_meaningful_captions_remain_in_body(self):
        original = ('<h1>Заголовок статьи</h1><figure><img src="/fixture.jpg" alt="">'
                    '<figcaption>Подпись</figcaption></figure>'
                    '<p>А &amp; Б: &quot;цитата&quot; &lt;знак&gt;, &amp;lt;.</p>')
        description = build.description_of({"body_html": original})
        fragment = self.item(description=description, body_html=original)
        root = ET.fromstring(feed.build_feed(title="Канал", link="https://example.com/",
                                             description="Описание", items=["<item>" + fragment + "</item>"]))
        self.assertEqual(root.findtext("channel/item/description"), 'А & Б: "цитата" <знак>, &lt;.')
        self.assertIn("<figcaption>Подпись</figcaption>", fragment)

    def test_existing_attributed_or_inline_title_and_legacy_body_render_the_same_headline(self):
        title = 'Лёд & "снег" < 5 °C'
        heading = '<h1>Лёд &amp; "снег" &lt; 5 °C</h1>'
        tail = '<p>Первый абзац.</p><figure><img src="/fixture.jpg" alt="Фото"></figure>'
        for prefix in ("", heading, '  <H1 id="embedded">Лёд &amp; <em>&quot;снег&quot;</em> &lt; 5 °C</H1>',
                       "<h1><b>Л</b>ёд    &amp; &quot;снег&quot; &lt; 5 °C</h1>"):
            with self.subTest(prefix=prefix):
                fragment = self.item(title=title, body_html=prefix + tail)
                self.assertIn("<![CDATA[" + heading + tail + "]]>", fragment)
                self.assert_headline_checks(fragment, [])

    def test_a_conflicting_or_additional_source_heading_is_not_silently_deleted(self):
        for raw in ("<h1>Другой заголовок</h1><p>Текст</p>", "<p>Иное начало</p><h1>Заголовок статьи</h1>",
                    "</h1><p>Лишнее закрытие.</p>", "<h1/> <p>Пустой заголовок.</p>",
                    "<h1>Заголовок статьи</h1></h1><p>Текст</p>",
                    '<h1>Заголовок статьи<img src="/fixture.jpg" alt=""></h1><p>Текст</p>',
                    '<h1 id="head">Заголовок статьи</h1><p><a href="#head">Наверх</a></p>',
                    '<h1>Заголовок статьи</h1><h1 id="extra">Другая статья</h1><p>Текст</p>'):
            with self.subTest(raw=raw), self.assertRaises(feed.FeedContractError):
                self.item(body_html=raw)

    def test_both_verifiers_reject_mismatch_duplicates_and_incomplete_body_titles(self):
        fragment = self.item()
        old = "<h1>Заголовок статьи</h1>"
        for replacement, code in (("<h1>Другая статья</h1>", "headline_conflict"),
                                  (old + '<H1 id="extra">Заголовок статьи</H1>', "headline_count_invalid"),
                                  (old + "</h1>", "headline_count_invalid"),
                                  ("<h1>Заголовок статьи", "title_not_duplicated"),
                                  ("<p>Заголовок статьи</p>", "title_not_duplicated")):
            with self.subTest(code=code):
                self.assert_headline_checks(fragment.replace(old, replacement), [code])

    def test_private_blocks_never_turn_into_visible_prose_when_tags_are_unwrapped(self):
        for hidden in ('<p hidden>NOTE</p>', '<div data-private><p>NOTE</p></div>',
                       '<span style="display: none">NOTE</span>',
                       '<div STYLE="color:red; VISIBILITY: hidden !important;">NOTE</div>',
                       '<script type="application/json">NOTE</script>', '<style>NOTE</style>',
                       '<template><p>NOTE</p></template>'):
            original = '<p>Первый абзац.</p>' + hidden + '<p>Последний абзац.</p>'
            with self.subTest(hidden=hidden), self.assertRaisesRegex(feed.FeedContractError, "non_reader_markup"):
                self.item(body_html=original)
        visible = '<p style="overflow:hidden">Слово hidden в тексте и подпись.</p>'
        self.assertIn("<p>Слово hidden в тексте и подпись.</p>", self.item(body_html=visible))

    def test_both_verifiers_detect_private_attributes_in_an_existing_feed(self):
        original = self.item()
        for attr in ('hidden', 'data-private="true"', 'style="display:none!important"'):
            with self.subTest(attr=attr):
                changed = original.replace("<p>", "<p " + attr + ">", 1)
                self.assertNotEqual(changed, original)
                self.assert_headline_checks(changed, ["non_reader_markup"])

    def test_only_the_elements_dzen_renders_survive(self):
        raw = ('<p>Текст с <strong>жирным</strong> и <em>курсивом</em>.</p>'
               '<figure><img src="/assets/science/image-00.jpg" alt="">'
               '<figcaption>Подпись</figcaption></figure>'
               '<ul><li>Пункт</li></ul>'
               '<blockquote>Цитата</blockquote>'
               '<span class="x">Текст</span>')
        sanitized, images = feed.sanitize_body(raw)
        for tag in re.findall(r"<\s*/?\s*([a-zA-Z0-9]+)", sanitized):
            self.assertIn(tag.lower(), feed.ALLOWED_TAGS)
        # Dzen's own example of a marked-up feed uses a figure caption.
        self.assertIn("<figcaption>Подпись</figcaption>", sanitized)
        self.assertIn("<b>жирным</b>", sanitized)
        self.assertIn("<i>курсивом</i>", sanitized)
        self.assertEqual(images, ["/assets/science/image-00.jpg"])

    def test_contents_preserves_partial_and_ambiguous_entries(self):
        from src.editorial_dzen_feed import add_contents_anchors
        body = ("<h2>Оглавление</h2> <p>Unique</p><p>Unmatched</p><p>Repeated</p>"
                "<figure></figure><h2>Unique</h2><h2>Repeated</h2><h2>Repeated</h2>")
        rendered, anchors = add_contents_anchors(body)
        self.assertEqual(list(anchors), ["Unique"])
        self.assertIn("<li>Unmatched</li>", rendered)
        self.assertIn("<li>Repeated</li>", rendered)
        self.assertEqual(rendered.count("<h2>Repeated</h2>"), 2)
        self.assertEqual(add_contents_anchors(rendered)[0], rendered)

    def test_the_table_of_contents_becomes_a_list_of_anchors(self):
        item = self.item()
        body = re.search(r"<!\[CDATA\[(.*?)\]\]>", item, re.S).group(1)
        self.assertIn("<ul><li><a href=\"#", body)
        # Every anchor of the contents points at a heading of the body.
        for anchor in re.findall(r'href="#([^"]+)"', body):
            self.assertIn(f'id="{anchor}"', body)

    def test_an_item_with_an_unsupported_element_or_a_tracking_url_is_refused(self):
        with self.assertRaises(feed.FeedContractError):
            self.item(link="https://kaokshi.github.io/science/x/?utm_source=rss")
        with self.assertRaises(feed.FeedContractError):
            self.item(publication="auto")
        with self.assertRaises(feed.FeedContractError):
            self.item(format_type="format-story")
        with self.assertRaises(feed.FeedContractError):
            self.item(indexing="indexed")
        with self.assertRaises(feed.FeedContractError):
            self.item(comments="open")

    def test_an_image_narrower_than_dzen_allows_is_refused(self):
        self.assertFalse(feed.image_widths_ok(["/a.jpg"], {"/a.jpg": 699}))
        self.assertTrue(feed.image_widths_ok(["/a.jpg"], {"/a.jpg": 700}))
        self.assertFalse(feed.image_widths_ok(["/a.jpg"], {}))

    def test_the_jpeg_width_is_read_from_the_file(self):
        import io
        from PIL import Image
        buffer = io.BytesIO()
        Image.new("RGB", (1440, 810)).save(buffer, format="JPEG")
        self.assertEqual(feed.jpeg_size(buffer.getvalue()), (1440, 810))
        self.assertIsNone(feed.jpeg_size(b"not an image"))


class SiteFeedTest(unittest.TestCase):
    def checked_post(self, folder):
        from hashlib import sha256
        files = [f"content/assets/science/{NS}/image-{n:02d}.jpg" for n in range(7)]
        sources = []
        for n, name in enumerate(files):
            raw = _jpeg(1440 + n, 810)
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            sources.append({"file": name, "path": name.removeprefix("content"),
                            "size": [1440 + n, 810], "sha256": sha256(raw).hexdigest()})
        post = {"channel": "science", "slug": "fixture", "path": "/science/fixture/",
                "date": datetime(2026, 12, 7, tzinfo=timezone.utc), "title": "Заголовок статьи",
                "body_html": body(), "image_files": files, "image_sources": sources}
        self.assertTrue(build.article_assets_match(post))
        return post

    def test_same_size_image_change_after_approval_stops_before_pages_or_feeds(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            folder, output = Path(directory), Path(directory) / "site"
            with patch.object(build, "BASE", folder), patch.object(build, "OUT", output), \
                    patch.object(build, "config", return_value=({}, "https://example.com")):
                post = self.checked_post(folder)
                path = folder / post["image_files"][3]
                raw = path.read_bytes()
                changed = raw[:-5] + bytes([raw[-5] ^ 1]) + raw[-4:]
                self.assertEqual(feed.jpeg_size(changed), feed.jpeg_size(raw))
                path.write_bytes(changed)
                with patch.object(build, "read_posts", return_value=[post]), \
                        self.assertRaisesRegex(ValueError, "publication_image_changed"):
                    build.build(now=post["date"])
                self.assertFalse((output / "index.html").exists())
                self.assertFalse((output / "feeds").exists())
                self.assertFalse((output / post["image_files"][3].removeprefix("content/")).exists())

    def test_both_rss_cover_lengths_and_staged_file_use_the_same_verified_bytes(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            folder, output = Path(directory), Path(directory) / "site"
            with patch.object(build, "BASE", folder), patch.object(build, "OUT", output), \
                    patch.object(build, "config", return_value=({}, "https://example.com")):
                post = self.checked_post(folder)
                cover = post["image_files"][0]
                before = (folder / cover).read_bytes()
                write = build.write

                def change_after_measurement(path, data):
                    if path.name == "styles.css":
                        (folder / cover).write_bytes(before + b"changed")
                    write(path, data)

                self.assertEqual(build.image_widths([post])["/" + cover.removeprefix("content/")], 1440)
                self.assertFalse(output.exists())
                with patch.object(build, "read_posts", return_value=[post]), \
                        patch.object(build, "write", side_effect=change_after_measurement):
                    build.build(now=post["date"])
                self.assertNotEqual((folder / cover).read_bytes(), before)
                self.assertEqual((output / cover.removeprefix("content/")).read_bytes(), before)
                for key in ("science", "all"):
                    item = ET.parse(output / "feeds" / f"{key}.xml").find("channel/item")
                    self.assertEqual(item.find("enclosure").get("length"), str(len(before)))

    def test_the_built_feed_carries_the_dzen_elements(self):
        import json
        import tempfile
        import unittest.mock as mock
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            article = {
                "channel": "science", "slug": "example-article",
                "title": "Заголовок статьи",
                "body_html": body(),
                "status": "approved",
                "publication_authorized": True, "release_hold": False,
                "editorial_reviewed": True, "rights_reviewed": True,
                "publish_at": "2026-12-07T10:00:00+00:00",
                "image_files": [f"content/assets/science/{NS}/image-{n:02d}.jpg" for n in range(7)],
                "ai_score": 0, "ai_reviewed": True,
                "ai_checks": [{"provider": p, "status": "completed",
                               "report_ref": "https://github.com/example"}
                              for p in ("modernbert", "lightgbm", "transformer", "ai_accent_detector")],
            }
            (folder / "example.json").write_text(json.dumps(article, ensure_ascii=False), encoding="utf-8")
            for name in article["image_files"]:
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(JPEG_1440)
            widths = {"/assets/science/%s/image-%02d.jpg" % (NS, n): 1440 for n in range(7)}
            with mock.patch.object(build, "ARTICLES", folder), \
                 mock.patch.object(build, "BASE", folder), \
                 mock.patch.object(build, "config", return_value=({"publication_enabled": True}, "https://kaokshi.github.io")):
                posts = build.read_posts(now)
                self.assertEqual(len(posts), 1)
                invalid = {**posts[0], "body_html": body() + "<p hidden>NOTE</p>"}
                xml = build.rss("science", ("За гранью очевидного", "Описание", "✦", "#000"),
                                [invalid, *posts], "https://kaokshi.github.io", widths)
                self.assertNotIn("NOTE", xml)
        root = ET.fromstring(xml)
        channel = root.find("channel")
        items = channel.findall("item")
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.findtext("title"), "Заголовок статьи")
        self.assertIsNotNone(item.find("enclosure"))
        encoded = item.find("{http://purl.org/rss/1.0/modules/content/}encoded")
        self.assertTrue(encoded.text.startswith("<h1>"))
        categories = [row.text for row in item.findall("category")]
        self.assertEqual(categories, ["native-draft", "format-article", "index", "comment-all"])

    def test_a_post_with_a_narrow_image_is_left_out_of_the_feed(self):
        import json
        import tempfile
        import unittest.mock as mock
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            article = {
                "channel": "science", "slug": "example-article",
                "title": "Заголовок статьи",
                "body_html": body(),
                "status": "approved",
                "publication_authorized": True, "release_hold": False,
                "editorial_reviewed": True, "rights_reviewed": True,
                "publish_at": "2026-12-07T10:00:00+00:00",
                "image_files": [f"content/assets/science/{NS}/image-{n:02d}.jpg" for n in range(7)],
                "ai_score": 0, "ai_reviewed": True,
                "ai_checks": [{"provider": p, "status": "completed",
                               "report_ref": "https://github.com/example"}
                              for p in ("modernbert", "lightgbm", "transformer", "ai_accent_detector")],
            }
            (folder / "example.json").write_text(json.dumps(article, ensure_ascii=False), encoding="utf-8")
            for name in article["image_files"]:
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(JPEG_1440)
            narrow = {"/assets/science/image-00.jpg": 460}
            with mock.patch.object(build, "ARTICLES", folder), \
                 mock.patch.object(build, "BASE", folder), \
                 mock.patch.object(build, "config", return_value=({"publication_enabled": True}, "https://kaokshi.github.io")):
                posts = build.read_posts(now)
                xml = build.rss("science", ("За гранью очевидного", "Описание", "✦", "#000"),
                                posts, "https://kaokshi.github.io", narrow)
        root = ET.fromstring(xml)
        self.assertEqual(len(root.find("channel").findall("item")), 0)

    def test_a_post_without_its_own_image_folder_stays_out_of_the_feed(self):
        """Two articles of one channel name their images the same way.

        Without a folder of its own, one article would overwrite the files of
        another, so the feed would show the wrong illustrations.
        """
        import json
        import tempfile
        import unittest.mock as mock
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            article = {
                "channel": "science", "slug": "example-article",
                "title": "Заголовок статьи",
                "body_html": body().replace("/assets/science/", "/assets/science/shared/"),
                "status": "approved",
                "publication_authorized": True, "release_hold": False,
                "editorial_reviewed": True, "rights_reviewed": True,
                "publish_at": "2026-12-07T10:00:00+00:00",
                "image_files": [f"content/assets/science/shared/image-{n:02d}.jpg" for n in range(7)],
                "ai_score": 0, "ai_reviewed": True,
                "ai_checks": [{"provider": p, "status": "completed",
                               "report_ref": "https://github.com/example"}
                              for p in ("modernbert", "lightgbm", "transformer", "ai_accent_detector")],
            }
            (folder / "example.json").write_text(json.dumps(article, ensure_ascii=False), encoding="utf-8")
            for name in article["image_files"]:
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(JPEG_1440)
            widths = {"/assets/science/shared/image-%02d.jpg" % n: 1440 for n in range(7)}
            with mock.patch.object(build, "ARTICLES", folder), \
                 mock.patch.object(build, "BASE", folder), \
                 mock.patch.object(build, "config", return_value=({"publication_enabled": True}, "https://kaokshi.github.io")):
                posts = build.read_posts(now)
                self.assertEqual(posts, [])
                xml = build.rss("science", ("За гранью очевидного", "Описание", "✦", "#000"),
                                posts, "https://kaokshi.github.io", widths)
        root = ET.fromstring(xml)
        self.assertEqual(len(root.find("channel").findall("item")), 0)

    def test_the_description_of_an_item_is_readable(self):
        """The description is shown in the card of the material.

        The words of the blocks must not be glued together, and the card
        must not be a list of the sections of the article.
        """
        post = {"body_html": '<h1>Заголовок</h1><h2>Оглавление</h2>'
                            '<p>Первый раздел</p><p>Второй раздел</p>'
                            '<h2>Первый раздел</h2><p>Текст статьи, который читатель видит в карточке.</p>'}
        description = build.description_of(post)
        self.assertIn("Текст статьи", description)
        # The table of contents is gone; the heading of the first section
        # stays, because it is the beginning of the article itself.
        self.assertNotIn("Оглавление", description)
        self.assertNotIn("Второй раздел", description)
        self.assertEqual(description.count("Первый раздел"), 1)
        # The words around a block are separated.
        self.assertNotRegex(description, r"[а-яё][А-ЯЁ]")

    def test_the_link_of_a_feed_is_the_page_of_its_channel(self):
        """The combined feed covers the site, and its page is the site."""
        import json
        import tempfile
        import unittest.mock as mock
        from pathlib import Path
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            article = {
                "channel": "science", "slug": "example-article",
                "title": "Заголовок статьи",
                "body_html": body(),
                "status": "approved",
                "publication_authorized": True, "release_hold": False,
                "editorial_reviewed": True, "rights_reviewed": True,
                "publish_at": "2026-12-07T10:00:00+00:00",
                "image_files": [f"content/assets/science/{NS}/image-{n:02d}.jpg" for n in range(7)],
                "ai_score": 0, "ai_reviewed": True,
                "ai_checks": [{"provider": p, "status": "completed",
                               "report_ref": "https://github.com/example"}
                              for p in ("modernbert", "lightgbm", "transformer", "ai_accent_detector")],
            }
            (folder / "example.json").write_text(json.dumps(article, ensure_ascii=False), encoding="utf-8")
            for name in article["image_files"]:
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(JPEG_1440)
            widths = {"/assets/science/%s/image-%02d.jpg" % (NS, n): 1440 for n in range(7)}
            with mock.patch.object(build, "ARTICLES", folder), \
                 mock.patch.object(build, "BASE", folder), \
                 mock.patch.object(build, "config", return_value=({"publication_enabled": True}, "https://kaokshi.github.io")):
                posts = build.read_posts(now)
                combined = build.rss("all", ("Три истории мира", "Описание", "✦", "#000"),
                                     posts, "https://kaokshi.github.io", widths)
                channel = build.rss("science", ("За гранью очевидного", "Описание", "✦", "#000"),
                                    posts, "https://kaokshi.github.io", widths)
        self.assertEqual(ET.fromstring(combined).find("channel").findtext("link"),
                         "https://kaokshi.github.io/")
        self.assertEqual(ET.fromstring(channel).find("channel").findtext("link"),
                         "https://kaokshi.github.io/science/")

    def test_the_built_robots_allows_the_feeds(self):
        import tempfile
        import unittest.mock as mock
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(build, "OUT", Path(directory)), \
                 mock.patch.object(build, "config", return_value=({"publication_enabled": False}, "https://kaokshi.github.io")):
                build.build(datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc))
            robots = (Path(directory) / "robots.txt").read_text(encoding="utf-8")
            feeds = sorted(path.name for path in (Path(directory) / "feeds").iterdir())
        self.assertIn("Allow: /feeds/science.xml", robots)
        self.assertIn("Allow: /feeds/legends.xml", robots)
        self.assertIn("Allow: /feeds/cinema.xml", robots)
        # The combined feed carries the whole site, so it satisfies the
        # requirement of ten materials in the first marked-up feed.
        self.assertIn("Allow: /feeds/all.xml", robots)
        self.assertEqual(feeds, ["all.xml", "cinema.xml", "legends.xml", "science.xml"])


def _jpeg(width, height):
    import io
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (width, height)).save(buffer, format="JPEG")
    return buffer.getvalue()


JPEG_1440 = _jpeg(1440, 810)


if __name__ == "__main__":
    unittest.main()
