"""Preserve exhausted semantic QA and validate a narrowly approved assistant patch."""
import json
from decimal import Decimal

from .editorial_marker_cleanup import RECOVERY_ARTICLE
from .editorial_memory import digest, json_bytes
from .editorial_zen_core import CoreBlocked

REASON = "qwen_text_or_source_qa_failed"
PATCH = "inputs/assistant-semantic-patch-1.json"
SOURCE_BLOB = "f06f2f5bd29528fc95b4a0fa624dc26f93033294"
AUDIT_BLOB = "ceeeb1f5fdc3cf2a3265cf4d86ba91baa7fa5fad"
RECHECK = "assistant-semantic-recheck-1"
SCHEMA = "zen-core/assistant-semantic-patch-v1"


def handoff(checkpoints, revised, audit, issues, fact_issues, attempts):
    """Private, version-bound handoff, not a passed gate or paid request."""
    if checkpoints is None or attempts != 5 or not (issues or fact_issues):
        return
    record = {"schema": "zen-core/assistant-semantic-handoff-v1",
              "article": checkpoints.article, "textSha256": digest(revised),
              "auditSha256": digest(json_bytes(audit)),
              "agentAttempts": attempts, "assistantRevisionLimit": 2,
              "issues": issues, "factIssues": fact_issues}
    raw = json_bytes(record)
    checkpoints.save("handoff/semantic-" + digest(raw) + ".json", raw)


def patched_text(article, source, audit, raw_patch):
    from .editorial_zen_cloud import blob_sha
    from .editorial_routerai_two_articles import apply_editorial_patches
    from .editorial_routerai import UnsafeToTest

    try:
        row = json.loads(raw_patch)
        if (article != RECOVERY_ARTICLE or blob_sha(source.encode()) != SOURCE_BLOB
                or blob_sha(json_bytes(audit)) != AUDIT_BLOB
                or not isinstance(row, dict)
                or set(row) != {"schema", "article", "revision", "sourceBlob", "auditBlob", "patches"}
                or row["schema"] != SCHEMA or row["article"] != article
                or type(row["revision"]) is not int or row["revision"] != 1
                or row["sourceBlob"] != SOURCE_BLOB or row["auditBlob"] != AUDIT_BLOB
                or not isinstance(audit.get("issues"), list) or len(audit["issues"]) != 1
                or audit.get("claims") != []
                or not isinstance(row["patches"], list) or len(row["patches"]) != 1):
            raise ValueError()
        patch = row["patches"][0]
        if (not isinstance(patch, dict) or set(patch) != {"before", "after"}
                or not isinstance(patch["before"], str) or not isinstance(patch["after"], str)
                or not 4 <= len(patch["before"]) <= 120 or not 4 <= len(patch["after"]) <= 120
                or any(ch in patch["before"] + patch["after"] for ch in "\r\n[]*<>")):
            raise ValueError()
        return apply_editorial_patches(source, json.dumps({"patches": row["patches"]}, ensure_ascii=False))
    except (ValueError, KeyError, TypeError, UnsafeToTest):
        raise CoreBlocked("assistant_semantic_patch_invalid") from None


def release_semantic(store, core, article):
    """Validate the exact paid audit and private assistant patch before release."""
    from .editorial_routerai_two_articles import check_text
    from .editorial_length import length_policy

    if article != RECOVERY_ARTICLE:
        raise CoreBlocked("assistant_semantic_scope_invalid")
    plan, stage = core.article_work(article)
    state = json.loads(core.check_stage(article, "visual_plan").get("visual_plan", "{}"))
    if (stage != "visual_plan" or plan.get("lengthPolicy") != "v3"
            or plan.get("mode") != "autonomous"
            or state.get("status") != "blocked" or state.get("reason") != REASON):
        raise CoreBlocked("assistant_semantic_state_changed")
    rows = core.db.execute("SELECT id,stage,actual FROM spend WHERE article=?", (article,)).fetchall()
    expected = {article + "/" + step for step in
                ("plan", "plan-length-retry", "draft", "edit", "edit-correction-2",
                 "edit-correction-3", "edit-correction-4", "edit-correction-5", "editorial_and_image_plan")}
    if ({row[0] for row in rows} != expected
            or any(row[1] not in ("plan", "draft", "edit", "visual_plan") or row[2] is None for row in rows)
            or core.db.execute("SELECT 1 FROM prose WHERE article=?", (article,)).fetchone()
            or core.db.execute("SELECT 1 FROM images WHERE article=?", (article,)).fetchone()):
        raise CoreBlocked("assistant_semantic_paid_scope_changed")
    prefix = "articles/" + digest(article) + "/"
    def read(name):
        raw, _ = store.read(prefix + name)
        if raw is None:
            raise CoreBlocked("assistant_semantic_evidence_missing")
        return raw
    source = read("legends/marker-cleanup-recovered.md").decode()
    audit = json.loads(read("legends/qwen-visual-plan.json"))
    paid = json.loads(read("requests/editorial_and_image_plan.json"))["answer"]
    choice = paid["choices"][0]
    response = json.loads(choice["message"]["content"].strip().removeprefix("```json").removesuffix("```").strip())
    charge = next(row[2] for row in rows if row[0] == article + "/editorial_and_image_plan")
    if (paid["model"] != plan["editorialSettings"]["models"]["value"]["visual_plan"]
            or choice["finish_reason"] != "stop" or response != audit
            or Decimal(charge) != Decimal(str(paid["usage"]["cost"]))
            or store.read(prefix + "inputs/editorial-selection.json")[0] is not None):
        raise CoreBlocked("assistant_semantic_paid_scope_changed")
    candidate = patched_text(article, source, audit, read(PATCH))
    history = json.loads(read("inputs/history.json"))
    with length_policy("v3"):
        parsed, checks = check_text(candidate, "legends",
                                    [(name, set(terms)) for name, terms in history["prose"]],
                                    final=True, strict=True, reader_headings=True)
    if checks["issues"] or len(parsed["sections"]) != 6:
        raise CoreBlocked("assistant_semantic_structure_failed")
    return core.clear_blocked_stage(article, "visual_plan", REASON)
