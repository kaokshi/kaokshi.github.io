import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from src.editorial_legends_reuse import inspect_legend_reuse, ReuseBlocked
from src.editorial_image_provenance import metadata_sha256
from src.editorial_memory import digest

UUID = '01234567-aaaa-4444-bbbb-0123456789ab'
ID = f'agent:{UUID}/legends/1'
P = 'articles/' + digest(ID) + '/'
SEALED = f'private-tests/{UUID}/sealed/{digest(ID)}/manifest.json'
blob = lambda obj: json.dumps(obj).encode()
class Snapshot:
    def __init__(self): self.data = {}; self.reads = []
    def read(self, p): self.reads.append(p); return self.data.get(p), None

class LegendsReuseTest(unittest.TestCase):
    def setUp(self):
        self.s = Snapshot(); self.rows = [{'sha256': digest(str(i)), 'rights_status': 'rights_review_pending'} for i in range(7)]
        self.q = {'image_sha256': [r['sha256'] for r in self.rows], 'image_metadata_sha256': metadata_sha256(self.rows),
                  'contact_sheet': {'reviewed_set_matches': True, 'advisory_passed': False}, 'article': 'PRIVATE_DO_NOT_LOG'}
        self.m = {'article': ID, 'images': 7, 'publication_authorized': False}
    def seal(self, sealed=False, legacy=False):
        qa = blob(self.q); h = digest(qa); self.s.data[P + 'quality/' + h + '.json'] = qa
        self.s.data[SEALED if sealed else P+'delivery/manifest.json'] = blob(self.m if legacy else {**self.m,'quality_sha256':h})
        for i,r in enumerate(self.rows): self.s.data[P+f'accepted/{i}.json'] = blob(r)
        return h
    def test_test_package_and_failed_advisory_remain_blocked(self):
        h = self.seal(sealed=True); saved = dict(self.s.data); result = inspect_legend_reuse(self.s,ID,h)
        self.assertEqual(result['findings'], ['gallery_advisory_requires_review','image_rights_not_established','standard_delivery_missing'])
        self.assertEqual(result['rights_to_check'],7); self.assertFalse(result['publication_authorized']); self.assertEqual(self.s.data,saved)
        self.assertNotIn('PRIVATE_DO_NOT_LOG', str(result)); self.assertNotIn('ledger.sqlite', str(self.s.reads))
    def test_legacy_is_not_rewritten_or_inferred(self):
        self.q.clear(); findings = inspect_legend_reuse(self.s, ID, self.seal(legacy=True))['findings']
        self.assertEqual(findings,['contact_sheet_not_verified','delivery_does_not_pin_quality','gallery_files_not_pinned','gallery_metadata_not_pinned','image_rights_not_established'])
    def test_stale_metadata_and_duplicate_or_ambiguous_evidence_fail_closed(self):
        h = self.seal(); self.s.data[P+'accepted/3.json'] = blob({**self.rows[3], 'rights_status':'license_metadata_verified'})
        with self.assertRaisesRegex(ReuseBlocked,'reuse_gallery_metadata_mismatch'): inspect_legend_reuse(self.s,ID,h)
        self.s.data[P+'accepted/3.json'] = self.s.data[P+'accepted/2.json']
        with self.assertRaisesRegex(ReuseBlocked,'reuse_image_identity_invalid'): inspect_legend_reuse(self.s,ID,h)
        self.s.data[P+'accepted/3.json'] = b'{"rights_status":false,"rights_status":true}'
        with self.assertRaisesRegex(ReuseBlocked,'reuse_artifact_invalid'): inspect_legend_reuse(self.s,ID,h)
    def test_missing_or_untyped_advisory_is_not_a_positive_review(self):
        for value in (None, '', 1, 'true'):
            self.q['contact_sheet']['advisory_passed'] = value
            self.assertIn('gallery_advisory_unverified', inspect_legend_reuse(self.s,ID,self.seal())['findings'])
    def test_incomplete_manifests_and_changed_bytes_cannot_fallback(self):
        h = self.seal(sealed=True); self.s.data[P+'delivery/manifest.json'] = b'{}'
        with self.assertRaisesRegex(ReuseBlocked, 'reuse_manifest_invalid'): inspect_legend_reuse(self.s,ID,h)
        del self.s.data[P+'delivery/manifest.json']; self.s.data[P+'quality/'+h+'.json'] += b' '
        with self.assertRaisesRegex(ReuseBlocked, 'reuse_quality_mismatch'): inspect_legend_reuse(self.s,ID,h)
    def test_no_findings_does_not_grant_release(self):
        for r in self.rows: r['rights_status']='license_metadata_verified'
        self.q.update(image_metadata_sha256=metadata_sha256(self.rows)); self.q['contact_sheet']['advisory_passed']=True
        out=inspect_legend_reuse(self.s,ID,self.seal()); self.assertFalse(out['publication_authorized']); self.assertEqual(out['findings'],[])
    def test_cli_search_is_private_and_never_uses_another_article(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'telegram-control')); self.addCleanup(sys.path.pop,0)
        import rss_preflight
        h=self.seal(); stdout=io.StringIO()
        with patch.object(rss_preflight,'GitHubStore',return_value=self.s), contextlib.redirect_stdout(stdout):
            self.assertEqual(rss_preflight.main(['--legends-reuse','--article',ID,'--quality',h]),1)
            before=len(self.s.reads)
            self.assertEqual(rss_preflight.main(['--legends-reuse','--article',ID.replace('legends','science'),'--quality',h]),1)
        self.assertEqual(len(self.s.reads),before); self.assertNotIn('PRIVATE_DO_NOT_LOG',stdout.getvalue()); self.assertNotIn('rights_review_pending',stdout.getvalue()); self.assertIn('image_rights_not_established',stdout.getvalue())
