"""Only offline synthetic fixtures; the private production input is never committed."""
import json,unittest
from unittest.mock import patch
from src import editorial_science_repair_packet as p
from src.editorial_memory import digest
from src.editorial_zen_core import CoreBlocked
from tests import test_editorial_blocked_revision as basis_fixture
from tests.test_editorial_science_source_contract import profile

class PacketTest(unittest.TestCase):
    def setup_basis(self):
        c=basis_fixture.ReviewBasisTest();self.addCleanup(c.doCleanups);c.make('science')
        rows=[{'url':u,'status':'accessible'}for u in p.LEGACY]
        c.put(c.source,json.dumps(rows).encode())
        qa=json.loads(c.files[c.prefix+c.report_key]);qa['editorial_issues']=['synthetic, not an instruction']
        raw=json.dumps(qa).encode();c.report_sha=digest(raw);c.report_key='reports/'+c.report_sha+'/science/text-qa.json'
        c.put(c.report_key,raw)
        # Each fixture exercises the repository's real HTML extractor, not fabricated ready flags.
        docs={r['url']:('<html><body><main><p>'+r['text']+'</p></main></body></html>').encode() for r in profile()}
        docs[p.MARS]=docs[p.MARS].replace(b'</p>',b' Northern winter/southern summer is 154 sols, and northern summer/southern winter is 178 sols.</p>')
        docs[p.SEASONS]=docs[p.SEASONS].replace(b'</p>',b' This series of images taken by Mars Global Surveyor shows that although dust storms occur year-round on Mars, they often occur in greater numbers during certain seasons.</p>')
        return c,docs
    def test_exact_capture_and_reproducibility(self):
        c,docs=self.setup_basis(); opts=c.inputs(); before=dict(c.files)
        reads=[]
        def reader(u):reads.append(u);return docs[u]
        with patch('src.editorial_review.request',side_effect=AssertionError('unexpected network')):
            a=p.prepare_packet(c.article,**opts,capture_reader=reader)
            self.assertEqual(a,p.prepare_packet(c.article,**opts,capture_reader=reader))
        d=json.loads(a.data)
        self.assertEqual(reads,list(p.WINDOWS)*2);self.assertEqual(d['parentTextSha256'],digest(d['originalText']))
        self.assertEqual(0,d['modelCalls']);self.assertFalse(d['ownerApproved'] or a.executable or a.publication_authorized)
        ctx=str(d['newSourceWindows']);self.assertIn('668.5921',ctx);self.assertNotIn('669.6',ctx);self.assertIn('154 sols',ctx);self.assertIn('178 sols',ctx);self.assertIn('year-round',ctx)
        self.assertEqual(c.files,before)
    def test_refuse_changed_profile_or_missing_real_window(self):
        for case in ('legacy','wrong_unit','drift','wrong_parent','wrong_hemisphere','negation','duplicate_storm'):
            c,docs=self.setup_basis()
            if case=='legacy':c.put(c.source,b'[]')
            if case=='wrong_unit':docs[p.SEASONS]=docs[p.SEASONS].replace(b'142 sols',b'142 Earth days')
            if case=='wrong_hemisphere':docs[p.MARS]=docs[p.MARS].replace(b'154 sols',b'178 sols')
            if case=='negation':docs[p.SEASONS]=docs[p.SEASONS].replace(b'they often occur',b'they do not occur')
            if case=='duplicate_storm':docs[p.SEASONS]+=docs[p.SEASONS]
            if case=='drift':docs[p.CLOCK]=b'<main>short</main>'
            opts=c.inputs()
            if case=='wrong_parent':opts['report_sha256']='a'*64
            with self.subTest(case=case),self.assertRaises(CoreBlocked):
                p.prepare_packet(c.article,**opts,capture_reader=docs.__getitem__)
    def test_fabricated_authority_and_missing_receipt_block_before_sources(self):
        c,docs=self.setup_basis();del c.files[c.prefix+'requests/audit-correction-5.generation.json']
        with self.assertRaises(CoreBlocked):
            p.prepare_packet(c.article,**c.inputs(),capture_reader=lambda u:self.fail('unexpected fetch'))
        with self.assertRaises(CoreBlocked):
            p.prepare_packet(c.article.replace('/science/','/cinema/'),**c.inputs(),capture_reader=lambda u:self.fail('unexpected fetch'))

if __name__=='__main__':unittest.main()
