"""Full read-only QA handoff after one simulated generation. No real call."""
import json
from copy import deepcopy
from unittest.mock import patch
from tests import test_editorial_science_one_shot as fixtures
from src import editorial_science_qa_handoff as h
from src.editorial_zen_core import CoreBlocked

class FreshHandoff(fixtures.FullFixture):
    def handoff_checks(self,live,original,art,stem):
        target=fixtures.s.digest(art);prefix='articles/'+target+'/';ref='f'*40
        fresh=fixtures.Store();fresh.branch=ref;fresh.data=deepcopy(live.data)
        state=deepcopy(fresh.data);old=deepcopy(original.data)
        def read(ref_):
            if ref_==ref:return fresh
            if ref_==original.branch:return original
            self.fail('unexpected ref')
        def handoff():return h.immutable_input(read,current_ref=ref,article=art)
        valid=handoff();self.assertEqual(valid.original_title,'Synthetic retained plan title');self.assertEqual(valid.source,fresh.data[stem+'candidate.md'])
        self.assertIn(valid.source_sha256,valid.qa_namespace);self.assertFalse(valid.approved or valid.published)
        self.assertEqual(len(json.loads(valid.windows)),3)
        self.assertEqual(state,fresh.data);self.assertEqual(old,original.data)
        for path in (stem+'review.json', stem+'candidate.md',prefix+'inputs/'+h.sc.STEPNAME+'-evidence.json',
                     prefix+'inputs/'+h.sc.STEPNAME+'-claim.json',prefix+'requests/'+h.sc.STEPNAME+'.json',
                     prefix+'requests/'+h.sc.STEPNAME+'.generation.json',prefix+'requests/audit-correction-5.json',
                     prefix+'inputs/history.json',prefix+'science/qwen-plan.json',prefix+'science/deepseek-edited.md'):
            with self.subTest(path=path):
                keep=fresh.data.pop(path)
                with self.assertRaises(CoreBlocked):handoff()
                fresh.data[path]=keep
        rec=json.loads(fresh.data[stem+'review.json']);rec['publicationAuthorized']=True;fresh.data[stem+'review.json']=fixtures.s.json_bytes(rec)
        with self.assertRaises(CoreBlocked):handoff()
        fresh.data[stem+'review.json']=state[stem+'review.json']
        old_ledger=fresh.data[fixtures.s.STATE];fresh.data[fixtures.s.STATE]=original.data[fixtures.s.STATE]
        with self.assertRaises(CoreBlocked):handoff()
        import sqlite3
        for query,args in [
            ("UPDATE spend SET day='1980-01-01' WHERE id=?",(art+'/edit',)),
            ("UPDATE stages SET result=? WHERE article=? AND stage='visual_plan'",('{"status":"blocked","reason":"other"}',art)),
            ("INSERT INTO approvals VALUES (?,?)",(art,'qa')),
            ("INSERT INTO images VALUES (?,?,?)",(art,0,'{}')),
            ("INSERT INTO recovery_attempts VALUES (?,?,?,?)",(art,'edit',6,1))]:
            with self.subTest(mutation=query):
                db=sqlite3.connect(':memory:');db.deserialize(old_ledger);db.execute(query,args);db.commit()
                fresh.data[fixtures.s.STATE]=db.serialize();db.close()
                with self.assertRaises(CoreBlocked):handoff()
        fresh.data[fixtures.s.STATE]=old_ledger
        refusal=prefix+'inputs/'+h.sc.STEPNAME+'-not-sent.json'
        fresh.data[refusal]=b'contradictory terminal'
        with self.assertRaises(CoreBlocked):handoff()
        del fresh.data[refusal]
        self.assertEqual(fresh.data,state);self.assertEqual(original.data,old)
