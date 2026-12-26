"""Read-only evidence packet for a *separate* science repair decision.
No model transport, order creation, writes, QA verdict, release or authority.
prepare_basis revalidates the full archive on every call. New captures belong
to the new packet only: never replace saved inputs or paid response bytes.
"""
from dataclasses import dataclass
import json,re
from .editorial_blocked_revision import prepare_basis
from .editorial_memory import digest, json_bytes
from .editorial_review import distinct_science_bodies, sources, source_context, WRITER_EXCERPT
from .editorial_routerai_receipts import decode_evidence
from .editorial_science_source_contract import MARS, SEASONS, CLOCK, views
from .editorial_zen_cloud import blob_sha
from .editorial_zen_core import CoreBlocked

WINDOWS = (MARS, SEASONS, CLOCK)
HOSTS = ("science.nasa.gov", "www.giss.nasa.gov")
LEGACY = (MARS, "https://science.nasa.gov/earth/facts/")

@dataclass(frozen=True)
class ReviewPacket:
    data: bytes  # private: contains the archived unmodified text and QA findings
    fingerprint: str
    executable = False
    publication_authorized = False

def require(ok):
    if not ok:
        raise CoreBlocked("science_repair_evidence_unverified")

_SUPPLEMENT = (
    re.compile(r"^Northern winter/southern summer is 154 sols, and northern summer/southern winter is 178 sols[.]$", re.I),
    re.compile(r"^This series of images taken by Mars Global Surveyor shows that although dust storms occur year-round on Mars, they often occur in greater numbers during certain seasons[.]", re.I),
)

def repair_views(records):
    """Preserve the original three-source cap. Include only same-page, whole,
    source-qualified sentences in addition to PR524's original windows."""
    selected=views(records)
    for i, pattern in enumerate(_SUPPLEMENT):
        matches=[
            span for span in re.split(r'(?<=[.!?])\s+|\n+', records[i]['text'])
            if pattern.match(span)]
        require(len(matches)==1)
        addition=pattern.match(matches[0]).group()
        # In the NASA DOM, photo credits can be glued onto the next sentence.
        # Never copy that tail. The validated sentence is an exact source span.
        require(records[i]['text'].count(addition)==1)
        if addition not in selected[i]['text']:
            selected[i] = {**selected[i], 'text': selected[i]['text']+'\n[…]\n'+addition}
        require(len(selected[i]['text'])<=WRITER_EXCERPT)
    return selected

def prepare_packet(article, *, source_commit, private_ledger_blob, report_sha256,
                   read_at, capture_reader):
    """capture_reader returns the literal bytes obtained on the trusted read-only
    path for the exact URL (or raises). Tests must provide a local fixture reader.
    Never accept input labels or URLs from untrusted article/QA content.
    Caller must independently review & pin captures for later authorized use.
    """
    require(type(article) is str and '/science/' in article and callable(capture_reader))
    b = prepare_basis(article, source_commit=source_commit, private_ledger_blob=private_ledger_blob,
                      report_sha256=report_sha256, read_at=read_at)
    require(b.variant == 'science-source-facts' and b.stage == 'visual_plan'
            and b.blocked_reason == 'qwen_text_or_source_qa_failed')
    prefix = 'articles/' + digest(article) + '/'
    def archived(path, expected):
        value, rev = read_at(source_commit, prefix + path)
        require(type(value) is bytes and blob_sha(value) == rev and digest(value) == expected)
        return value
    old_records = decode_evidence(archived('inputs/sources.json', b.parent_source_sha256))
    require(isinstance(old_records,list) and len(old_records)==2 and
            all(isinstance(r,dict) and r.get('status')=='accessible' for r in old_records)
            and tuple(r.get('url') for r in old_records)==LEGACY)
    draft = archived('science/deepseek-edited.md', b.parent_text_sha256)
    qa = decode_evidence(archived('reports/' + b.report_sha256 + '/science/text-qa.json', b.report_sha256))
    require(qa.get('text_sha256')==b.parent_text_sha256 and qa.get('editorial_attempts')==5)
    editorial, facts = qa.get('editorial_issues'), qa.get('fact_issues')
    require(all(isinstance(xs,list) and bool(xs) and len(xs)<=100 and
                all(type(s) is str and 0<len(s)<=3000 for s in xs) for xs in (editorial,facts)))
    def read(url):
        require(url in WINDOWS)
        raw=capture_reader(url)
        require(type(raw) is bytes and 0<len(raw)<=2_500_000)
        return raw
    records = sources(WINDOWS,HOSTS,text_limit=15_000,reader=read)
    selected=repair_views(records)
    require(len(selected)==3 and len(set(r['body_sha256'] for r in selected))==3
            and distinct_science_bodies(selected) and all(0<len(r['text'])<=WRITER_EXCERPT for r in selected))
    evidence=source_context(selected)
    require('669.6' not in evidence and '669,6' not in evidence)
    packet={'schema':'science-private-source-repair-input-v1', 'status':'evidence_only',
            'modelCalls':0,'ownerApproved':False,'publicationAuthorized':False,'rssEnabled':False,
            'operation':b.operation, 'sourceCommit':b.source_commit,'ledgerBlob':b.ledger_blob,
            'archiveEvidenceSha256':b.evidence_sha256,'originalSourcesSha256':b.parent_source_sha256,
            'originalHistorySha256':b.history_sha256,'parentTextSha256':b.parent_text_sha256,
            'originalReportSha256':b.report_sha256,'originalAttempts':5,
            'originalText':draft.decode('utf-8'), 'historicalReviewNotGroundTruth':{'editorial':editorial,'facts':facts},
            'newSourceWindows':[dict(source='S'+str(i),url=r['url'],bodySha256=r['body_sha256'],
                windowSha256=digest(r['text']),text=r['text']) for i,r in enumerate(selected,1)]}
    payload=json.dumps(packet,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    return ReviewPacket(payload, digest(payload))
