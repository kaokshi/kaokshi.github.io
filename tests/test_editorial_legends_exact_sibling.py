"""Only synthetic exact-sibling resume tests, through the private executor."""
from contextlib import ExitStack, nullcontext
from decimal import Decimal
import json
import unittest
from unittest.mock import Mock, patch


class LegendsExactSiblingTest(unittest.TestCase):
    def test_only_opt_in_exact_duplicate_skips_qa_and_checks_replacement(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-exact-sibling", "parity"),
                         "legends exact sibling verified")

    def test_old_paid_replay_and_new_local_proof_survive_interruption_without_double_spend(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-exact-sibling", "resume"),
                         "legends exact sibling verified")

    def test_unknown_evidence_and_unapproved_cost_stop_before_any_new_review(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-exact-sibling", "blocked"),
                         "legends exact sibling verified")


def verify_exact_sibling(Fixture, job, group):
    from src import editorial_images as images, editorial_routerai_two_articles as pipeline
    from src.editorial_memory import digest
    from src.editorial_zen_core import Core, CoreBlocked
    from src.editorial_zen_executor import MeteredRouter, Pause, Session, execute
    from tests.test_editorial_legends_repeat import _activate_pilot

    channel = "legends"
    key = f"{job}/{channel}/1"
    prefix = "articles/" + digest(key) + "/"
    first, replacement = "image-01-attempt-1", "image-01-attempt-2"
    qas, correction, retry = (first + "-" + check for check in ("qas", "correction", "retry-check"))
    proof = prefix + f"inputs/legends-exact-sibling-{first}.json"
    shot_pin = prefix + "inputs/legends-shot-requirements-v1.json"
    retained = prefix + f"legends/attempts/{first}.jpeg"
    foreign = f"{job}/science/1"
    fix = "Render the same synthetic assignment from a distinct viewpoint."
    conflict = "image_repeated_frame_request_history"

    orphan_artifacts = {"primary": qas + ".generation.json",
                        "length": qas + "-length-retry.generation.json",
                        "features": first + "-features-qas-length-retry.generation.json",
                        "downstream": replacement + ".generation.json"}
    # These are isolated fixtures for an incomplete restore, not invented receipts.
    broken = b'{"fixture":"unresolved historical subject"}'
    replay_blockers = {"pin": proof, "lost-pin": proof,
                       "contradiction": prefix + f"requests/{qas}.generation.json",
                       "lost-predecessor": prefix + f"requests/{retry}.generation.json",
                       "orphan-correction": prefix + f"requests/{correction}.generation.json",
                       "paid-receipt-conflict": prefix + f"requests/{qas}.generation.json"}

    def exercise(*, shot=3, previous=False, candidate="exact", old_fix=False, pause=None, case=None):
        f = Fixture()
        f.bad_score = False
        state = {"before_slot": True, "paused": False, "denied": False, "correction_allowed": case != "account"}
        calls, claimed = [], []
        generate, chat, capture = MeteredRouter.generate, MeteredRouter.chat, Session.evidence
        original, novel = f.raw[channel][:2]
        dispatch = f.transport

        def transport(endpoint, token, body=None, **options):
            if body is not None and f.operation.get() in ((channel, qas), (channel, replacement + "-qas")):
                options["on_generation_id"]("rai-synthetic-sibling-qa")
            return dispatch(endpoint, token, body, **options)

        f.transport = transport
        frames = {"exact": original, "clean": novel,
                  "metadata": original[:2] + bytes.fromhex("fffe0005616263") + original[2:]}
        f.replies[qas] = {"passed": True, "issues": [], "evidence": "Synthetic favourable reviewer.",
                         "required_features": [{"index": 0, "visible": True, "evidence": "Fixture."}]}
        if old_fix:
            f.replies[qas]["fix"] = fix
        f.replies[correction], f.replies[retry] = {"fix": fix}, {"compatible": True}
        if case == "reject-novel":
            f.replies[replacement + "-qas"] = {
                "passed": False, "issues": ["Synthetic frame doesn't match the assigned scene."], "evidence": "Fixture.",
                "required_features": [{"index": 0, "visible": False, "evidence": "Fixture lacks feature."}]}
        if shot == 1:
            f.store.data[shot_pin] = pipeline.json_bytes({"version": 1})
        guard_revision = int(case == "approval")
        if guard_revision:
            f.cloud.access(lambda c: c.apply_mode(job, "semi_autonomous", guard_revision), change=True)

        def selected(*groups):
            return {k: v for k, v in f.store.data.items() if k.startswith(tuple(prefix + g for g in groups))}

        def ledger(article=key):
            return f.cloud.access(lambda c: dict(c.db.execute(
                "SELECT id,actual FROM spend WHERE article=? ORDER BY id", (article,))))

        def steps():
            return {step for lane, step in f.sent if lane == channel}

        def account(action, batch, operation, outcome=None, **options):
            if action == "claim":
                step = operation.rsplit("/", 1)[-1]
                claimed.append(step)
                if step == correction and not state["correction_allowed"]:
                    raise CoreBlocked("account_claim_rejected")
            return {}

        def run(target=None, *, deny=False):
            never = Mock(side_effect=AssertionError("unexpected balance, provider, or account write"))
            execute(f.cloud, key, "fixture", target=target, transport=never if deny else f.transport,
                    guard=lambda *_: guard_revision, account=never if deny else account,
                    balance=never if deny else lambda _: 1000, claudy=never)
            never.assert_not_called()

        def reserve(c, operation, article=key):
            c.reserve_call(article + "/" + operation, article, "images", "required_check", "0.001")

        def generate_frame(router, lane, stage, prompt, reserve_cost, retain):
            if stage == first:
                if state["before_slot"]:
                    raise Pause("fixture_after_first_accepted_sibling")
                f.raw[channel][1] = frames[candidate]
            elif stage == replacement:
                f.raw[channel][1] = novel
            out = generate(router, lane, stage, prompt, reserve_cost, retain)
            if stage == first and not state["denied"]:
                state["denied"] = True
                if case in orphan_artifacts:
                    f.store.data[prefix + "requests/" + orphan_artifacts[case]] = broken
                if case == "ledger":
                    f.cloud.access(lambda c: reserve(c, qas + "-length-retry"), change=True)
                if case == "approval":
                    def revoke(c):
                        with c.db:
                            c.db.execute("DELETE FROM approvals WHERE article=? AND stage='images'", (key,))
                    f.cloud.access(revoke, change=True)
                if case == "shared":
                    def encumber(c):
                        remaining = c.budget(c.day())["mainRemainingRub"]
                        c.reserve_call(foreign + "/plan", foreign, "plan", "new_article", remaining)
                    f.cloud.access(encumber, change=True)
            return out

        def inspect_review(router, lane, stage, role, prompt, cap, **kwargs):
            calls.append(stage)
            if stage in (qas, replacement + "-qas"):
                raw = frames[candidate] if stage == qas else novel
                with images.decode_candidate(raw)[0] as decoded:
                    assert kwargs["pictures"] == (pipeline.thumbnail(decoded),), stage
            if pause == "before-correction" and stage == correction and not state["paused"]:
                state["paused"] = True
                raise Pause("fixture_before_local_correction")
            result = chat(router, lane, stage, role, prompt, cap, **kwargs)
            if stage == pause and not state["paused"]:
                state["paused"] = True
                raise Pause("fixture_after_settled_receipt")
            return result

        def evidence(session, name, data):
            capture(session, name, data)
            if case == "reject-novel" and name.endswith(replacement + "-qa.json"):
                result = json.loads(data)
                assert result["status"] == "rejected" and result["qwen"]["passed"] is False
                raise Pause("fixture_after_rejected_replacement")

        scope = {"ledger": conflict, "approval": "human_stage_approval_required",
                 "account": "account_claim_rejected", "shared": "daily_budget_exhausted",
                 **dict.fromkeys(orphan_artifacts, conflict)}

        def blocked(reason):
            try:
                run("images")
            except CoreBlocked as exc:
                assert str(exc) == reason, (case, str(exc), reason)
            else:
                raise AssertionError(("expected image stop", case))

        with ExitStack() as stack:
            f.install(stack)
            stack.enter_context(patch("time.time", return_value=1796126400.0))
            stack.enter_context(patch.object(MeteredRouter, "generate", new=generate_frame))
            stack.enter_context(patch.object(MeteredRouter, "chat", new=inspect_review))
            stack.enter_context(patch.object(Session, "evidence", new=evidence))
            if shot == 3:
                _activate_pilot(stack, pipeline)
            if case == "shared":
                # Keep the actual shared-ledger reservation transaction. Use
                # main allowance only in this isolated duplicate stress case.
                init = Core.__init__

                def main_only(c, *args, **kwargs):
                    init(c, *args, **kwargs)
                    c.reserve = Decimal(0)

                stack.enter_context(patch.object(Core, "__init__", new=main_only))

            if guard_revision:
                run("visual_plan")
                f.cloud.access(lambda c: c.approve_stage(key, "images"), change=True)
            run("images")
            cover = selected("accepted/", "legends/images/")
            assert len(cover) == 3 and prefix + "accepted/0.json" in cover
            assert json.loads(cover[prefix + "accepted/0.json"])["original_sha256"] == digest(original)
            assert json.loads(f.store.data[shot_pin]) == {"version": min(shot, 2)}
            assert first not in steps()
            earlier = steps()
            state["before_slot"] = False
            if case in scope:
                blocked(scope[case])
            else:
                old_path = (patch.object(Session, "skip_exact_sibling_review", return_value=False, create=True)
                            if previous else nullcontext())
                with old_path:
                    run("images")

            if pause:
                assert state["paused"] and not selected("delivery/")
                frozen = selected("requests/", "accepted/", "legends/images/", "inputs/")
                billed = ledger()
                sent = steps()
                if case in replay_blockers:
                    artifact = replay_blockers[case]
                    if case == "lost-pin":
                        del f.store.data[artifact]
                    else:
                        f.store.data[artifact] = broken
                    reason = {"paid-receipt-conflict": "routerai_checkpoint_evidence_invalid",
                              "orphan-correction": "routerai_reply_missing_after_dispatch"}.get(case, conflict)
                    blocked(reason)
                    assert (steps(), ledger()) == (sent, billed)
                    assert all(f.store.data[name] == raw for name, raw in frozen.items() if name != artifact)
                    assert f.store.data.get(artifact) == (None if case == "lost-pin" else broken)
                    return
                if pause == qas:
                    assert proof not in f.store.data and billed[key + "/" + qas] is not None
                    assert prefix + f"requests/{qas}.generation.json" in frozen
                if pause in (correction, retry):
                    assert proof in f.store.data and billed[key + "/" + pause] is not None
                run("images")
                assert all(f.store.data[name] == raw for name, raw in frozen.items())
                assert all(ledger()[operation] == actual for operation, actual in billed.items())

            if case in scope:
                assert steps() == earlier | {first}
                assert claimed[-1] == (correction if case == "account" else first)
                assert qas not in calls and replacement + "-qas" not in calls
                assert selected("accepted/", "legends/images/") == cover and not selected("delivery/")
                assert f.store.data[retained] == original
                if case in orphan_artifacts:
                    assert f.store.data[prefix + "requests/" + orphan_artifacts[case]] == broken
                if case == "ledger":
                    assert ledger()[key + "/" + qas + "-length-retry"] is None
                if case in {"approval", "account", "shared"}:
                    assert proof in f.store.data
                    assert key + "/" + correction not in ledger()
                    frozen = selected("requests/", "accepted/", "legends/images/", "inputs/")
                    if case == "approval":
                        f.cloud.access(lambda c: c.approve_stage(key, "images"), change=True)
                    elif case == "account":
                        state["correction_allowed"] = True
                    else:
                        assert ledger(foreign) == {foreign + "/plan": None}
                        f.cloud.access(lambda c: c.release_unsent(foreign + "/plan"), change=True)
                    run("images")
                    assert all(f.store.data[name] == raw for name, raw in frozen.items())
                    assert qas not in steps() and {correction, retry, replacement + "-qas"} <= steps()
                return

            if case == "reject-novel":
                assert steps() == earlier | {first, correction, retry, replacement, replacement + "-qas"}
                assert selected("accepted/", "legends/images/") == cover and not selected("delivery/")
                return

            used_skip = shot == 3 and candidate == "exact" and not previous
            assert (proof in f.store.data) is used_skip
            assert (qas not in steps()) is used_skip
            rejected = [json.loads(raw) for name, raw in selected("reports/").items()
                        if name.endswith(f"/{first}-qa.json")]
            assert len(rejected) == 1
            if used_skip:
                review = rejected[0]
                assert review["status"] == "rejected" and review["local_issues"] == ["image_duplicate"]
                assert review["review_skipped"] == "accepted_earlier_frame_duplicate" and "qwen" not in review
                assert json.loads(f.store.data[proof]) == {
                    "schema": "zen-core/legends-exact-sibling-v1", "operation": key + "/" + qas,
                    "siblingSlot": 0, "originalSha256": digest(original),
                    "acceptedSha256": json.loads(cover[prefix + "accepted/0.json"])["sha256"],
                }
                assert {correction, retry, replacement + "-qas"} <= steps()
                assert all(not name.startswith(prefix + f"requests/{qas}.") for name in f.store.data)
                assert all(step.rsplit("/", 1)[-1] != qas for step in ledger())
            if candidate != "clean":
                assert rejected[0]["status"] == "rejected"
                assert rejected[0]["local_issues"] == ["image_duplicate"]
                assert f.store.data[retained] == frames[candidate]
            assert all(f.store.data[name] == raw for name, raw in cover.items())
            assert json.loads(f.store.data[prefix + "accepted/1.json"])["original_sha256"] == digest(novel)
            if pause in (qas, correction, retry):
                assert calls.count(pause) == 2

            run("qa")
            sealed_calls = steps()
            run("package", deny=True)
            f.verify(channel)
            frozen = selected("requests/", "accepted/", "legends/images/", "delivery/")
            settled = ledger()
            assert all(cost is not None for cost in settled.values())
            run(deny=True)
            assert steps() == sealed_calls and ledger() == settled
            assert selected("requests/", "accepted/", "legends/images/", "delivery/") == frozen
            return {
                "fingerprints": {step: json.loads(f.store.data[prefix + f"requests/{step}.json"])["fingerprint"]
                                 for step in sealed_calls},
                "files": selected("accepted/", "legends/images/", "delivery/"),
                "operations": sealed_calls - earlier,
            }

    if group == "parity":
        old, fresh = exercise(previous=True), exercise()
        assert old["operations"] - fresh["operations"] == {qas} and len(old["operations"]) == 17
        assert fresh["operations"] <= old["operations"] and len(fresh["operations"]) == 16
        assert {k: v for k, v in old["fingerprints"].items() if k != qas} == fresh["fingerprints"]
        assert old["files"] == fresh["files"]
        old, fresh = exercise(previous=True, old_fix=True), exercise(old_fix=True)
        assert old["operations"] - fresh["operations"] == {qas} and fresh["operations"] - old["operations"] == {correction}
        assert len(old["operations"]) == len(fresh["operations"]) == 16
        assert all(fresh["fingerprints"][step] == old["fingerprints"][step]
                   for step in old["fingerprints"].keys() & fresh["fingerprints"].keys())
        assert old["files"] == fresh["files"]
        for version in (1, 2):
            assert exercise(shot=version) == exercise(shot=version, previous=True)
        for candidate in ("clean", "metadata"):
            assert exercise(candidate=candidate) == exercise(candidate=candidate, previous=True)
        exercise(case="reject-novel")
    elif group == "resume":
        assert exercise(previous=True, pause=qas) == exercise(previous=True)
        for pause_at in (correction, retry):
            assert exercise(pause=pause_at) == exercise()
        for case in replay_blockers:
            if case == "lost-pin":
                exercise(pause=correction, case=case)
            elif case == "paid-receipt-conflict":
                exercise(previous=True, pause=qas, case=case)
            else:
                exercise(pause="before-correction", case=case)
    else:
        assert group == "blocked"
        for case in (*orphan_artifacts, "ledger", "approval", "account", "shared"):
            exercise(case=case)
