"""Only synthetic local packages and read-only archive indexing."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class LegendsArchiveResumeTest(unittest.TestCase):
    def test_package_and_paid_gallery_review_replay_do_not_read_an_unused_archive(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-archive-resume"),
                         "legends archive resume verified")

    def test_the_first_save_still_opens_every_archive_asset_and_rejects_a_duplicate(self):
        from src import editorial_images as images
        from src.editorial_zen_executor import _DeferredImageIndex
        from tests.test_editorial_cinema_sources import jpg

        with TemporaryDirectory() as work:
            folder = Path(work)
            first, second = folder / "first.jpg", folder / "second.jpg"
            damaged = folder / "damaged.jpg"
            first.write_bytes(jpg(619))
            damaged.write_bytes(b"synthetic unreadable archive image")
            raw = jpg(975)
            second.write_bytes(raw)
            memory = SimpleNamespace(root=folder, lock=Lock(), save=Mock())
            build = Mock(side_effect=lambda: images.ImageIndex(memory, (first, damaged, second)))
            index = _DeferredImageIndex(build)
            concurrent = Barrier(2)

            def save(n):
                concurrent.wait(timeout=5)
                with self.assertRaisesRegex(ValueError, "image_duplicate"):
                    index.save(raw, {}, {"subject": "Synthetic scene", "section": 1}, "Fixture",
                               folder / f"candidate-{n}.jpg")

            with (patch.object(images, "image_hashes", wraps=images.image_hashes) as hashes,
                  patch.object(images, "similarity", return_value=("model", [.7, .8, .2], [1.]))):
                hashes.assert_not_called()
                build.assert_not_called()
                with ThreadPoolExecutor(max_workers=2) as pool:
                    list(pool.map(save, (1, 2)))
                build.assert_called_once_with()
                self.assertEqual([x.args[0] for x in hashes.call_args_list], [first, damaged, second])
                self.assertFalse(any(folder.glob("candidate-*")))
                memory.save.assert_not_called()

                # Two fresh attempts request the same new bytes. Let the
                # normal local registration select exactly one; the shared
                # image index must see its sidecar when the other proceeds.
                gallery = folder / "run" / "legends" / "images"
                gallery.mkdir(parents=True)
                novel = jpg(419)
                rival = Barrier(2)

                def accept(n):
                    rival.wait(timeout=5)
                    try:
                        index.save(novel, {"kind": "illustration"}, {"subject": "Synthetic scene", "section": 1},
                                   "Fixture", gallery / f"image-{n:02d}.jpg")
                    except ValueError as exc:
                        self.assertEqual(str(exc), "image_duplicate")
                        return False
                    return True

                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertEqual(sorted(pool.map(accept, (0, 1))), [False, True])
                self.assertEqual(len(list(gallery.glob("*.jpg"))), 1)
                self.assertEqual(len(list(gallery.glob("*.json"))), 1)
                self.assertEqual(hashes.call_count, 3)
                build.assert_called_once_with()
                memory.save.assert_called_once_with()

    def test_new_frame_bytes_and_archive_error_rules_match_the_eager_index(self):
        from src import editorial_images as images
        from src.editorial_zen_executor import _DeferredImageIndex
        from tests.test_editorial_cinema_sources import jpg

        with TemporaryDirectory() as work:
            folder = Path(work)
            damaged = folder / "damaged.jpg"
            damaged.write_bytes(b"not a JPEG")
            archived = folder / "archived.jpg"
            archived.write_bytes(jpg(2523))
            modes = (lambda build: build(), _DeferredImageIndex)
            with patch.object(images, "similarity", return_value=("model", [.7, .8, .2], [1.])):
                results = []
                for i, initialize in enumerate(modes):
                    target = folder / str(i)
                    target.mkdir()
                    memory = SimpleNamespace(root=target, lock=Lock(), save=Mock())
                    index = initialize(lambda: images.ImageIndex(memory, (archived, damaged)))
                    path = target / "image-00.jpg"
                    row = index.save(jpg(9362), {"kind": "illustration"}, {"subject": "Synthetic scene", "section": 1},
                                     "Fixture", path)
                    self.assertTrue(path.is_file())
                    results.append((row, path.read_bytes()))
                self.assertEqual(results[0], results[1])

            for i, initialize in enumerate(modes):
                target = folder / ("error-" + str(i))
                with (self.subTest(mode=i),
                      patch.object(images, "image_hashes", side_effect=RuntimeError("archive failure")),
                      patch.object(images, "similarity", return_value=("model", [.7, .8, .2], [1.]))):
                    memory = SimpleNamespace(root=target, lock=Lock(), save=Mock())
                    with self.assertRaisesRegex(RuntimeError, "archive failure"):
                        index = initialize(lambda: images.ImageIndex(memory, (archived,)))
                        index.save(jpg(9362), {"kind": "illustration"}, {"subject": "Synthetic scene", "section": 1},
                                   "Fixture", target / "image-00.jpg")
                    memory.save.assert_not_called()
                    self.assertFalse(target.exists())


def verify_archive_resume(Fixture, job):
    from src import editorial_archive as archive, editorial_images as images, editorial_zen_core as core
    from src.editorial_memory import digest
    from src.editorial_zen_executor import Session, execute

    channel = "legends"
    key = f"{job}/{channel}/1"
    prefix = "articles/" + digest(key) + "/"
    f = Fixture()
    f.bad_score = False
    snapshot = {}
    original = Session.pass_stage

    def freeze(session, stage, *args, **kwargs):
        original(session, stage, *args, **kwargs)
        if stage in ("images", "qa"):
            snapshot[stage] = f.store.data.copy()

    def billing():
        return f.cloud.access(lambda ledger: list(map(tuple, ledger.db.execute(
            "SELECT id, main, reserve, actual FROM spend WHERE article=? ORDER BY id", (key,)))))

    def delivery():
        return {k: v for k, v in f.store.data.items() if k.startswith(prefix + "delivery/")}

    with ExitStack() as stack:
        f.install(stack)
        stack.enter_context(patch("time.time", return_value=1796126400.0))
        with patch.object(Session, "pass_stage", new=freeze):
            f.run(channel)
        direct = delivery()
        assert len(direct) == 4 and set(snapshot) == {"images", "qa"}
        # An earlier stage has seven images but is not a no-payment package
        # replay. Leave its archive read exactly as it was.
        f.store.data = snapshot["images"].copy()
        catch = Mock(side_effect=core.CoreBlocked("fixture_qa_archive_read"))
        with patch.object(archive, "archive", new=catch):
            try:
                f.run(channel, target="qa")
            except core.CoreBlocked as exc:
                assert str(exc) == "fixture_qa_archive_read"
            else:
                raise AssertionError("QA did not read the normal archive")
        catch.assert_called_once()

        for case in ("intact", "tampered_image", "tampered_reply"):
            f.store.data = snapshot["qa"].copy()
            if case == "tampered_image":
                f.store.data[prefix + "legends/images/image-06.jpg"] = b"corrupted synthetic image"
            if case == "tampered_reply":
                reply = prefix + "requests/article_visual_review.json"
                f.store.data[reply] = b"{}"
            evidence = {k: v for k, v in f.store.data.items() if k.startswith(
                (prefix + "requests/", prefix + "accepted/", prefix + "legends/images/"))}
            spend = billing()
            denied = Mock(side_effect=AssertionError("unexpected archive, provider or spending"))
            with (patch.object(archive, "archive", new=denied),
                  patch.object(images, "image_hashes", new=denied)):
                try:
                    execute(f.cloud, key, "fixture", target="package", transport=denied, balance=denied,
                            guard=lambda *_: 0, account=denied, claudy=denied)
                except core.CoreBlocked as exc:
                    error = {"tampered_image": "accepted_image_integrity_failed",
                             "tampered_reply": "package_receipt_invalid"}.get(case)
                    assert str(exc) == error, (case,str(exc))
                    assert not delivery()
                else:
                    assert case == "intact" and delivery() == direct
            denied.assert_not_called()
            assert spend == billing()
            assert all(f.store.data[k] == v for k, v in evidence.items())
    verify_prepaid_gallery_resume(Fixture, job)


def verify_prepaid_gallery_resume(Fixture, job):
    from src import editorial_archive as archive, editorial_images as images
    from src.editorial_memory import digest
    from src.editorial_routerai_receipts import reply_proof
    from src.editorial_zen_core import CoreBlocked
    from src.editorial_zen_executor import MeteredRouter, Pause, execute

    channel = "legends"
    key = f"{job}/{channel}/1"
    prefix = "articles/" + digest(key) + "/"
    step = "article_visual_review"
    operation = key + "/" + step
    name = prefix + "requests/" + step
    answer_path, generation_path = name + ".json", name + ".generation.json"
    f = Fixture()
    f.bad_score = False
    transport, chat = f.transport, MeteredRouter.chat
    charges = []
    interrupted = False

    def send(path, token, body=None, **options):
        if body is not None and f.operation.get() == (channel, step):
            options["on_generation_id"]("rai-synthetic-complete-contact")
        return transport(path, token, body, **options)

    def stop_after_answer(router, lane, stage, role, prompt, cap, **kwargs):
        nonlocal interrupted
        result = chat(router, lane, stage, role, prompt, cap, **kwargs)
        if stage == step and not interrupted:
            interrupted = True
            raise Pause("fixture_after_settled_gallery_review")
        return result

    def ledger():
        return f.cloud.access(lambda c: list(map(tuple, c.db.execute(
            "SELECT id, main, reserve, actual FROM spend WHERE article=? ORDER BY id", (key,)))))

    def files(*folders):
        return {p: b for p, b in f.store.data.items() if p.startswith(tuple(prefix + n for n in folders))}

    def denied(*args, **kwargs):
        raise AssertionError("no new paid or media operation on this resumed gallery")

    def only_catalogue(path, token, body=None, **options):
        assert path == "/models" and body is None, (path, body)
        return transport(path, token, **options)

    def account(action, batch, request, outcome=None, **options):
        assert action == "close" and outcome == "settled", (action, outcome)
        charges.append(request)

    def run(stage, *, package=False):
        execute(f.cloud, key, "fixture", target=stage,
                transport=denied if package else only_catalogue, balance=denied,
                guard=lambda *_: 0, account=denied if package else account, claudy=denied)

    def saved_response(*, finish=None, content=None, fingerprint=None):
        # Model only a different *existing paid reply*. No billing or dispatch
        # can fill these test cases in. The normal replay checks every field.
        row = json.loads(f.store.data[answer_path])
        generation = json.loads(f.store.data[generation_path])
        choice = row["answer"]["choices"][0]
        if finish:
            choice["finish_reason"] = finish
        if content is not None:
            choice["message"]["content"] = content
        if fingerprint is not None:
            row["fingerprint"] = generation["fingerprint"] = fingerprint
        row.update(reply_proof(operation, row["requestModel"], row["fingerprint"],
                               row["answer"], generation["generationId"]))
        f.store.data[answer_path] = json.dumps(row).encode()
        f.store.data[generation_path] = json.dumps(generation).encode()

    def alter_ledger(mode):
        def changed(c):
            with c.db:
                if mode == "incomplete":
                    c.db.execute("DELETE FROM images WHERE article=? AND slot=6", (key,))
                elif mode == "unsettled":
                    c.db.execute("UPDATE spend SET actual=NULL WHERE id=?", (operation,))
                elif mode == "cost":
                    c.db.execute("UPDATE spend SET actual='0.5' WHERE id=?", (operation,))
                elif mode == "allocation":
                    c.db.execute("UPDATE spend SET reserve='0.25' WHERE id=?", (operation,))
                elif mode == "retry-reservation":
                    c.db.execute("INSERT INTO spend SELECT ?,day,article,stage,reason,slot,main,reserve,NULL "
                                 "FROM spend WHERE id=?", (operation + "-length-retry", operation))
        f.cloud.access(changed, change=True)

    def must_stop(reason):
        try:
            run("qa")
        except CoreBlocked as exc:
            assert str(exc) == reason, (reason, str(exc))
        else:
            raise AssertionError(("expected gallery to stop", reason))

    with ExitStack() as stack:
        f.install(stack)
        stack.enter_context(patch("time.time", return_value=1796126400.0))
        f.transport = send
        f.run(channel, target="images")
        with patch.object(MeteredRouter, "chat", new=stop_after_answer):
            f.run(channel, target="qa")
        assert interrupted and f.cloud.access(lambda c: c.article_work(key)[1]) == "qa"
        assert dict((row[0], row[-1]) for row in ledger())[operation] is not None
        assert answer_path in f.store.data and generation_path in f.store.data
        assert len(files("accepted/")) == 7 and not files("delivery/")
        snapshot = f.store.data.copy()
        collected = set(f.sent)
        original = files("accepted/", "legends/images/", "requests/")

        normal_archive = archive.archive
        done = {}
        for initialize_old in (True, False):
            f.store.data = snapshot.copy()
            spend = ledger()
            if initialize_old:
                with (patch.object(MeteredRouter, "_settled_legends_gallery_replay", return_value=False),
                      patch.object(archive, "archive", side_effect=normal_archive) as read):
                    run("qa")
                    read.assert_called_once()
            else:
                charges.clear()
                with (patch.object(archive, "archive", side_effect=denied) as read,
                      patch.object(images, "image_hashes", side_effect=denied) as hashing):
                    run("qa")
                    read.assert_not_called()
                    hashing.assert_not_called()
                assert charges.count(operation) == 1  # Receipt replay, no fresh claim.
            assert f.sent == collected and spend == ledger()
            assert files("accepted/", "legends/images/", "requests/") == original
            assert f.cloud.access(lambda c: c.article_work(key)[1]) == "package"
            run("package", package=True)
            f.verify(channel)
            done[initialize_old] = files("delivery/", "quality/", "accepted/", "legends/images/")
        assert done[True] == done[False]

        for mode in ("missing-reply", "unsettled", "cost", "incomplete", "truncated", "retry-proof",
                     "invalid-receipt", "retry-reservation", "mixed-provider", "allocation", "legacy-answer"):
            f.store.data = snapshot.copy()
            if mode == "missing-reply":
                del f.store.data[answer_path]  # The generation receipt and accounted row remain.
            elif mode in ("unsettled", "cost", "incomplete", "retry-reservation", "allocation"):
                alter_ledger(mode)
            elif mode == "truncated":
                saved_response(finish="length")  # Still a verified, already charged first request.
            elif mode == "retry-proof":
                f.store.data[name + "-length-retry.generation.json"] = b'{"fixture":"unresolved"}'
            elif mode == "invalid-receipt":
                f.store.data[generation_path] = b"{}"
            elif mode == "mixed-provider":
                f.store.data[name + ".claudy-before.json"] = b"{}"
            elif mode == "legacy-answer":
                # Old replies without a checksum may replay under the existing
                # rules, but do not establish this newer fast-path proof.
                row = json.loads(f.store.data[answer_path])
                f.store.data[answer_path] = json.dumps({k: row[k] for k in ("fingerprint", "answer")}).encode()
                del f.store.data[generation_path]
            expected = files("accepted/", "legends/images/", "requests/")
            spent = ledger()
            with patch.object(archive, "archive", side_effect=CoreBlocked("fixture_archive_still_required")) as read:
                must_stop("fixture_archive_still_required")
                read.assert_called_once()
            assert f.sent == collected and spent == ledger()
            assert expected == files("accepted/", "legends/images/", "requests/") and not files("delivery/")

        for mode, reason in (
                ("image", "accepted_image_integrity_failed"),
                ("wrong-fingerprint", "paid_checkpoint_input_changed"),
                ("malformed", "image_decision_ambiguous")):
            f.store.data = snapshot.copy()
            if mode == "image":
                f.store.data[prefix + "legends/images/image-04.jpg"] = b"Damaged synthetic picture"
            elif mode == "wrong-fingerprint":
                saved_response(fingerprint="b" * 64)
            else:
                saved_response(content='{"passed":true,"issues":[],"issues":[],"best_cover_slot":0}')
            expected = files("accepted/", "legends/images/", "requests/")
            spent = ledger()
            with patch.object(archive, "archive", side_effect=denied) as read:
                must_stop(reason)
                read.assert_not_called()
            assert f.sent == collected and spent == ledger()
            assert expected == files("accepted/", "legends/images/", "requests/") and not files("delivery/")
