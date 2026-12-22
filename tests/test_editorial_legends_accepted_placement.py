"""Offline recovery: the seven valid images are not interchangeable."""
import base64
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile


class LegendsAcceptedPlacementTest(unittest.TestCase):
    def test_restored_labels_cannot_reorder_a_verified_gallery(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-accepted-placement"),
                         "legends accepted placement verified")


    def test_terminal_handoff_blocks_wrong_word_and_keeps_correct_legacy_manifest(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        summary = json.loads(ThreeChannelRegression.run_fixture(self, "legends-accepted-placement", "terminal"))
        self.assertEqual(summary["negativeDocumentSends"], 0)
        self.assertEqual(summary["validLegacyHtmlStubSends"], 1)
        self.assertEqual(summary["validLegacyWordStubSends"], 1)
        self.assertEqual(summary["externalRequests"], 0)


def verify_restored_gallery(Fixture, job):
    from src.editorial_memory import digest, json_bytes
    from src.editorial_zen_core import CoreBlocked, image_evidence

    channel = "legends"
    article = f"{job}/{channel}/1"
    prefix = "articles/" + digest(article) + "/"
    def marker(slot):
        return prefix + f"accepted/{slot}.json"

    def sidecar(slot):
        return prefix + f"legends/images/image-{slot:02d}.json"

    def snapshot(f, *paths):
        return {k: v for k, v in f.store.data.items()
                if any(k.startswith(prefix + name) for name in paths)}

    def paid(f):
        return f.cloud.access(lambda ledger: list(map(tuple, ledger.db.execute(
            "SELECT id,main,reserve,actual FROM spend WHERE article=? ORDER BY id", (article,)))))

    def stage(f):
        return f.cloud.access(lambda ledger: ledger.article_work(article)[1])

    # The images/receipts come from the normal executor. Replace only their
    # registration with the genuine historical five-field representation.
    def convert_legacy(f, original):
        def remember(ledger):
            with ledger.db:
                for slot, row in enumerate(original):
                    ledger.db.execute("UPDATE images SET evidence=? WHERE article=? AND slot=?",
                                      (image_evidence(row, legacy=True), article, slot))
        f.cloud.access(remember, change=True)

    for mode in ("swap", "fallback-swap", "cover-bool", "missing", "paid-swap", "valid-fallback", "valid-paid"):
        f = Fixture()
        f.bad_score = False
        with ExitStack() as stack:
            f.install(stack)
            stack.enter_context(patch("time.time", return_value=1796126400.0))
            f.run(channel, target="qa" if mode in ("paid-swap", "valid-paid") else "images")
            rows = [json.loads(f.store.data[marker(slot)]) for slot in range(7)]
            sections = [row["section"] for row in rows]
            assert sections == [1, 1, 2, 3, 4, 5, 6]
            assert len({row["sha256"] for row in rows}) == 7
            convert_legacy(f, rows)
            bad = not mode.startswith("valid")
            if mode in ("swap", "fallback-swap", "paid-swap"):
                for slot, swapped in ((2, 3), (3, 2)):
                    raw = json_bytes({**rows[slot], "section": swapped})
                    f.store.data[marker(slot)] = f.store.data[sidecar(slot)] = raw
            if mode in ("fallback-swap", "valid-fallback"):
                # Simulate a failure after registration but before writing
                # the accepted marker. A bad sidecar must not be copied.
                del f.store.data[marker(2)]
            if mode == "cover-bool":
                f.store.data[marker(0)] = json_bytes({**rows[0], "section": True})
            if mode == "missing":
                f.store.data[marker(1)] = json_bytes({k: v for k, v in rows[1].items() if k != "section"})

            expected_evidence = snapshot(f, "accepted/", "legends/images/", "requests/", "reports/", "quality/")
            ledger = f.cloud.access(lambda c: tuple(c.db.execute(
                "SELECT evidence FROM images WHERE article=? ORDER BY slot", (article,)).fetchall()))
            # Persisted five-field registration records remain byte-identical.
            assert len(ledger) == 7 and all(len(json.loads(item[0])) == 5 for item in ledger)
            initial_paid, before_calls = paid(f), set(f.sent)
            initial_stage = stage(f)

            if bad:
                for _ in range(2):
                    try:
                        f.run(channel, target="package")
                    except CoreBlocked as exc:
                        assert str(exc) == "accepted_image_section_invalid", (mode, str(exc))
                    else:
                        raise AssertionError("an accepted slot must not be moved by an archival sidecar")
                    assert not snapshot(f, "delivery/")
                    assert f.sent == before_calls and paid(f) == initial_paid
                    assert expected_evidence == snapshot(
                        f, "accepted/", "legends/images/", "requests/", "reports/", "quality/")
                    assert stage(f) == initial_stage
                if mode == "fallback-swap":
                    assert marker(2) not in f.store.data
            else:
                f.run(channel, target="package")
                assert len(f.verify(channel)) == 7 and stage(f) is None
                feed = json.loads(f.store.data[prefix + "delivery/rss-article.json"])
                assert [path.rsplit("/", 1)[-1] for path in feed["image_paths"]] == [
                    f"image-{slot:02d}.jpg" for slot in range(7)]
                assert all(f.store.data[name] == raw for name, raw in expected_evidence.items())
                if mode == "valid-fallback":
                    assert f.store.data[marker(2)] == f.store.data[sidecar(2)]
                    assert f.sent - before_calls == {(channel, "article_visual_review")}
                else:
                    assert f.sent == before_calls and paid(f) == initial_paid
                assert len(snapshot(f, "delivery/")) == 4
                before = (dict(f.store.data), set(f.sent), paid(f))
                f.run(channel, target="package")
                assert before == (f.store.data, f.sent, paid(f))

            assert ledger == f.cloud.access(lambda c: tuple(c.db.execute(
                "SELECT evidence FROM images WHERE article=? ORDER BY slot", (article,)).fetchall()))


def verify_terminal(Fixture, job):
    from src.editorial_dzen_transfer import transfer_zip
    from src.editorial_memory import digest, json_bytes
    from src.editorial_rss_preflight import PreflightBlocked, inspect_private
    from src.editorial_zen_core import CoreBlocked, image_evidence
    from src.editorial_zen_executor import Session
    from src.editorial_zen_recovery import recovery_status

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
    import production_runner as runner
    from document_delivery import deliver_documents

    channel = "legends"
    key = f"{job}/{channel}/1"
    prefix = "articles/" + digest(key) + "/"
    deliver = prefix + "delivery/"
    fixed = 1796126400.0

    def orders(f):
        return f.cloud.access(lambda c: next(j for j in c.snapshot()["jobs"] if j["id"] == job))

    def status(f):
        return next(a["stages"] for a in orders(f)["articles"] if a["id"] == key)

    def convert_legacy(f, wrong=False):
        rows = [json.loads(f.store.data[prefix + f"accepted/{i}.json"]) for i in range(7)]
        def mark(c):
            with c.db:
                for i, row in enumerate(rows):
                    c.db.execute("UPDATE images SET evidence=? WHERE article=? AND slot=?",
                                 (image_evidence(row, legacy=True), key, i))
        f.cloud.access(mark, change=True)
        if wrong:
            for i, moved in ((2, 3), (3, 2)):
                changed = json_bytes({**rows[i], "section": moved})
                f.store.data[prefix + f"accepted/{i}.json"] = changed
                f.store.data[prefix + f"legends/images/image-{i:02d}.json"] = changed
        return [r["sha256"] for r in rows]

    def word_order(word, expected):
        with ZipFile(io.BytesIO(transfer_zip(word, 7, channel=channel))) as z:
            blocks = json.loads(z.read("manifest.json"))["blocks"]
        return [expected.index(block["sha256"]) for block in blocks if block["kind"] == "image"]

    def absent_work(*_args, **_kwargs):
        raise AssertionError("there must be no live work or external adapter")

    def main_terminal(f, send):
        # The real main builds its delivery closure, takes a real ledger
        # snapshot and calls the real terminal pipeline under dispatch_passes.
        # Only the preceding dispatch tick and I/O boundaries are replaced.
        env = {
            "ZEN_CORE_INTAKE_ENDPOINT": runner.ENDPOINT, "ZEN_CORE_INTAKE_SECRET": "a" * 64,
            "EDITORIAL_PRIVATE_TOKEN": "fixture", "ROUTERAI_API_KEY": "fixture",
            "ZEN_CORE_PRODUCTION_ENABLED": "true", "ZEN_CORE_CHANNEL": channel,
            "ZEN_CORE_PILOT_JOB": job, "ZEN_CORE_PILOT_PASSES": "1",
            "ZEN_CORE_PILOT_ARTICLES": "legends/1", "TELEGRAM_BOT_TOKEN": "1:fixture",
            "TELEGRAM_OWNER_ID": "123",
        }
        original = runner.deliver_single_articles
        out = io.StringIO()
        with (patch.dict(os.environ, env, clear=True), redirect_stdout(out),
              patch.object(runner, "GitHubStore", return_value=f.store),
              patch.object(runner, "CloudCore", return_value=f.cloud),
              patch.object(runner, "owner_budget", return_value="300"),
              patch.object(runner, "pull", return_value=f.owner_envelope) as read_intent,
              patch.object(runner, "push_receipt") as send_ack,
              patch.object(runner, "configured_guard", return_value=absent_work),
              patch.object(runner, "configured_account", return_value=absent_work),
              patch.object(runner, "dispatch_cycle", return_value={"attempted": 0, "receipts": 0}),
              patch.object(runner, "deliver_single_articles", side_effect=lambda *a: original(*a, send=send))):
            runner.main()
        read_intent.assert_called_once_with(runner.ENDPOINT, env["ZEN_CORE_INTAKE_SECRET"], job)
        send_ack.assert_called_once()
        endpoint, secret, ack = send_ack.call_args.args
        assert (endpoint, secret, ack["schema"], ack["jobId"]) == (
            runner.ENDPOINT, env["ZEN_CORE_INTAKE_SECRET"], "zen-core/receipt-v1", job)
        assert ack["editorialSettingsReport"]["models"] == {
            k: f.owner_envelope["editorialSettings"]["models"][k] for k in ("hash", "revision")}
        assert {a["id"] for a in ack["articles"]} == {a["id"] for a in orders(f)["articles"]}
        assert all(ack[k] is False for k in ("executionEnabled", "publicationAuthorized", "rssEnabled"))
        return json.loads(out.getvalue().splitlines()[-1])["telegramDocuments"]

    good = Fixture()
    good.bad_score = False
    with ExitStack() as stack:
        good.install(stack)
        stack.enter_context(patch("time.time", return_value=fixed))
        good.run(channel, target="package")
        assert len(good.verify(channel)) == 7
    expected = convert_legacy(good)
    correct_word = good.store.data[deliver + "article.docx"]
    modern = json.loads(good.store.data[deliver + "manifest.json"])
    quality_id = modern["quality_sha256"]
    legacy = {name: modern[name] for name in ("article", "sha256", "images", "chars_without_spaces",
              "editorial_attempts", "publication_authorized")}
    legacy["text_sha256"] = modern["source_markdown_sha256"]
    good.store.data[deliver + "manifest.json"] = json_bytes(legacy)
    assert word_order(correct_word, expected) == list(range(7))
    valid_files = {k: v for k, v in good.store.data.items() if k.startswith(deliver)}

    bad = Fixture()
    bad.bad_score = False
    with ExitStack() as stack:
        bad.install(stack)
        stack.enter_context(patch("time.time", return_value=fixed))
        bad.run(channel, target="images")
        assert convert_legacy(bad, wrong=True) == expected
        verifier = Session._verify_image_row
        # For this single pass, reproduce the pre-fix archive reader: its
        # metadata verifier ignores the wrong section label but returns the
        # original unmodified sidecar to the normal assembly.
        def old_verifier(session, slot, row, evidence):
            return verifier(session, slot, {**row, "section": max(1, slot)}, evidence)
        with patch.object(Session, "_verify_image_row", new=old_verifier):
            try:
                bad.run(channel, target="package")
            except CoreBlocked as exc:
                assert str(exc) == "dzen_upload_packaging_failed", str(exc)
            else:
                raise AssertionError("the historical invalid Word was never made")
        assert set(k for k in bad.store.data if k.startswith(deliver)) == {deliver + "article.docx"}
        wrong_word = bad.store.data[deliver + "article.docx"]
        assert word_order(wrong_word, expected) == [0, 1, 3, 2, 4, 5, 6]
        sent = set(bad.sent)
        for _ in range(2):
            try:
                bad.run(channel, target="package")
            except CoreBlocked as exc:
                assert str(exc) == "accepted_image_section_invalid", str(exc)
            else:
                raise AssertionError("a saved Word must not be automatically rebuilt")
            assert bad.store.data[deliver + "article.docx"] == wrong_word
            assert bad.sent == sent
        recovery = bad.cloud.access(lambda c: recovery_status(c, key))
        assert recovery["stage"] == "package" and recovery["status"] == "blocked"
        assert recovery["reason"] == "accepted_image_section_invalid"
        assert status(bad)[-1]["status"] == "blocked"

    denied = Mock(side_effect=absent_work)
    # First the actual interrupted state. Then every companion file is
    # present, even with a digest referencing the bad Word: the blocked
    # durable package stage still prevents terminal delivery.
    for files in ("interrupted", "all_paths"):
        if files == "all_paths":
            for k, v in valid_files.items():
                if k != deliver + "article.docx":
                    bad.store.data[k] = v
            bad.store.data[deliver + "manifest.json"] = json_bytes({**legacy, "sha256": digest(wrong_word)})
            assert sum(k.startswith(deliver) for k in bad.store.data) == 4
        frozen = dict(bad.store.data)
        assert main_terminal(bad, denied) == {"sent": 0, "unconfirmed": 0}
        assert deliver_documents(bad.store, orders(bad)["articles"], job, "1:fixture", "123", send=denied) == {
            "sent": 0, "unconfirmed": 0}
        denied.assert_not_called()
        assert bad.store.data == frozen

    # Conversely a previously completed job cannot send a substituted Word
    # if its original valid legacy manifest remains unchanged, even though
    # all four files exist and its durable stage flags are green.
    complete_valid_store = good.store.data.copy()
    good.store.data[deliver + "article.docx"] = wrong_word
    corrupt = good.store.data.copy()
    for attempt, reason in ((lambda: main_terminal(good, denied), "dzen_transfer_source_not_verified"),
                            (lambda: deliver_documents(good.store, orders(good)["articles"], job,
                                 "1:fixture", "123", send=denied), "telegram_document_manifest_invalid")):
        try:
            attempt()
        except CoreBlocked as exc:
            assert str(exc) == reason, (reason, str(exc))
        else:
            raise AssertionError("file presence alone must not authorize delivery")
        denied.assert_not_called()
        assert good.store.data == corrupt
    try:
        inspect_private(good.store, key, quality_id)
    except PreflightBlocked as exc:
        assert str(exc) == "private_manifest_mismatch", str(exc)
    else:
        raise AssertionError("private preview accepted a different Word than its legacy manifest")

    good.store.data = complete_valid_store.copy()
    preview = inspect_private(good.store, key, quality_id)
    assert preview["preview_ready"] is True and preview["publication_authorized"] is False
    assert preview["qa_link_status"] == "caller_selected_not_pinned_by_delivery_manifest"
    assert preview["image_sha256"] == expected
    fake_send = Mock(return_value=111)
    assert main_terminal(good, fake_send) == {"sent": 1, "unconfirmed": 0}
    assert [digest(base64.b64decode(img, validate=True)) for img in re.findall(
        rb'src="data:image/jpeg;base64,([A-Za-z0-9+/=]+)"', fake_send.call_args.args[-1])] == expected
    assert main_terminal(good, fake_send) == {"sent": 0, "unconfirmed": 0}
    fake_send.assert_called_once()
    old_send = Mock(return_value=112)
    assert deliver_documents(good.store, orders(good)["articles"], job, "1:fixture", "123", send=old_send) == {
        "sent": 1, "unconfirmed": 0}
    old_send.assert_called_once_with("1:fixture", "123", "legends-1.docx", correct_word)
    assert all(good.store.data[k] == v for k, v in valid_files.items())
    assert bad.store.data[deliver + "article.docx"] == wrong_word
    return {"wrongOrder": word_order(wrong_word, expected),
            "terminalStatus": recovery["status"], "unchangedWrongDocxSha256": digest(wrong_word),
            "negativeDocumentSends": denied.call_count, "validLegacyPreviewFrames": len(preview["image_sha256"]),
            "validLegacyHtmlStubSends": fake_send.call_count, "validLegacyWordStubSends": old_send.call_count,
            "wrongWithoutManifestHeld": True, "wrongWithAllFilesHeld": True,
            "mismatchedLegacySealHeldEvenWithGreenStages": True, "publicationAuthorized": False}
