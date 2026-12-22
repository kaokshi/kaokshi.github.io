"""Read-only input for an owner decision, not a release, grant, or executor.

This narrowly handles strict v3 archives where the rejected version is still
the original editor output. No credentials, writes, transport or models.
read_at(commit,path) must be a trusted reader rooted at the private zen-core/v1
tree, returning (bytes, verified Git blob ID) or (None,None) at that commit.
"""
from contextlib import closing
from dataclasses import dataclass
import json
from decimal import localcontext
import re
import sqlite3

from .editorial_memory import digest
from .editorial_routerai_receipts import SCHEMA, decode_evidence, recorded_cost, verified_reply
from .editorial_zen_cloud import blob_sha
from .editorial_zen_core import STAGES, CoreBlocked, amount, validate_editorial_settings

SCOPES = {
    "cinema": ("edit", "edited_text_structural_check_failed", "cinema-intro", "text-structural-qa"),
    "science": ("visual_plan", "qwen_text_or_source_qa_failed", "science-source-facts", "text-qa"),
}
ERR = "blocked_revision_basis_unverified"


def require(ok):
    if not ok:
        raise CoreBlocked(ERR)


@dataclass(frozen=True)
class RevisionBasis:
    article: str
    operation: str
    variant: str
    parent_text_sha256: str
    report_sha256: str
    evidence_sha256: str
    source_commit: str
    ledger_blob: str
    parent_source_sha256: str
    history_sha256: str
    blocked_reason: str
    stage: str
    mode_revision: int
    original_author_model: str
    original_editor_model: str
    executable = False
    publication_authorized = False


