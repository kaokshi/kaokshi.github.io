"""Design prototype: explicit offline scope for one science package's receipts.

Not selected by an executor, CLI, workflow, URL, or environment flag. The
future caller must independently verify a private read snapshot and its pins.
This scope proves a package is eligible for checks; it is not permission.
"""
from dataclasses import dataclass
import re

from . import editorial_science_draft_revision_review as bridge
from .editorial_memory import digest
from .editorial_zen_cloud import blob_sha
from .editorial_zen_core import CoreBlocked
from .editorial_zen_parallel import require


STEMS = (*bridge.HISTORY, bridge.STAGE)
NAMES = frozenset(stem + suffix for stem in STEMS for suffix in bridge.SUFFIXES)
ERROR = "science_package_scope_unverified"


def _check(ok):
    require(ok, ERROR)


def _sha(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


@dataclass(frozen=True, repr=False)
class ReceiptWitness:
    article: str
    lineage: str
    records: tuple
    executable = False

    def check_bytes(self, step, reply, receipt):
        if step in STEMS:
            pins = dict(self.records)
            _check(type(reply) is type(receipt) is bytes
                   and digest(reply) == pins[step + ".json"]
                   and digest(receipt) == pins[step + ".generation.json"])


@dataclass(frozen=True, repr=False)
class SciencePackageScope:
    ledger: str
    selection: dict
    science_pin: str
    checker: str
    expected_review: str
    edited_path: str
    selection_sha: str
    audit_sha: str
    text_qa_sha: str
    quality_sha: str
    executable = False

    def inspect(self, core, session):
        try:
            _check(session.channel == "science" and session.next_stage == "package"
                   and core.article_work(session.article)[1] == "package"
                   and re.fullmatch(r"[a-f0-9]{40}", self.ledger)
                   and blob_sha(core.db.serialize()) == self.ledger)
            _check(type(session.package_requests) is frozenset
                   and {"requests/" + k for k in NAMES} <= session.package_requests)
            # Ignore all claim-like side channels. Only the version, exact
            # six artifacts and a current pinned snapshot are admissible.
            _check({p for p in session.package_requests if p.startswith("requests/" + bridge.STAGE)}
                   == {"requests/" + bridge.STAGE + suffix for suffix in bridge.SUFFIXES}
                   and all(_sha(x) for x in (self.science_pin, self.expected_review, self.audit_sha,
                                           self.text_qa_sha, self.quality_sha, self.selection_sha)))
            draft, records = session.read_scoped_science_draft(
                selection=self.selection, ledger=self.ledger, snapshot=core)
            _check(draft.evidence_sha == self.science_pin)

            # Use only the selected edit, not an arbitrary supplied Word/text.
            _check(re.fullmatch(r"science/deepseek-(?:edited|audit-correction-[2-5])\.md", self.edited_path))
            selected = session._science_revision_bytes("inputs/editorial-selection.json")
            _check(type(selected) is bytes and digest(selected) == self.selection_sha)
            pick = bridge.decode_evidence(selected)
            _check(type(pick["attempt"]) is int and pick["attempt"] in (0, 2, 3, 4, 5))
            name = "edited" if pick["attempt"] == 0 else "audit-correction-" + str(pick["attempt"])
            _check(self.edited_path == f"science/deepseek-{name}.md")
            edited = session._science_revision_bytes(self.edited_path)
            audit = session._science_revision_bytes("science/qwen-visual-plan.json")
            text = session._science_revision_bytes("reports/" + self.text_qa_sha + "/science/text-qa.json")
            quality = session._science_revision_bytes("quality/" + self.quality_sha + ".json")
            _check(all(type(v) is bytes for v in (edited, audit, text, quality))
                   and (digest(audit), digest(text), digest(quality)) == (self.audit_sha, self.text_qa_sha, self.quality_sha)
                   and pick == {"attempt": pick["attempt"], "text_sha256": digest(edited),
                                "audit_sha256": self.audit_sha})
            bridge.verify_quality(draft, expected_draft=self.science_pin, checker=self.checker,
                                  expected_review=self.expected_review, edited=edited.decode("utf-8"),
                                  text_review=text, report=quality, audit=audit)
            _check(bridge.decode_evidence(quality)["contact_sheet"]["reviewed_set_matches"] is True)
            return ReceiptWitness(session.article, draft.evidence_sha,
                                  tuple(sorted((name, digest(raw)) for name, raw in records.items())))
        except CoreBlocked:
            raise
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
            raise CoreBlocked(ERROR) from None
