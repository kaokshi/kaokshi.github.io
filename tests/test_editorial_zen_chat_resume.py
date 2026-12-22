import json
import unittest
from contextlib import closing
from time import time

from src.editorial_zen_chat_resume import REQUEST, RECEIPTS, CLAIMS, RETRY_SCHEMA, LEGENDS_RETRY_SCHEMA, VISUAL_RETRY_SCHEMA, SEEDREAM_RECOVERY_SCHEMA, SCIENCE_REVIEW_SCHEMA, validate, preflight, process
from src.editorial_plan_contract import LEGENDS_ASSIGNMENT_MAX, LEGENDS_PLAN_REASON, LEGENDS_VISUAL_REASON, STYLE_MAX, verify_paid_legends_plan
from src.editorial_zen_cloud import CloudCore
from src.editorial_zen_chat_mailbox import encode
from src.editorial_zen_cloud import STATE
from src.editorial_zen_core import Core, CoreBlocked, settings_canonical
from hashlib import sha256

# Synthetic fixtures; no network, production ledger, credentials or provider calls.
NOW = 1796067000000
ID = "00000000-0000-4000-8000-000000000002"
JOB = "agent:00000000-0000-4000-8000-000000000003"
REV = "a" * 40


def request(**changes):
    return {"schema": "zen-core/chat-resume-v1", "id": ID, "command": "resume_pilot",
            "confirm": True, "issuedAt": NOW, "expiresAt": NOW + 60000,
            "jobId": JOB, "articles": ["science/1"], "ledgerRevision": REV, **changes}


class Store:
    def __init__(self, value=None, ledger=None):
        self.data = {} if value is None else {REQUEST: encode(value)}
        if ledger is not None:
            self.data[STATE] = ledger

    def read(self, name):
        return self.data.get(name), REV if name in self.data else None

    def write(self, name, data, previous):
        if name in self.data or previous is not None:
            raise CoreBlocked("fixture_cas_conflict")
        self.data[name] = data

    def immutable(self, name, data):
        self.write(name, data, None)


def fixture_ledger(mode="autonomous", cinema_block=None):
    core = Core(":memory:")
    with closing(core.db):
        core.submit({"id": JOB, "mode": mode, "plan": {
            "items": [{"channel": "science", "count": 1}, {"channel": "legends", "count": 1},
                      {"channel": "cinema", "count": 2}],
            "day": None, "instructions": "Synthetic fixture"}})
        if cinema_block:
            for i in (1, 2):
                article = f"{JOB}/cinema/{i}"
                for stage in ("plan", "draft", "edit", "visual_plan"):
                    core.stage_result(article, stage, {"status": "passed"})
                core.stage_result(article, "images", {"status": "blocked", "reason": cinema_block})
                with core.db:
                    core.db.execute("INSERT INTO images VALUES (?,?,?)", (article, 0, "{}"))
        return core.db.serialize()


def paid_legends_fixture():
    models = {"plan": "anthropic/claude-sonnet-5.5", "draft": "google/gemini-3.5-flash",
              "edit": "anthropic/claude-sonnet-5.5", "visual_plan": "anthropic/claude-sonnet-5.5",
              "images": "bytedance-seed/seedream-5-0-flash"}
    reasoning = {k: "off" if k == "images" else "low" for k in models}
    spec = {"models": {"revision": 6, "hash": sha256(settings_canonical(models, reasoning).encode()).hexdigest(),
                       "value": models}, "reasoning": reasoning}
    core = Core(":memory:")
    with closing(core.db):
        core.submit({"id": JOB, "mode": "autonomous", "editorialSettings": spec, "plan": {
            "items": [{"channel": "legends", "count": 2}], "day": None, "instructions": "Synthetic fixture"}})
        artifacts = {}
        for n in (1, 2):
            article = f"{JOB}/legends/{n}"
            raw = json.dumps({"title": f"Synthetic fixture {n}", "assignment": "x"* (2300 if n == 1 else 2587),
                              "source_topic": ""})
            prefix = "articles/" + sha256(article.encode()).hexdigest() + "/"
            artifacts[prefix + "requests/plan.json"] = encode({"fingerprint": "a"*64, "answer": {
                "model": models["plan"], "choices": [{"finish_reason": "stop", "message": {"content": raw}}],
                "usage": {"cost": "1.25"}}})
            artifacts[prefix + "legends/qwen-plan.json"] = encode({"output": raw, "sha256": sha256(raw.encode()).hexdigest()})
            core.reserve_call(article+"/plan", article, "plan", "new_article", 2)
            core.settle(article+"/plan", "1.25")
            core.stage_result(article, "plan", {"status": "blocked", "reason": LEGENDS_PLAN_REASON})
        return core.db.serialize(), artifacts