def prepare_basis(article, *, source_commit, read_at, report_sha256, private_ledger_blob):
    """Bind the existing text, exact refusal, paid receipts and state, once.

    A new rate quote/approval may refresh inputs but never change operation.
    This result is private and not accepted by any production code path.
    """
    try:
        job, channel, ordinal = article.split("/")
        require(re.fullmatch(r"agent:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", job)
                and channel in SCOPES and re.fullmatch(r"[1-3]", ordinal)
                and re.fullmatch(r"[a-f0-9]{40}", source_commit)
                and re.fullmatch(r"[a-f0-9]{40}", private_ledger_blob)
                and re.fullmatch(r"[a-f0-9]{64}", report_sha256))
        stage, reason, variant, report_name = SCOPES[channel]
        prefix = "articles/" + digest(article) + "/"
        hashes = {}

        def read(name, maximum=400_000):
            raw, sha = read_at(source_commit, name)
            require(type(raw) is bytes and 0 < len(raw) <= maximum and blob_sha(raw) == sha)
            hashes[name] = sha
            return raw

        ledger = read("ledger.sqlite", 20_000_000)
        require(hashes["ledger.sqlite"] == private_ledger_blob)
        operation = article + "/scoped-text-revision-v1"
        with closing(sqlite3.connect(":memory:")) as db, localcontext() as decimal_context:
            decimal_context.prec = 72
            db.deserialize(ledger)
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("PRAGMA query_only = ON")
            db.row_factory = sqlite3.Row
            orders = db.execute("SELECT intent FROM jobs WHERE id=?", (job,)).fetchall()
            require(len(orders) == 1)
            plan = decode_evidence(orders[0][0])
            require(plan["lengthPolicy"] == "v3"
                    and sum(1 for i in plan["items"] if i["channel"] == channel
                            and type(i["count"]) is int and int(ordinal) <= i["count"] <= 3) == 1)
            settings = validate_editorial_settings(plan["editorialSettings"])
            mode = db.execute("SELECT mode,revision FROM job_modes WHERE job=?", (job,)).fetchone()
            require(mode is not None and mode[0] == "autonomous" and type(mode[1]) is int and mode[1] > 0)
            history = read(prefix+"inputs/history.json", 2_000_000)
            prior = STAGES[:STAGES.index(stage)]
            states = {k: decode_evidence(v) for k,v in db.execute(
                "SELECT stage,result FROM stages WHERE article=?", (article,))}
            require(set(states) == set(prior) | {stage}
                    and all(states[k]["status"] == "passed" for k in prior)
                    and states[stage]["status"] == "blocked" and states[stage]["reason"] == reason)
            require(not db.execute("SELECT 1 FROM prose WHERE article=? UNION ALL "
                                   "SELECT 1 FROM images WHERE article=?", (article, article)).fetchone())
            require(read_at(source_commit, prefix+"inputs/editorial-selection.json") == (None,None)
                    and read_at(source_commit, prefix+"delivery/manifest.json") == (None,None))
            report = read(prefix+f"reports/{report_sha256}/{channel}/{report_name}.json")
            require(digest(report) == report_sha256)
            checks = decode_evidence(report)
            original = read(prefix+channel+"/claude-draft.md")
            text = read(prefix+channel+"/deepseek-edited.md")
            require(checks["edited_from_sha256"] == digest(original) and checks["text_sha256"] == digest(text)
                    and checks["section_count"] == 6)
            if channel == "cinema":
                require(checks["issues"] == ["intro_missing"])
                source = read(prefix+"inputs/cinema-evidence.json")
            else:
                require(checks["issues"] == [] and checks["editorial_attempts"] == 5
                        and isinstance(checks["fact_issues"], list) and bool(checks["fact_issues"])
                        and all(type(x) is str and x.strip() for x in checks["fact_issues"]))
                source = read(prefix+"inputs/sources.json")
            rows = {r["id"][len(article)+1:]: r for r in db.execute(
                "SELECT * FROM spend WHERE article=? OR id GLOB ?", (article,article+"/*"))
                if r["id"].startswith(article+"/") and r["article"] == article}
            require(len(rows) == db.execute("SELECT COUNT(*) FROM spend WHERE article=? OR id GLOB ?",
                                            (article,article+"/*")).fetchone()[0])
            lane = "edit" if channel == "cinema" else "audit"
            corrections = {f"{lane}-correction-{n}" for n in range(2, 6)}
            mandatory = {"plan","draft","edit"} | corrections
            allowed = {"plan-length-retry"}
            if channel == "science":
                mandatory.add("editorial_and_image_plan")
                allowed.update(k+"-qa" for k in corrections)
            require(mandatory <= rows.keys() <= mandatory | allowed)
            # Old bounded risks in this or another channel are accounted for
            # by the funding gate. Unknown unbounded charges stop new work.
            require(not db.execute("SELECT 1 FROM spend WHERE actual IS NULL AND id NOT IN "
                                   "(SELECT request FROM bounded_uncertain_charges) LIMIT 1").fetchone())
            # No supported way to recover an orphaned revision request: never
            # offer another dispatch simply because the ledger row is missing.
            for path in ("requests/scoped-text-revision-v1.json",
                         "requests/scoped-text-revision-v1.generation.json",
                         "inputs/scoped-text-revision-v1-claim.json"):
                require(read_at(source_commit, prefix+path) == (None,None))
            ids = set()
            for step,row in sorted(rows.items()):
                phase = (stage if step in corrections or step.endswith("-qa") else "visual_plan"
                         if step == "editorial_and_image_plan" else step.removesuffix("-length-retry"))
                expected_reason = ("required_correction" if step in corrections or step == "edit" else
                                   "required_check" if phase == "visual_plan" else "new_article")
                require(row["actual"] is not None and row["slot"] is None and row["stage"] == phase
                        and row["reason"] == expected_reason and amount(row["actual"]) > 0
                        and amount(row["main"]) + amount(row["reserve"]) == amount(row["actual"]))
                role = "edit" if step in corrections else phase
                require(settings.get("providers", {}).get(role, "routerai") == "routerai")
                raw = read(prefix+"requests/"+step+".json")
                receipt = read(prefix+"requests/"+step+".generation.json")
                saved = decode_evidence(raw)
                require(saved["schema"] == SCHEMA and verified_reply(
                    saved, receipt, article+"/"+step, settings["models"]["value"][role], saved["fingerprint"]))
                ans = saved["answer"]
                require(amount(recorded_cost(raw,ans["usage"])) == amount(row["actual"]))
                gen = decode_evidence(receipt)["generationId"]
                require(gen not in ids)
                ids.add(gen)
                if step in ("edit", "draft"):
                    choice, = ans["choices"]
                    require(choice["finish_reason"] == "stop" and not choice["message"].get("refusal")
                            and choice["message"]["content"].strip().encode()
                            == (text if step == "edit" else original).strip())
        seal = digest(json.dumps([source_commit, private_ledger_blob, operation, variant, report_sha256, hashes],
                                 sort_keys=True, separators=(",",":")))
        return RevisionBasis(article, operation, variant, digest(text), report_sha256, seal, source_commit,
                             private_ledger_blob, digest(source), digest(history), reason, stage, mode[1],
                             settings["models"]["value"]["draft"], settings["models"]["value"]["edit"])
    except CoreBlocked:
        raise
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError, sqlite3.Error):
        raise CoreBlocked(ERR) from None
