"""Fresh inventory: separate images, not several crops of one press photograph."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from src import editorial_cinema_press as press


class LegacyCropTests(unittest.TestCase):
    # Reuse the saved project's actual public CDN paths and source URL; fixtures
    # construct gallery markup locally, not a purported capture from the studio.
    artifact = Path(__file__).resolve().parents[1] / "content/articles/cinema-02-5ead734cbc27.json"

    def setUp(self):
        rows = json.loads(self.artifact.read_bytes())["image_sources"]
        # First six are archived non-trailer film stills; the published
        # seventh is a trailer thumbnail excluded by current policy. Add one
        # clearly synthetic seventh still to exercise the exact threshold.
        self.assets = [r["asset_url"] for r in rows[:6]]
        self.assets.append(f"https://{press.DISNEY_IMAGE_CDN}/v1/images/synthetic-fixture-seven.jpeg")
        self.assertEqual(len(set(urlsplit(u).path for u in self.assets)), 7)
        self.page = rows[0]["source_page"]
        self.base = self.assets[0].partition("?")[0]

    def run_catalogue(self, entries, *, date_known=True):
        calls = []
        stamp = " © 2025" if date_known else ""
        html = "<h1>Synthetic Film</h1>" + "".join(
            f'<li data-id="n{i}" aria-label="Slide: {label}{stamp}"><img src="{asset}" alt="{alt}"></li>'
            for i, (asset, label, alt) in enumerate(entries))
        def fetch(url, hosts, **kw):
            calls.append(url)
            if url == self.page:
                return html.encode()
            if url.startswith(press.QUERY + "?"):
                row = {"film": {"value":"http://www.wikidata.org/entity/Q22"}, "y":{"value":"2025"}}
                return json.dumps({"results":{"bindings":[row]}}).encode()
            self.assertIn(url, [e[0] for e in entries])
            return url.encode()  # different URL renditions deliberately have distinct bytes
        with patch.object(press, "gallery_urls", return_value=[self.page]):
            result = list(press.press_films(set(), fetch=fetch, decode=lambda b: b))
        return result, [u for u in calls if urlsplit(u).hostname == press.DISNEY_IMAGE_CDN]

    def test_six_distinct_photos_plus_two_crops_are_still_six(self):
        for date_known in (True, False):
            entries = [(u, "Scene", "Scene") for u in self.assets[:6]]
            entries.extend((u,"Scene","Scene") for u in (self.base,self.base+"?region=0%2C0%2C2000%2C1200"))
            result, reads = self.run_catalogue(entries,date_known=date_known)
            self.assertEqual(result, [])
            self.assertEqual(reads, [])

    def test_mixed_gallery_reads_each_distinct_frame_only_once(self):
        entries = [(u, "Scene", "Scene") for u in self.assets]
        entries += [(self.base+"?region=25%2C5%2C1100%2C720","Scene","Scene"),(self.base,"Scene","Scene")]
        result, reads = self.run_catalogue(entries)
        self.assertEqual(len(result), 1)
        self.assertEqual(len(reads), 7)
        self.assertEqual({urlsplit(u).path for u in reads}, {urlsplit(u).path for u in self.assets})
        self.assertEqual({s["asset_url"] for s in result[0][1]["stills"]}, set(reads))

    def test_dispute_on_any_rendition_disqualifies_all(self):
        for label,alt,date_known in (("Poster","Scene",True),("Scene","Film still from Other Film",True),
                                    ("Scene","Synthetic Film (2002), film still",False)):
            entries = [(u,"Scene","Scene") for u in self.assets]
            entries.append((self.base,label,alt))
            for ordered in (entries, entries[::-1]):
                with self.subTest(label=label,alt=alt,date_known=date_known,reverse=ordered is not entries):
                    result,reads = self.run_catalogue(ordered,date_known=date_known)
                    self.assertEqual(reads, [])
                    self.assertEqual(result, [])

    def test_portrait_crop_alone_does_not_disqualify_a_landscape(self):
        portrait=self.base+"?region=0%2C0%2C800%2C1200"
        entries=[(u,"Scene","Scene") for u in self.assets]
        for extra in ((portrait,"Scene","Scene"),(portrait,"Poster","Scene")):
            result, reads=self.run_catalogue([extra,*entries])
            if extra[1]=="Poster":
                self.assertEqual((result,reads),([],[]))
            else:
                self.assertEqual(reads,self.assets)
                self.assertEqual(len(result),1)

    def test_seven_distinct_urls_keep_order_and_exact_provenance(self):
        entries = [(u,"Scene","Scene") for u in self.assets]
        result,reads=self.run_catalogue(entries)
        self.assertEqual(reads,self.assets)
        self.assertEqual([s["asset_url"] for s in result[0][1]["stills"]],self.assets)
