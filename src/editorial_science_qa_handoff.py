"""Project-owned, read-only bridge for an isolated versioned science QA lane.
No network/model transport, writes, stage pass, grant, delivery or release.
Both stores must be trusted immutable private Git snapshots; never use a chat
payload as a store or accept a user-submitted 'candidate passed' file.
"""
from dataclasses import dataclass
import re
from . import editorial_science_scoped_candidate as sc
from . import editorial_science_repair_guards as guard
from .editorial_blocked_revision import prepare_basis
from .editorial_science_repair_packet import ReviewPacket,WINDOWS
from .editorial_memory import digest,json_bytes
from .editorial_routerai_two_articles import json_bytes as request_bytes, object_response
from .editorial_routerai_receipts import decode_evidence
from .editorial_zen_cloud import CloudCore,STATE,blob_sha
from .editorial_zen_core import CoreBlocked,amount


def need(x):
    if not x:raise CoreBlocked('science_versioned_qa_handoff_unverified')

@dataclass(frozen=True)
class ScienceQAInput:
    operation: str
    source_sha256: str
    source: bytes
    original_title: str
    windows: bytes
    packet_sha256: str
    repair_receipt_sha256: str
    qa_namespace: str
    approved=False
    published=False

def immutable_input(frozen, *, current_ref, article):
    need(isinstance(current_ref,str) and re.fullmatch('[0-9a-f]{40}',current_ref)
         and digest(article)==sc.TARGET and article.endswith('/science/1'))
    cur=frozen(current_ref);need(cur.branch==current_ref)
    prefix='articles/'+sc.TARGET+'/'; step=sc.STEPNAME; operation=article+'/'+step
    def now(name):
        raw,rev=cur.read(prefix+name)
        need(type(raw) is bytes and blob_sha(raw)==rev);return raw
    need(all(cur.read(prefix+'inputs/'+step+'-not-sent.json'+suffix)==(None,None)
             for suffix in ('','.account-ack.json','.account.json')))
    claim_raw=now('inputs/'+step+'-claim.json');claim=decode_evidence(claim_raw)
    need(claim['schema']=='zen-core/private-science-fact-claim-v1' and claim['operation']==operation
         and claim['publicationAuthorized'] is False and re.fullmatch('[0-9a-f]{40}',claim['source'])
         and re.fullmatch('[0-9a-f]{40}',claim['workflow']) and re.fullmatch('[1-9][0-9]{0,20}',claim['run'])
         and 0<amount(claim['boundRub'])<=amount(claim['capRub'])<=10)
    parent=frozen(claim['source']);need(parent.branch==claim['source'])
    saved={}
    def historical(ref,path):
        need(ref==parent.branch)
        if path not in saved:saved[path]=parent.read(path)
        return saved[path]
    b=prepare_basis(article,source_commit=parent.branch,private_ledger_blob=claim['ledger'],
                    report_sha256=claim['reportSha256'],read_at=historical)
    need(b.evidence_sha256==claim['basis']);title=sc.verify_plan(historical,b)
    data=now('inputs/'+step+'-evidence.json');p=ReviewPacket(data,digest(data))
    need(p.fingerprint==claim['sourcePacketSha256']);d=decode_evidence(data)
    need(d['originalReportSha256']==b.report_sha256 and d['ledgerBlob']==claim['ledger']
         and d['sourceCommit']==parent.branch and d['originalHistorySha256']==b.history_sha256
         and d['originalSourcesSha256']==b.parent_source_sha256 and d['operation']==operation and d['originalAttempts']==5)
    histqa=decode_evidence(historical(parent.branch,prefix+'reports/'+b.report_sha256+'/science/text-qa.json')[0])
    need(d['historicalReviewNotGroundTruth']=={'editorial':histqa['editorial_issues'],'facts':histqa['fact_issues']})
    windows=d['newSourceWindows']
    need(tuple(x['url'] for x in windows)==WINDOWS and all(x['source']==f'S{i}' and len(x['text'])<=2000
         and re.fullmatch('[0-9a-f]{64}',x['bodySha256']) and digest(x['text'])==x['windowSha256'] for i,x in enumerate(windows,1)))
    _,body=sc.request_from_captured(historical,b,p)
    fp=digest(request_bytes({'path':'/chat/completions','body':body}));need(fp==claim['fingerprint'])
    def ledger_row(c):
        need(c.article_work(article)[1]=='visual_plan');row=c.checked_spend(operation);need(row is not None)
        return dict(row)
    ledger,rev=cur.read(STATE);need(type(ledger)is bytes and blob_sha(ledger)==rev)
    previous,previous_rev=historical(parent.branch,STATE);need(previous_rev==claim['ledger'] and blob_sha(previous)==previous_rev)
    job=article.split('/')[0]
    need(guard.scope_rows(previous,job,article,operation)==guard.scope_rows(ledger,job,article,operation))
    row=CloudCore(cur).access(ledger_row,expected_revision=rev)
    need(row['day']==claim['budgetDay'] and amount(row['actual'])>0)
    reply=now('requests/'+step+'.json');gen=now('requests/'+step+'.generation.json')
    candidate=sc.candidate(historical,b,p,body,reply,gen,row,amount(claim['boundRub']))
    stem='revisions/'+step+'/';raw=now(stem+'candidate.md');review=decode_evidence(now(stem+'review.json'))
    need(raw==candidate.source and review=={'schema':'zen-core/unapproved-revision-v1','operation':operation,
      'inputSha256':p.fingerprint,'fullFactQA':'pending','parentSha256':b.parent_text_sha256,
      'candidateSha256':candidate.output_sha256,'receiptSha256':digest(reply),'generationSha256':digest(gen),
      'sourceCommit':parent.branch,'claimSha256':digest(claim_raw),'freshStructuralQA':True,'fullEditorialQA':'pending',
      'publicationAuthorized':False,'rssEnabled':False})
    # Original evidence and original receipts must continue to exist byte-for-byte
    # in this exact QA snapshot. Only the new scoped markers may have appeared.
    allowed_new={prefix+'inputs/'+step+'-claim.json',prefix+'requests/'+step+'.json',prefix+'requests/'+step+'.generation.json'}
    for key,pair in saved.items():
        if key!=STATE and key not in allowed_new:need(cur.read(key)==pair)
    ns=stem+'qa/'+candidate.output_sha256+'/'
    return ScienceQAInput(operation,candidate.output_sha256,raw,title,json_bytes([{
        'url':x['url'],'status':'accessible','body_sha256':x['bodySha256'],'text':x['text']} for x in windows]),
        p.fingerprint,digest(reply),ns)
