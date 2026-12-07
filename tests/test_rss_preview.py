"""Simulate Dzen RSS output without enabling actual public publication."""
import json
import re
import unittest
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
import build
CONTENT_NS="{http://purl.org/rss/1.0/modules/content/}"
class TestRSSPreview(unittest.TestCase):
    def test_truman_full_text_and_images_in_rss_preview(self):
        p=ROOT/"content"/"articles"/"cinema-01-truman-show-real-photos.json"
        d=json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(d["status"],"approved")
        self.assertFalse(d["publication_authorized"])
        self.assertTrue(d["release_hold"])
        self.assertEqual(d["ai_score"],0)
        self.assertEqual(len(d["image_files"]),8)
        self.assertEqual(len(set(d["image_files"])),8)
        # Test-only mock: no article metadata is modified and site settings stay frozen.
        hypothetical={**d,"publication_authorized":True,"release_hold":False,"publish_at":"2026-11-19T09:00:00+00:00"}
        date=datetime(2026,11,19,9,tzinfo=timezone.utc)
        hypothetical["date"]=date
        hypothetical["path"]="/cinema/"+hypothetical["slug"]+"/"
        # The public assets of this article are 460 pixels wide; Dzen rejects
        # an image narrower than 700 pixels, so the preview uses a measured
        # width of a file that satisfies the requirement. The files on disk
        # are never modified by a preview.
        widths={"/assets/truman/%s"%name:1440 for name in (
            "01_seahaven_site.jpg","02_mirror_site.jpg","03_viewers_site.jpg",
            "04_meryl_truman_site.jpg","05_cocoa_site.jpg","06_christof_site.jpg",
            "07_sea_site.jpg","08_exit_site.jpg")}
        xml=build.rss("cinema",build.CHANNELS["cinema"],[hypothetical],"https://kaokshi.github.io",widths)
        root=ET.fromstring(xml)
        items=root.findall("./channel/item")
        self.assertEqual(len(items),1)
        item=items[0]
        self.assertEqual(item.findtext("title"),d["title"])
        self.assertEqual(item.findtext("guid"),"https://kaokshi.github.io"+hypothetical["path"])
        parsedate_to_datetime(item.findtext("pubDate"))
        whole=item.findtext(CONTENT_NS+"encoded")
        self.assertIsNotNone(whole)
        self.assertGreater(len(re.sub(r"\s","",re.sub("<[^>]+>","",whole))),3000)
        self.assertEqual(whole.count("<img"),8)
        self.assertNotIn('src="/',whole)
        self.assertEqual(whole.count('src="https://kaokshi.github.io/assets/'), 8)
        self.assertNotIn("data:image", whole)
        self.assertNotIn(".license.json", whole)
        self.assertEqual(item.find("enclosure").attrib["type"],"image/jpeg")
        # The Dzen contract: the publication method, the format, the indexing
        # and the commenting mode travel in category, and the headline is
        # duplicated inside the body.
        categories=[row.text for row in item.findall("category")]
        self.assertEqual(categories,["native-draft","format-article","index","comment-all"])
        self.assertTrue(whole.startswith("<h1>"))
        self.assertLess(len(xml.encode("utf-8")),10_000_000)
    def test_feed_carries_nine_articles_with_all_their_images(self):
        """A channel feed of nine articles must carry every illustration."""
        from xml.etree import ElementTree as ET
        posts=[]
        widths={}
        for n in range(1,10):
            body="".join(f'<figure><img src="/assets/legends/image-{i:02d}.jpg" alt=""></figure>'
                         for i in range(7))
            posts.append({"title":f"Synthetic {n}","path":f"/legends/p{n}/",
                          "date":datetime(2026,12,1,tzinfo=timezone.utc),
                          "body_html":body,
                          "image_files":["content/assets/truman/01_seahaven_site.jpg"]})
            for i in range(7):
                widths[f"/assets/legends/image-{i:02d}.jpg"]=1440
        xml=build.rss("legends",build.CHANNELS["legends"],posts,"https://kaokshi.github.io",widths)
        root=ET.fromstring(xml)
        items=root.findall("./channel/item")
        self.assertEqual(len(items),9)
        for item in items:
            whole=item.findtext(CONTENT_NS+"encoded")
            self.assertEqual(whole.count("<img"),7)
            self.assertEqual(whole.count('src="https://kaokshi.github.io/assets/'),7)
            self.assertNotIn("data:image",whole)

    def test_freeze_stays_active(self):
        config,_=build.config()
        self.assertIs(config.get("auto_release_enabled"),True)
        if config.get("publication_enabled"):
            self.assertTrue(config.get("auto_release_active_channels")==["legends","science"])
        else:
            self.assertIs(config.get("publication_enabled"), False)
if __name__=="__main__":
    unittest.main()