def paid_visual_fixture():
    ledger, artifacts = paid_legends_fixture()
    core = Core(":memory:", checkpoint=ledger)
    with closing(core.db):
        for n in (1, 2):
            article = f"{JOB}/legends/{n}"
            core.clear_blocked_stage(article, "plan", LEGENDS_PLAN_REASON)
            for stage in ("plan", "draft", "edit"):
                core.stage_result(article, stage, {"status": "passed"})
            audit = {"issues": [], "claims": [], "style": "x" * (1103 if n == 1 else 1316),
                     "images": [{"subject": "Synthetic subject", "brief": f"Synthetic brief {slot}"}
                                for slot in range(7)]}
            prefix = "articles/" + sha256(article.encode()).hexdigest() + "/"
            operation = "editorial_and_image_plan"
            artifacts[prefix + "requests/" + operation + ".json"] = encode({
                "fingerprint": "a"*64, "answer": {
                "model": "anthropic/claude-sonnet-5.5",
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(audit)}}],
                "usage": {"cost": "1.50"}}})
            artifacts[prefix + "legends/qwen-visual-plan.json"] = encode(audit)
            core.reserve_call(article+"/"+operation, article, "visual_plan", "required_check", 2)
            core.settle(article+"/"+operation, "1.50")
            core.stage_result(article, "visual_plan", {"status": "blocked", "reason": LEGENDS_VISUAL_REASON})
        return core.db.serialize(), artifacts


def bound_legends_fixture(visual=False, *, header=True):
    from src.editorial_routerai_receipts import reply_proof

    ledger, artifacts = (paid_visual_fixture if visual else paid_legends_fixture)()
    step = "editorial_and_image_plan" if visual else "plan"
    for n in (1, 2):
        article = f"{JOB}/legends/{n}"
        key = "articles/" + sha256(article.encode()).hexdigest() + "/requests/" + step
        record = json.loads(artifacts[key + ".json"])
        operation = article + "/" + step
        model, fingerprint = record["answer"]["model"], record["fingerprint"]
        identifier = f"rai-fixture-{n}" if header else None
        record.update(reply_proof(operation, model, fingerprint, record["answer"], identifier))
        artifacts[key + ".json"] = encode(record)
        if header:
            artifacts[key + ".generation.json"] = encode({"schema": "zen-core/provider-generation-v1",
                "operation": operation, "generationId": identifier, "model": model, "fingerprint": fingerprint})
    return ledger, artifacts, key


def seedream_recovery_fixture():
    import base64
    ledger, artifacts = paid_visual_fixture()
    core = Core(":memory:", checkpoint=ledger)
    with closing(core.db):
        for n in (1, 2):
            article = f"{JOB}/legends/{n}"
            core.clear_blocked_stage(article, "visual_plan", LEGENDS_VISUAL_REASON)
            core.stage_result(article, "visual_plan", {"status": "passed"})
        core.stage_result(JOB+"/legends/1", "images", {"status": "passed"})
        article = JOB+"/legends/2"
        step = "image-03-attempt-2"
        operation = article+"/"+step
        prefix = "articles/" + sha256(article.encode()).hexdigest() + "/"
        core.reserve_call(article+"/image-03-attempt-1", article, "images", "missing_image", 2, slot=3)
        core.settle(article+"/image-03-attempt-1", "1.90")
        core.reserve_call(operation, article, "images", "image_correction", "1.92", slot=3)
        raw = b"synthetic fixture bytes"
        artifacts[prefix+"requests/"+step+".json"] = encode({"fingerprint": "b"*64,
            "answer": {"usage": {"cost": "1.9431711"}, "data": [{"b64_json": base64.b64encode(raw).decode()}]}})
        artifacts[prefix+"requests/"+step+".generation.json"] = encode({
            "schema": "zen-core/provider-generation-v1", "operation": operation,
            "model": "bytedance-seed/seedream-5-0-flash", "fingerprint": "b"*64, "generationId": "rai-fixture"})
        artifacts[prefix+"legends/attempts/"+step+".jpeg"] = raw
        core.stage_result(article, "images", {"status": "blocked", "reason": "actual_exceeds_reservation",
                                               "checks": {"slot_0": "passed"}})
        return core.db.serialize(), artifacts, {"id": JOB, "operation": operation}


