"""Safe RSS preflight for editorial pilot articles: no writing and no deployment."""
import json
from pathlib import Path
import unittest
import sys
from datetime import datetime
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from build import CHANNELS, config, read_posts, rss

PILOTS = {
    "legends": "legends-pilot-counting-stairs-20261120",
    "science": "science-pilot-lake-nyos-20261120",
}

class PilotRssPreflight(unittest.TestCase):
    def test_pilots_stay_unapproved(self):
        """The pilot material of the earlier run stays frozen.

        The owner released the site on 2026-12-09 so the RSS feed could be
        sent to Dzen for a check, but the pilot drafts were never released:
        only an article of the private production line reached the site.
        """
        for channel, slug in PILOTS.items():
            article = json.loads((ROOT / "content" / "articles" / (slug + ".json")).read_text("utf-8"))
            self.assertEqual(article["channel"], channel)
            self.assertEqual(article["status"], "draft")
            self.assertIs(article.get("release_hold"), True)
            self.assertIs(article.get("publication_authorized"), False)
            self.assertIs(article.get("auto_release_candidate"), False)

    def test_two_independent_in_memory_rss_previews(self):
        """Create XML only in memory; NEVER write site/feeds or authorize publication."""
        settings, site_url = config()
        for channel, slug in PILOTS.items():
            with self.subTest(channel=channel):
                article = json.loads((ROOT / "content" / "articles" / (slug + ".json")).read_text("utf-8"))
                self.assertGreaterEqual(len("".join(article["body_html"].split())), 3000)
                draft = dict(article)
                draft["date"] = datetime.fromisoformat(article["publish_at"])
                draft["path"] = f"/{channel}/{slug}/"
                xml = rss(channel, CHANNELS[channel], [draft], site_url)
                root = ET.fromstring(xml)
                self.assertEqual(root.tag, "rss")
                # These pilots carry no illustration at all. Dzen requires a
                # cover and rejects an item whose images are narrower than
                # 700 pixels, so an incomplete material stays out of the feed
                # instead of appearing in a broken form.
                self.assertEqual(root.findall("./channel/item"), [])
                # Preview format passes, but release readiness does not:
                # image licenses, images and editorial evidence remain incomplete.
                self.assertLess(len(article["image_files"]), 7)

if __name__ == "__main__":
    unittest.main()
