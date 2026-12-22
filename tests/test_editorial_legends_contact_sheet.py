"""Offline: malformed whole-gallery QA is not a valid advisory finding."""
from contextlib import ExitStack
import json
import unittest
from unittest.mock import Mock, patch

DUPLICATE = '{"passed":true,"passed":false,"issues":[],"best_cover_slot":0}'
NESTED = ('{"passed":false,"issues":["Fixture finding"],"best_cover_slot":0,'
          '"notes":{"seen":true,"seen":false}}')
WRONG_COVER = '{"passed":"yes","issues":[],"best_cover_slot":99}'
NO_VERDICT = '{"issues":[null],"best_cover_slot":false}'
UNDEFINED = '{"passed":true,"issues":[],"best_cover_slot":0,"notes":{"uncertainty":NaN}}'
NO_FINDING = '{"passed":false,"issues":[],"best_cover_slot":0}'
ADVISORY = {"passed": False, "issues": ["Fixture covering a repeated narrative moment."],
            "best_cover_slot": 4}
BLOCKER = "image_decision_ambiguous"


class LegendsContactSheetTest(unittest.TestCase):
    def test_strict_verdict_does_not_infer_an_advisory_for_missing_evidence(self):
        from src.editorial_routerai_two_articles import legends_contact_sheet_response
        from src.editorial_zen_core import CoreBlocked

        base = {"passed": True, "issues": [], "best_cover_slot": 0}
        for raw in (DUPLICATE, NESTED, WRONG_COVER, NO_VERDICT, NO_FINDING, UNDEFINED, "", "{}", "[]", "{"):
            with self.subTest(raw=raw), self.assertRaisesRegex(CoreBlocked, BLOCKER):
                legends_contact_sheet_response(raw, 7)
        for key, invalid in {"passed": (0, "true", None), "best_cover_slot": (-1, 7, True, 1.0, "2", None),
                             "issues": (None, {}, "note", [""], ["  "], [False], [{}])}.items():
            for value in invalid:
                with self.subTest(key=key, value=value), self.assertRaisesRegex(CoreBlocked, BLOCKER):
                    legends_contact_sheet_response(json.dumps({**base, key: value}), 7)
        # A real finding or an identified alternative cover is advisory, not a
        # rejected image. Use bound checks against the actual number of frames.
        for reply in (base, ADVISORY, {**base, "passed": False, "best_cover_slot": 6},
                      {**base, "passed": False, "issues": ["Fixture observation"]}):
            with self.subTest(reply=reply):
                self.assertEqual(legends_contact_sheet_response(json.dumps(reply), 7), reply)

    def test_stops_only_legends_before_package_and_keeps_paid_frame_evidence(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-contact-sheet"),
                         "legends contact sheet verified")


