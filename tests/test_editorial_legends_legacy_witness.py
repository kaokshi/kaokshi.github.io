"""Offline replay of a paid image: conflicting legacy evidence cannot be reused."""
import json
from pathlib import Path
import tempfile
import unittest
from src.editorial_memory import json_bytes, digest
from src.editorial_zen_core import CoreBlocked, image_evidence
from src.editorial_zen_executor import Session


class LegacyWitness(unittest.TestCase):
    def setUp(self):
        self.s = object.__new__(Session); self.s.channel = 'legends'; self.s.seedream_only = False
        self.photo = b'unchanged private frame'; self.row = {'file': 'image-02.jpg', 'section': 2,
            'sha256': digest(self.photo), 'original_sha256': digest(self.photo), 'perceptual_hash': '0'*16,
            'image_embedding':[1.0], 'match_model':'fixture', 'scene':'approved frame',
            'rights_status':'rights_review_pending', 'source':'RouterAI'}
        self.s.registered_images={2:image_evidence(self.row, legacy=True)}
        self.marker='accepted/2.json'; self.sidecar='legends/images/image-02.json'
        self.stored={self.marker:json_bytes(self.row), self.sidecar:json_bytes(self.row),
                     'legends/images/image-02.jpg':self.photo}
        self.reads=[]; self.writes=[]
        def read(name): self.reads.append(name); return self.stored.get(name)
        def save(name,data): self.writes.append(name); self.stored[name]=data
        self.s.read=read; self.s.save=save

    def test_one_sided_metadata_change_never_reaches_materialization(self):
        for place in (self.sidecar,self.marker):
            for k,v in [('scene','different story beat'), ('rights_status','license_metadata_verified'),
                        ('source','different provider'), ('image_embedding',[1])]:
                with self.subTest(place=place,k=k), tempfile.TemporaryDirectory() as directory:
                    self.stored[self.marker]=self.stored[self.sidecar]=json_bytes(self.row)
                    self.stored[place]=json_bytes({**self.row,k:v}); frozen=dict(self.stored); self.reads.clear()
                    with self.assertRaisesRegex(CoreBlocked,'accepted_image_immutable'):
                        self.s.image(2,Path(directory))
                    self.assertEqual(self.stored,frozen); self.assertEqual(self.writes,[])
                    self.assertNotIn('legends/images/image-02.jpg',self.reads); self.assertEqual(list(Path(directory).iterdir()),[])

    def test_formatting_differences_still_restore_the_same_paid_frame(self):
        self.stored[self.sidecar]=json.dumps(self.row, indent=3, sort_keys=True).encode()
        original=dict(self.stored)
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.s.image(2,Path(directory)),(self.row,self.photo))
            self.assertEqual((Path(directory)/self.row['file']).read_bytes(),self.photo)
        self.assertEqual(self.writes,[]); self.assertEqual(self.stored,original)
        self.assertEqual(self.reads, [self.marker, self.sidecar, 'legends/images/image-02.jpg'])
        self.assertEqual(self.row['rights_status'],'rights_review_pending')

    def test_missing_or_ambiguous_sidecar_cannot_corroborate_a_legacy_marker(self):
        for side in [None, b'{"rights_status":"not_checked",' + json.dumps(self.row)[1:].encode(), b'[]']:
            with self.subTest(case=side is None), tempfile.TemporaryDirectory() as directory:
                self.stored[self.sidecar]=side; frozen=dict(self.stored)
                with self.assertRaisesRegex(CoreBlocked,'accepted_image_(immutable|manifest_missing)'):
                    self.s.image(2,Path(directory))
                self.assertEqual(self.stored,frozen); self.assertEqual(self.writes,[])
                self.assertEqual(list(Path(directory).iterdir()),[])

    def test_one_copy_after_interrupt_still_restores_from_registered_sidecar(self):
        del self.stored[self.marker]
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.s.image(2,Path(directory)),(self.row,self.photo))
        self.assertEqual(self.writes,[self.marker]); self.assertEqual(self.stored[self.marker],self.stored[self.sidecar])

    def test_modern_registration_is_unchanged(self):
        self.s.registered_images[2]=image_evidence(self.row)
        del self.stored[self.sidecar]; self.reads.clear()
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.s.image(2,Path(directory)),(self.row,self.photo))
        self.assertNotIn(self.sidecar,self.reads); self.assertEqual(self.writes,[])
