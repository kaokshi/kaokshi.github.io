"""Ensure approved/prepared article images are distinct and present."""
import hashlib
import json
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
class ImageUniquenessTests(unittest.TestCase):
    def test_article_images_are_unique_and_exist(self):
        for article in sorted((ROOT/"content"/"articles").glob("*.json")):
            data=json.loads(article.read_text(encoding="utf-8"))
            imgs=data.get("image_files", [])
            self.assertEqual(len(imgs),len(set(imgs)),f"Duplicate image references: {article.name}")
            digests=[]
            for relative in imgs:
                file=ROOT/relative
                self.assertTrue(file.is_file(),f"Missing image {relative} in {article.name}")
                digests.append(hashlib.sha256(file.read_bytes()).hexdigest())
            self.assertEqual(len(digests),len(set(digests)),f"Duplicated image binary: {article.name}")
    def test_every_published_article_has_distinct_images(self):
        """A published article carries its own illustrations, none repeated."""
        config=json.loads((ROOT/"config"/"site.json").read_text(encoding="utf8"))
        if not config.get("publication_enabled"):
            self.skipTest("Publication is not released.")
        for path in sorted((ROOT/"content"/"articles").glob("*.json")):
            article=json.loads(path.read_text(encoding="utf8"))
            if article.get("status")!="approved":
                continue
            imgs=article.get("image_files") or []
            self.assertGreaterEqual(len(imgs),7,path.name)
            self.assertEqual(len(imgs),len(set(imgs)),f"Duplicated image path: {path.name}")
if __name__=="__main__":
    unittest.main()