def bridge(secret, route):
    return {
        "queue": {"schema": "zen-core/queue-v1", "stopped": False, "publicationAuthorized": False, "rssEnabled": False},
        "account": {"schema": "zen-core/account-status-v1", "executionEnabled": True, "observedAt": int(time()*1000),
                    "production": None, "claudyEditorial": None, "chat": None,
                    "productionLanes": dict.fromkeys(("cinema", "legends", "science"))},
        "executor-settings": {"schema": "zen-core/budget-policy-v1", "mainKop": 30000, "reserveKop": 5000},
    }[route]


class ChatResumeTest(unittest.TestCase):
    def test_a_push_cannot_open_private_storage_or_consume_the_queue(self):
        import os
        from unittest.mock import patch
        from src import editorial_zen_chat_resume as resume

        for event, enabled, runs in (("push", True, False), ("pull_request", True, False),
                                     ("schedule", False, False), ("schedule", True, True),
                                     ("workflow_dispatch", False, True), ("workflow_dispatch", True, True)):
            env = {"GITHUB_EVENT_NAME": event, "ZEN_CHAT_RESUME_ENABLED": str(enabled).lower()}
            with self.subTest(event=event, enabled=enabled), patch.dict(os.environ, env, clear=True), \
                    patch.object(resume, "GitHubStore") as store, patch("builtins.print"), \
                    patch.object(resume, "process", return_value="idle") as run:
                self.assertEqual(resume.main(), 0)
                self.assertEqual(store.call_count, int(runs))
                self.assertEqual(run.call_count, int(runs))
                if runs:
                    self.assertIs(run.call_args.kwargs["enabled"], enabled)

    def test_only_the_scheduled_or_manual_step_gets_resume_credentials(self):
        from pathlib import Path

        workflow = (Path(__file__).resolve().parents[1] /
                    ".github/workflows/zen-core-chat-resume.yml").read_text(encoding="utf-8")
        self.assertIn("  push:", workflow)
        self.assertIn("  workflow_dispatch:", workflow)
        self.assertIn("    - cron: '9,24,39,54 * * * *'", workflow)
        self.assertIn("python -m unittest tests.test_editorial_zen_chat_resume -q", workflow)
        command = "python -m src.editorial_zen_chat_resume"
        steps = [step for step in workflow.split("\n      - ") if command in step or "secrets." in step
                 or "ZEN_CHAT_DISPATCH_TOKEN" in step]
        self.assertEqual(len(steps), 1)
        self.assertIn(command, steps[0])
        self.assertIn("        if: github.event_name == 'workflow_dispatch' || "
                      "(github.event_name == 'schedule' && vars.ZEN_CHAT_RESUME_ENABLED == 'true')",
                      steps[0].splitlines())

    def test_strict_scope(self):
        for changes in ({"confirm": False}, {"articles": []}, {"articles": ["science/1", "legends/1"]},
                        {"articles": ["science/1", "science/1"]}, {"articles": ["science/10"]},
                        {"articles": [f"science/{n}" for n in range(1, 11)]},
                        {"command": "publish"}, {"release_stages": "qa"}, {"expiresAt": NOW + 1800001},
                        {"ledgerRevision": "invalid"}):
            with self.subTest(changes=changes):
                with self.assertRaises(CoreBlocked):
                    validate(encode(request(**changes)))

    def test_live_preflight_synthetic_ledger(self):
        store = Store(request(), fixture_ledger())
        payload = preflight(store, request(), "", bridge=bridge, guard_factory=lambda *a: lambda *b: 0)
        self.assertEqual(payload["ref"], "main")
        self.assertEqual(payload["inputs"]["pilot_articles"], "science/1")
        self.assertEqual(payload["inputs"]["pilot_channel"], "science")
        self.assertEqual(payload["inputs"]["pilot_passes"], "1")
        self.assertEqual(payload["inputs"]["release_stages"], "")
        self.assertEqual(payload["inputs"]["waive_lanes"], "")
        self.assertEqual(set(store.data), {REQUEST, STATE})

    def test_scoped_pilot_uses_owner_budget_up_to_approved_ceiling(self):
        row = request(schema=RETRY_SCHEMA, command="retry_cinema_images", articles=["cinema/1"])
        core = Core(":memory:", checkpoint=fixture_ledger(cinema_block="editorial_json_invalid"))
        with closing(core.db):
            article = JOB + "/science/1"
            core.reserve_call(article+"/fixture", article, "plan", "new_article", 300)
            core.settle(article+"/fixture", "300")
            ledger = core.db.serialize()
        for main, ready in ((30000, False), (50000, True)):
            def budget_bridge(secret, route):
                result = bridge(secret, route)
                if route == "executor-settings":
                    result["mainKop"] = main
                return result
            store = Store(row, ledger)
            if ready:
                payload = preflight(store, row, "", bridge=budget_bridge,
                                    guard_factory=lambda *a: lambda *b: 0)
                self.assertEqual(payload["inputs"]["release_stages"],
                                 "cinema/1:images:editorial_json_invalid")
            else:
                with self.assertRaisesRegex(CoreBlocked, "resume_budget_blocked"):
                    preflight(store, row, "", bridge=budget_bridge,
                              guard_factory=lambda *a: lambda *b: 0)
            self.assertEqual(store.data[STATE], ledger)

    def test_preflight_fails_closed(self):
        store = Store(request(), fixture_ledger())
        guard = lambda *a: lambda *b: 0
        with self.assertRaisesRegex(CoreBlocked, "resume_ledger_changed"):
            preflight(store, request(ledgerRevision="b" * 40), "", bridge=bridge, guard_factory=guard)
        with self.assertRaisesRegex(CoreBlocked, "resume_article_not_confirmed"):
            preflight(store, request(articles=["science/2"]), "", bridge=bridge, guard_factory=guard)
        with self.assertRaisesRegex(CoreBlocked, "resume_article_not_ready"):
            preflight(Store(request(), fixture_ledger("manual")), request(), "", bridge=bridge, guard_factory=guard)
        def stopped(secret, route):
            result = bridge(secret, route)
            if route == "queue":
                result["stopped"] = True
            return result
        with self.assertRaisesRegex(CoreBlocked, "resume_control_or_hold"):
            preflight(store, request(), "", bridge=stopped, guard_factory=guard)

    def test_scoped_cinema_retry_preflight(self):
        row = request(schema=RETRY_SCHEMA, command="retry_cinema_images", articles=["cinema/1", "cinema/2"])
        self.assertEqual(validate(encode(row)), row)
        ledger = fixture_ledger(cinema_block="image_semantic_review_rejected")
        store = Store(row, ledger)
        guard = lambda *a: lambda *b: 0
        payload = preflight(store, row, "", bridge=bridge, guard_factory=guard)
        self.assertEqual(payload["inputs"]["resume_ledger_revision"], REV)
        self.assertEqual(payload["inputs"]["pilot_passes"], "auto")
        self.assertEqual(payload["inputs"]["release_stages"],
                         "cinema/1:images:image_semantic_review_rejected,cinema/2:images:image_semantic_review_rejected")
        self.assertEqual(store.data[STATE], ledger)
        for changes in ({"articles": ["science/1"]}, {"articles": ["cinema/1", "science/1"]},
                        {"confirm": False}, {"command": "resume_pilot"}):
            with self.assertRaises(CoreBlocked):
                validate(encode({**row, **changes}))
        for invalid in (fixture_ledger(), fixture_ledger(cinema_block="quality_gate_incomplete"),
                        fixture_ledger("manual", cinema_block="image_semantic_review_rejected")):
            with self.assertRaises(CoreBlocked):
                preflight(Store(row, invalid), row, "", bridge=bridge, guard_factory=guard)
        with self.assertRaisesRegex(CoreBlocked, "resume_ledger_changed"):
            CloudCore(store).access(lambda c: self.fail("stale revision must not execute"),
                                    change=True, expected_revision="b" * 40)

    def test_cinema_image_recovery_preflight(self):
        row = request(schema=RETRY_SCHEMA, command="retry_cinema_images", articles=["cinema/1", "cinema/2"])
        for reason in ("image_duplicate", "image_semantically_near_duplicate", "editorial_json_invalid",
                       "routerai_length_retry_exhausted"):
            with self.subTest(reason=reason):
                ledger = fixture_ledger(cinema_block=reason)
                store = Store(row, ledger)
                payload = preflight(store, row, "", bridge=bridge, guard_factory=lambda *a: lambda *b: 0)
                self.assertEqual(payload["inputs"]["release_stages"],
                                 f"cinema/1:images:{reason},cinema/2:images:{reason}")

    def test_cinema_429_release_requires_exact_retained_charge(self):
        row = request(schema=RETRY_SCHEMA, command="retry_cinema_images", articles=["cinema/1"])
        guard = lambda *a: lambda *b: 0
        ledger = fixture_ledger(cinema_block="routerai_http_429")
        with self.assertRaisesRegex(CoreBlocked, "recovery_reason_not_releasable"):
            preflight(Store(row, ledger), row, "", bridge=bridge, guard_factory=guard)
        core = Core(":memory:", checkpoint=ledger)
        with closing(core.db):
            article = JOB + "/cinema/1"
            operation = article + "/cinema-fresh-gallery-recovery"
            core.clear_blocked_stage(article, "images", "routerai_http_429")
            core.reserve_call(operation, article, "images", "required_check", 8)
            core.retain_bounded_uncertain(operation, 8, "a"*64)
            core.stage_result(article, "images", {"status": "blocked", "reason": "routerai_http_429"})
            ledger = core.db.serialize()
        store = Store(row, ledger)
        payload = preflight(store, row, "", bridge=bridge, guard_factory=guard)
        self.assertEqual(payload["inputs"]["release_stages"], "cinema/1:images:routerai_http_429")
        self.assertEqual(store.data[STATE], ledger)

    def test_archived_science_visual_retry_keeps_images_and_requires_legacy_scope(self):
        row = request(schema=SCIENCE_REVIEW_SCHEMA, command="retry_archived_science_visual",
                      articles=["science/1"])
        self.assertEqual(validate(encode(row)), row)
        for articles in (["legends/1"], ["science/1", "science/2", "science/3"]):
            with self.assertRaises(CoreBlocked):
                validate(encode({**row, "articles": articles}))
        core = Core(":memory:", checkpoint=fixture_ledger())
        with closing(core.db):
            article = JOB + "/science/1"
            for stage in ("plan", "draft", "edit", "visual_plan", "images"):
                core.stage_result(article, stage, {"status": "passed"})
            core.stage_result(article, "qa", {"status": "blocked",
                                              "reason": "article_visual_review_rejected"})
            with core.db:
                for slot in range(7):
                    core.db.execute("INSERT INTO images VALUES (?,?,?)", (article, slot, "{}"))
            guard = lambda *a: lambda *b: 0
            with self.assertRaises(CoreBlocked):
                preflight(Store(row, core.db.serialize()), row, "", bridge=bridge, guard_factory=guard)
            with core.db:
                intent = json.loads(core.db.execute("SELECT intent FROM jobs WHERE id=?", (JOB,)).fetchone()[0])
                intent["lengthPolicy"] = "v1"
                core.db.execute("UPDATE jobs SET intent=? WHERE id=?", (json.dumps(intent), JOB))
            ledger = core.db.serialize()
            store = Store(row, ledger)
            # A ledger state and seven slots alone do not prove a reusable review.
            with self.assertRaisesRegex(CoreBlocked, "science_visual_saved_evidence_unverified"):
                preflight(store, row, "", bridge=bridge, guard_factory=guard)
            self.assertEqual(store.data[STATE], ledger)
            with core.db:
                core.db.execute("DELETE FROM images WHERE article=? AND slot=6", (article,))
            with self.assertRaisesRegex(CoreBlocked, "recovery_reason_not_releasable"):
                preflight(Store(row, core.db.serialize()), row, "", bridge=bridge, guard_factory=guard)

    def test_archived_science_ordered_visual_retry_uses_the_stored_reason(self):
        # The whole-set review refuses in two ways. The ordered one leaves every
        # accepted image in place too, so it must be resumable under its own code.
        row = request(schema=SCIENCE_REVIEW_SCHEMA, command="retry_archived_science_visual",
                      articles=["science/1"])
        core = Core(":memory:", checkpoint=fixture_ledger())
        with closing(core.db):
            article = JOB + "/science/1"
            for stage in ("plan", "draft", "edit", "visual_plan", "images"):
                core.stage_result(article, stage, {"status": "passed"})
            core.stage_result(article, "qa", {"status": "blocked",
                                              "reason": "article_ordered_visual_review_rejected"})
            with core.db:
                for slot in range(7):
                    core.db.execute("INSERT INTO images VALUES (?,?,?)", (article, slot, "{}"))
                intent = json.loads(core.db.execute("SELECT intent FROM jobs WHERE id=?", (JOB,)).fetchone()[0])
                intent["lengthPolicy"] = "v1"
                core.db.execute("UPDATE jobs SET intent=? WHERE id=?", (json.dumps(intent), JOB))
            guard = lambda *a: lambda *b: 0
            with self.assertRaisesRegex(CoreBlocked, "science_visual_saved_evidence_unverified"):
                preflight(Store(row, core.db.serialize()), row, "", bridge=bridge, guard_factory=guard)

    def test_scoped_paid_legends_replay(self):
        row = request(schema=LEGENDS_RETRY_SCHEMA, command="replay_legends_plan",
                      articles=["legends/1", "legends/2"])
        self.assertEqual(validate(encode(row)), row)
        ledger, artifacts = paid_legends_fixture()
        store = Store(row, ledger)
        store.data.update(artifacts)
        guard = lambda *a: lambda *b: 0
        payload = preflight(store, row, "", bridge=bridge, guard_factory=guard)
        self.assertEqual(payload["inputs"]["resume_ledger_revision"], REV)
        self.assertEqual(payload["inputs"]["release_stages"],
                         "legends/1:plan:"+LEGENDS_PLAN_REASON+",legends/2:plan:"+LEGENDS_PLAN_REASON)
        self.assertEqual(store.data[STATE], ledger)
        for key in artifacts:
            broken = Store(row, ledger)
            broken.data.update(artifacts)
            del broken.data[key]
            with self.assertRaisesRegex(CoreBlocked, "saved_legends_plan_not_verified"):
                preflight(broken, row, "", bridge=bridge, guard_factory=guard)
        for bad in (["cinema/1"], ["legends/1", "legends/2", "legends/3"]):
            with self.assertRaises(CoreBlocked):
                validate(encode({**row, "articles": bad}))

    def test_scoped_paid_visual_replay(self):
        row = request(schema=VISUAL_RETRY_SCHEMA, command="replay_legends_visual",
                      articles=["legends/1", "legends/2"])
        self.assertEqual(validate(encode(row)), row)
        ledger, artifacts = paid_visual_fixture()
        store = Store(row, ledger)
        store.data.update(artifacts)
        guard = lambda *a: lambda *b: 0
        payload = preflight(store, row, "", bridge=bridge, guard_factory=guard)
        self.assertEqual(payload["inputs"]["resume_ledger_revision"], REV)
        self.assertEqual(payload["inputs"]["release_stages"],
                         "legends/1:visual_plan:"+LEGENDS_VISUAL_REASON+
                         ",legends/2:visual_plan:"+LEGENDS_VISUAL_REASON)
        self.assertEqual(store.data[STATE], ledger)
        for key in artifacts:
            if "visual" not in key and "editorial_and_image_plan" not in key:
                continue
            broken = Store(row, ledger)
            broken.data.update(artifacts)
            del broken.data[key]
            with self.assertRaisesRegex(CoreBlocked, "saved_legends_visual_not_verified"):
                preflight(broken, row, "", bridge=bridge, guard_factory=guard)

    def test_bound_plan_and_visual_replies_accept_matching_or_never_issued_generation_headers(self):
        for visual, schema, command in ((False, LEGENDS_RETRY_SCHEMA, "replay_legends_plan"),
                                        (True, VISUAL_RETRY_SCHEMA, "replay_legends_visual")):
            row = request(schema=schema, command=command, articles=["legends/1", "legends/2"])
            for header in (True, False):
                ledger, artifacts, _ = bound_legends_fixture(visual, header=header)
                store = Store(row, ledger)
                store.data.update(artifacts)
                before = store.data.copy()
                with self.subTest(visual=visual, header=header):
                    payload = preflight(store, row, "", bridge=bridge, guard_factory=lambda *_: lambda *_: 0)
                    self.assertEqual(payload["inputs"]["resume_ledger_revision"], REV)
                    self.assertEqual(store.data, before)

    def test_conflicting_restore_never_claims_or_dispatches_either_legends_replay(self):
        from unittest.mock import Mock

        def check(store, row, secret):
            return preflight(store, row, secret, bridge=bridge, guard_factory=lambda *_: lambda *_: 0)

        for visual, schema, command in ((False, LEGENDS_RETRY_SCHEMA, "replay_legends_plan"),
                                        (True, VISUAL_RETRY_SCHEMA, "replay_legends_visual")):
            row = request(schema=schema, command=command, articles=["legends/1", "legends/2"])
            ledger, artifacts, key = bound_legends_fixture(visual)
            answer, header = key + ".json", key + ".generation.json"
            record, receipt = json.loads(artifacts[answer]), json.loads(artifacts[header])
            for name, value in ((header, None), (header, b"broken"),
                                (header, encode({**receipt, "operation": JOB + "/legends/1/plan"})),
                                (header, encode({**receipt, "generationId": "rai-unrelated"})),
                                (answer, encode({**record, "replySha256": "0"*64})),
                                (answer, encode({**record, "provider": "claudy"})),
                                (answer, encode({**record, "requestModel": "other"}))):
                store = Store(row, ledger)
                store.data.update(artifacts)
                if value is None:
                    del store.data[name]
                else:
                    store.data[name] = value
                before = store.data.copy()
                submit = Mock()
                with self.subTest(visual=visual, key=name):
                    self.assertEqual(process(store, "", "", enabled=True, clock=lambda: NOW,
                                             planner=check, submit=submit), "blocked")
                    submit.assert_not_called()
                    receipt_data = json.loads(store.data.pop(RECEIPTS + ID + ".json"))
                    stage = "visual" if visual else "plan"
                    self.assertEqual(receipt_data["reason"], f"saved_legends_{stage}_not_verified")
                    self.assertEqual(store.data, before)

    def test_legacy_numeric_price_never_rounds_to_an_equal_plan_or_image_reservation(self):
        from src.editorial_seedream_billing import reconcile_saved_image

        ledger, artifacts = paid_legends_fixture()
        store = Store()
        article = JOB + "/legends/1"
        key = "articles/" + sha256(article.encode()).hexdigest() + "/requests/plan.json"
        store.data = {**artifacts, key: artifacts[key].replace(b'"1.25"', b'1.25000000000000001')}
        c = Core(":memory:", checkpoint=ledger)
        with closing(c.db), self.assertRaisesRegex(CoreBlocked, "saved_legends_plan_not_verified"):
            verify_paid_legends_plan(store, c, article)

        ledger, artifacts, hold = seedream_recovery_fixture()
        key = next(k for k in artifacts if k.endswith("requests/image-03-attempt-2.json"))
        store.data = {**artifacts, key: artifacts[key].replace(b'"1.9431711"', b'1.92000000000000001')}
        before = store.data.copy()
        c = Core(":memory:", checkpoint=ledger)
        with closing(c.db):
            result = reconcile_saved_image(store, c, {JOB + "/legends/2"}, hold)
            self.assertEqual(result["actualRub"], "1.92000000000000001")
        self.assertEqual(before, store.data)

    def test_seedream_finance_recovery_preflight_is_read_only(self):
        row = request(schema=SEEDREAM_RECOVERY_SCHEMA, command="recover_seedream_charge",
                      articles=["legends/1", "legends/2"])
        self.assertEqual(validate(encode(row)), row)
        ledger, artifacts, hold = seedream_recovery_fixture()
        store = Store(row, ledger)
        store.data.update(artifacts)
        def held(secret, route):
            result = bridge(secret, route)
            if route == "account":
                result["productionLanes"]["legends"] = {**hold, "startedAt": NOW}
            return result
        guard = lambda *a: lambda *b: 0
        payload = preflight(store, row, "", bridge=held, guard_factory=guard)
        self.assertEqual(payload["inputs"]["release_stages"], "seedream:reconcile_saved_image")
        self.assertEqual(payload["inputs"]["resume_ledger_revision"], REV)
        self.assertEqual(store.data[STATE], ledger)
        with self.assertRaisesRegex(CoreBlocked, "seedream_recovery_pending_scope_invalid"):
            preflight(store, row, "", bridge=bridge, guard_factory=guard)
        for key in artifacts:
            if "image-03-attempt-2" not in key:
                continue
            broken = Store(row, ledger)
            broken.data.update(artifacts)
            del broken.data[key]
            with self.assertRaisesRegex(CoreBlocked, "seedream_recovery_evidence_invalid"):
                preflight(broken, row, "", bridge=held, guard_factory=guard)

        # A modern reply must also match its generation and its exact original
        # payload before this separate accounting path can reopen the image stage.
        from src.editorial_routerai_receipts import reply_proof
        reply = next(name for name in artifacts if name.endswith("/requests/image-03-attempt-2.json"))
        receipt = reply[:-5] + ".generation.json"
        generation = json.loads(artifacts[receipt])
        record = json.loads(artifacts[reply])
        record.update(reply_proof(generation["operation"], generation["model"], record["fingerprint"],
                                  record["answer"], generation["generationId"]))
        store.data[reply] = encode(record)
        self.assertEqual(preflight(store, row, "", bridge=held, guard_factory=guard), payload)
        store.data[receipt] = encode({**generation, "generationId": "rai-unrelated"})
        restored = dict(store.data)
        with self.assertRaisesRegex(CoreBlocked, "seedream_recovery_evidence_invalid"):
            preflight(store, row, "", bridge=held, guard_factory=guard)
        self.assertEqual(store.data, restored)

    def test_dry_run_and_replay(self):
        store = Store(request())
        calls = []
        def submit(*a):
            calls.append(a)
        args = {"clock": lambda: NOW, "planner": lambda *a: {}, "submit": submit}
        self.assertEqual(process(store, "", "", **args), "preflight_passed")
        self.assertEqual(process(store, "", "", enabled=True, **args), "already_recorded")
        self.assertEqual(calls, [])
        self.assertNotIn(CLAIMS + ID + ".json", store.data)

    def test_dispatch_at_most_once_and_uncertain(self):
        store = Store(request())
        calls = []
        def submit(*a):
            self.assertIn(CLAIMS + ID + ".json", store.data)
            calls.append(a)
            raise RuntimeError("PRIVATE_FIXTURE_SECRET")
        args = {"enabled": True, "clock": lambda: NOW, "planner": lambda *a: {}, "submit": submit}
        self.assertEqual(process(store, "", "", **args), "dispatch_unknown")
        self.assertEqual(process(store, "", "", **args), "already_recorded")
        self.assertEqual(len(calls), 1)
        self.assertNotIn(b"PRIVATE_FIXTURE_SECRET", store.data[RECEIPTS + ID + ".json"])
        del store.data[RECEIPTS + ID + ".json"]
        self.assertEqual(process(store, "", "", **args), "claim_requires_reconciliation")
        self.assertEqual(len(calls), 1)

    def test_safe_preflight_diagnostics_and_no_claim(self):
        for enabled in (False, True):
            for error, expected in (
                (CoreBlocked("resume_ledger_changed"), "resume_ledger_changed"),
                (CoreBlocked("resume_budget_blocked"), "resume_budget_blocked"),
                (CoreBlocked("chat_bridge_account_http_403"), "chat_bridge_account_http_403"),
                (CoreBlocked("recovery_state_changed"), "recovery_state_changed"),
                (CoreBlocked("PRIVATE_FIXTURE_SECRET"), "resume_preflight_unavailable"),
                (RuntimeError("resume_budget_blocked"), "resume_preflight_unavailable"),
            ):
                with self.subTest(enabled=enabled, expected=expected):
                    store = Store(request())
                    def blocked(*args):
                        raise error
                    self.assertEqual(process(store, "", "", enabled=enabled,
                                             clock=lambda: NOW, planner=blocked,
                                             submit=lambda *a: self.fail("blocked preflight dispatched")), "blocked")
                    receipt = json.loads(store.data[RECEIPTS + ID + ".json"])
                    self.assertEqual(receipt["reason"], expected)
                    self.assertNotIn("PRIVATE_FIXTURE_SECRET", json.dumps(receipt))
                    self.assertNotIn(CLAIMS + ID + ".json", store.data)

    def test_expired_never_calls_planner(self):
        store = Store(request())
        def forbidden(*a):
            raise AssertionError("unexpected call")
        self.assertEqual(process(store, "", "", enabled=True, clock=lambda: NOW + 60001,
                                 planner=forbidden, submit=forbidden), "expired")


if __name__ == "__main__":
    unittest.main()