def verify_contact_sheet_review(Fixture, job, prose, paragraph):
    from src import editorial_routerai_two_articles as pipeline
    from src import editorial_zen_core as ledger_policy
    from src.editorial_memory import digest
    from src.editorial_zen_core import CoreBlocked
    from src.editorial_zen_executor import Pause, Session, execute
    from src.editorial_zen_parallel import FILES

    channel = "legends"
    key = f"{job}/{channel}/1"
    prefix = "articles/" + digest(key) + "/"
    step = "article_visual_review"

    def snapshot(f, *paths):
        return {name: raw for name, raw in f.store.data.items()
                if any(name.startswith(prefix + path) for path in paths)}

    def stages(f):
        return f.cloud.access(lambda ledger: {
            stage: json.loads(result)["status"] for stage, result in
            ledger.db.execute("SELECT stage,result FROM stages WHERE article=?", (key,))})

    def expenses(f):
        return f.cloud.access(lambda ledger: list(map(tuple, ledger.db.execute(
            "SELECT id, main, reserve, actual FROM spend WHERE article=? ORDER BY id", (key,)))))

    for invalid in (DUPLICATE, NESTED, WRONG_COVER, NO_VERDICT, NO_FINDING, "{}"):
        f = Fixture()
        f.bad_score = False
        f.replies[step] = invalid
        with ExitStack() as stack:
            f.install(stack)
            f.run(channel, target="images")
            images = snapshot(f, "accepted/", "legends/images/")
            receipts = snapshot(f, "requests/")
            spent = set(f.sent)
            assert len(snapshot(f, "accepted/")) == 7
            assert len(snapshot(f, "legends/images/")) == 14
            assert json.loads(f.store.data[prefix + "inputs/legends-shot-requirements-v1.json"])["version"] == 2

            previous = None
            for _ in range(3):
                try:
                    f.run(channel, target="package")
                except CoreBlocked as exc:
                    assert str(exc) == BLOCKER, str(exc)
                else:
                    raise AssertionError("an invalid advisory cannot create a new package")
                assert f.sent == spent | {(channel, step)}
                assert images == snapshot(f, "accepted/", "legends/images/")
                assert all(f.store.data[name] == raw for name, raw in receipts.items())
                assert f.store.data[prefix + f"requests/{step}.json"]
                assert not snapshot(f, "quality/", "delivery/")
                assert stages(f)["images"] == "passed" and stages(f)["qa"] == "blocked"
                assert "package" not in stages(f)
                unchanged = (expenses(f), snapshot(f, "requests/"))
                if previous is not None:
                    assert previous == unchanged
                previous = unchanged
                # A new valid answer from the provider must not replace the
                # already-settled malformed one on a resumed attempt.
                f.replies[step] = ADVISORY

            if invalid == NESTED:
                # The same batch still has an available science lane.
                del f.replies[step]
                f.run("science", target="package")
                assert len(f.verify("science")) == 7
                assert stages(f)["qa"] == "blocked"
                assert snapshot(f, "accepted/", "legends/images/") == images
                assert (expenses(f), snapshot(f, "requests/")) == previous

    # Science has the same advisory policy. A malformed observation is not
    # a reason to seal the article, retry a payment or change a saved frame.
    science_key = f"{job}/science/1"
    science_root = "articles/" + digest(science_key) + "/"

    def science_files(*paths):
        return {name: value for name, value in f.store.data.items()
                if name.startswith(tuple(science_root + path for path in paths))}

    for answer in (DUPLICATE, WRONG_COVER, NO_VERDICT, UNDEFINED, ADVISORY):
        f = Fixture()
        f.replies[step] = answer
        with ExitStack() as stack:
            f.install(stack)
            f.run("science", target="images")
            images = science_files("accepted/", "science/images/")
            assert len(science_files("accepted/")) == 7
            sent = set(f.sent)
            if answer == ADVISORY:
                f.run("science", target="package")
                assert len(f.verify("science")) == 7
                assert images == science_files("accepted/", "science/images/")
                continue
            previous = None
            for _ in range(2):
                try:
                    f.run("science", target="package")
                except CoreBlocked as exc:
                    assert str(exc) == BLOCKER, str(exc)
                else:
                    raise AssertionError("malformed science review created a package")
                assert f.sent == sent | {("science", step)}
                assert images == science_files("accepted/", "science/images/")
                assert not science_files("quality/", "delivery/")
                assert f.cloud.access(lambda c: c.article_work(science_key)[1]) == "qa"
                assert f.store.data[science_root + f"requests/{step}.json"]
                evidence = science_files("requests/")
                if previous is not None:
                    assert previous == evidence
                previous = evidence
                f.replies[step] = ADVISORY

    # A historical QA pass must still authenticate and replay its original
    # report, even when the old parser tolerated an ambiguous advisory.
    f = Fixture()
    f.replies[step] = DUPLICATE
    with ExitStack() as stack:
        f.install(stack)
        with patch.object(pipeline, "legends_contact_sheet_response",
                          side_effect=lambda text, count: pipeline.object_response(text)):
            f.run("science", target="qa")
        sealed = science_files("accepted/", "science/images/", "requests/", "quality/", "reports/")
        assert not science_files("delivery/")
        denied = Mock(side_effect=AssertionError("request during science package replay"))
        execute(f.cloud, science_key, "fixture", target="package", transport=denied, balance=denied,
                guard=lambda *_: 0, account=denied, claudy=denied)
        denied.assert_not_called()
        assert len(f.verify("science")) == 7
        assert sealed == science_files("accepted/", "science/images/", "requests/", "quality/", "reports/")

    # The real coordinator must distinguish a settled local QA hold from
    # a shared payer stop. Otherwise the other two runners can be cancelled.
    from tests.test_editorial_zen_executor import Store
    from tests.test_editorial_zen_parallel import Provider, synthetic_setup

    channels = ("cinema", "science", "legends")

    def scenario(f, stack, scope, articles, review):
        transport = f.transport

        def malformed(path, token, body=None, **options):
            answer = transport(path, token, body, **options)
            if body is not None and f.operation.get() == (channel, step):
                answer["choices"][0]["message"]["content"] = NESTED
            return answer

        f.transport = malformed
        provider = Provider(f, scope, channels)
        result = {article: (BLOCKER if lane == channel else "sealed") for lane, article in articles.items()}
        assert provider.run() == result
        assert provider.current is None and provider.claims == provider.closed
        assert provider.claims.count(key + "/" + step) == 1
        assert key + "/" + review not in provider.claims
        assert len(snapshot(f, "accepted/")) == 7
        root = "private-batches/" + digest(key) + "/"
        assert all(root + name not in f.store.data for name in FILES)
        assert not snapshot(f, "delivery/")
        assert all("private-batches/" + digest(articles[lane]) + "/manifest.json" in f.store.data
                   for lane in ("cinema", "science"))
        assert stages(f)["qa"] == "blocked" and "package" not in stages(f)
        provider.barrier = None
        before = (dict(f.store.data), provider.calls, list(provider.claims), expenses(f))
        assert provider.run() == result
        assert (f.store.data, provider.calls, provider.claims, expenses(f)) == before

    synthetic_setup(Fixture, Store, job, channels, scenario)

    f = Fixture()
    f.bad_score = False
    f.replies[step] = ADVISORY
    with ExitStack() as stack:
        f.install(stack)
        f.run(channel, target="package")
        assert len(f.verify(channel)) == 7
        sealed = snapshot(f, "delivery/")
        meta = json.loads(sealed[prefix + "delivery/manifest.json"])
        report = json.loads(f.store.data[prefix + "quality/" + meta["quality_sha256"] + ".json"])
        assert report["contact_sheet"] == {"reviewed_set_matches": True, "advisory_passed": False,
                                           "suggested_cover": ADVISORY["best_cover_slot"]}
        assert meta["publication_authorized"] is False
        assert stages(f)["qa"] == stages(f)["package"] == "passed"

    # For older immutable length policies, the same accepted input must
    # produce identical prompts, paid replies, reports and outputs. A valid
    # v2 advisory is still allowed to seal without changing the inputs.
    # Historical v2 requires 4000 nonspace characters. Add an independent,
    # synthetic paragraph so both policies can reach the same visual stage.
    expanded = prose(channel).replace("\n\n**", "\n\n" + paragraph(channel, 7) + "\n\n**", 1)
    valid = {"passed": True, "issues": [], "best_cover_slot": 0}
    for version, reply in (("v1", valid), ("v2", ADVISORY)):
        variants = []
        for new_parser in (False, True):
            with patch.object(ledger_policy, "CURRENT_POLICY", version):
                f = Fixture()
            f.bad_score = False
            f.replies[step] = reply
            f.replies.update(draft=expanded, edit=expanded)
            with ExitStack() as stack:
                f.install(stack)
                stack.enter_context(patch("time.time", return_value=1796126400.0))
                stack.enter_context(patch("src.editorial_zen_executor.monotonic", return_value=133.0))
                if not new_parser:
                    stack.enter_context(patch.object(pipeline, "legends_contact_sheet_response",
                                                    side_effect=lambda text, count: pipeline.object_response(text)))
                f.run(channel, target="package")
                assert f.cloud.access(lambda c: c.article_work(key)[0]["lengthPolicy"]) == version
                assert len(f.verify(channel)) == 7
                variants.append((expenses(f), set(f.sent),
                                 snapshot(f, "requests/", "accepted/", "reports/", "quality/", "delivery/")))
        assert variants[0] == variants[1], version

    # Reconstruct the old parser exactly to create a *previously QA-passed*
    # snapshot. It already sealed a package but was stopped before the
    # package-stage ledger write. Its exact old report must be reproducible.
    with patch.object(ledger_policy, "CURRENT_POLICY", "v2"):
        f = Fixture()
    f.bad_score = False
    f.replies[step] = DUPLICATE
    f.replies.update(draft=expanded, edit=expanded)
    complete = Session.pass_stage

    def stop_after_seal(session, stage, *args, **kwargs):
        if stage == "package":
            raise Pause("fixture_after_seal")
        return complete(session, stage, *args, **kwargs)

    with ExitStack() as stack:
        f.install(stack)
        stack.enter_context(patch("time.time", return_value=1796126400.0))
        with (patch.object(pipeline, "legends_contact_sheet_response",
                           side_effect=lambda text, count: pipeline.object_response(text)),
              patch.object(Session, "pass_stage", new=stop_after_seal)):
            f.run(channel, target="package")
        assert stages(f)["qa"] == "passed" and "package" not in stages(f)
        initial = f.store.data.copy()
        evidence = snapshot(f, "accepted/", "legends/images/", "requests/", "reports/", "quality/", "delivery/")
        assert len(snapshot(f, "delivery/")) == 4
        paid, sent = expenses(f), set(f.sent)
        denied = Mock(side_effect=AssertionError("request during proof-only package replay"))

        execute(f.cloud, key, "fixture", target="package", transport=denied, balance=denied,
                guard=lambda *_: 0, account=denied, claudy=denied)
        denied.assert_not_called()
        assert stages(f)["package"] == "passed"
        assert len(f.verify(channel)) == 7
        assert paid == expenses(f) and sent == f.sent
        assert evidence == snapshot(f, "accepted/", "legends/images/", "requests/", "reports/", "quality/", "delivery/")

        # Legacy compatibility must not skip authentication of the paid raw
        # response or damage the sealed package when evidence is removed.
        f.store.data = initial.copy()
        f.store.data[prefix + f"requests/{step}.json"] = b"{}"
        for _ in range(2):
            try:
                execute(f.cloud, key, "fixture", target="package", transport=denied, balance=denied,
                        guard=lambda *_: 0, account=denied, claudy=denied)
            except CoreBlocked as exc:
                assert str(exc) == "package_receipt_invalid", str(exc)
            else:
                raise AssertionError("legacy package replay skipped a damaged receipt")
            denied.assert_not_called()
            assert paid == expenses(f) and sent == f.sent
            assert all(f.store.data[name] == raw for name, raw in evidence.items()
                       if name != prefix + f"requests/{step}.json")
            assert "package" not in stages(f)
