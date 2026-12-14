"""Offline v3: resume a missing Legends shot after real parallel slot acceptance."""
from contextlib import ExitStack
import json
from threading import Event
import unittest
from unittest.mock import patch


class LegendsGalleryResumeTest(unittest.TestCase):
    def test_resume_reuses_later_verified_frames_without_storing_or_reviewing_their_duplicate(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-resume-gallery"),
                         "legends gallery resume verified")


def verify_resume_gallery(Fixture, job):
    import imagehash

    from src import editorial_images as images, editorial_routerai_two_articles as pipeline
    from src.editorial_memory import digest
    from src.editorial_zen_core import CoreBlocked
    from src.editorial_zen_executor import MeteredRouter, Pause, Session
    from tests.test_editorial_cinema_sources import jpg
    from tests.test_editorial_legends_repeat import _activate_pilot

    channel = "legends"
    key = f"{job}/{channel}/1"
    prefix = "articles/" + digest(key) + "/"
    gallery, confirmed = prefix + "legends/images/", prefix + "accepted/"
    for mode, slot in (("exact", 0), ("embedding", 2), ("clean", 0), ("paid", 0), ("tampered-later", 0)):
        f = Fixture()
        f.bad_score = False
        stage = f"image-{slot:02d}-attempt-1"
        target = f"image-{slot:02d}"
        sibling = 5
        reached_last = Event()
        generate, accept, transmit = MeteredRouter.generate, Session.accept_image, f.transport

        def defer(router, chan, step, *args, **kwargs):
            if step == stage:
                assert reached_last.wait(15), "parallel siblings did not finish"
                raise Pause("fixture_before_unsent_image")
            return generate(router, chan, step, *args, **kwargs)

        def remember(session, accepted_slot, *args):
            result = accept(session, accepted_slot, *args)
            if accepted_slot == 6:
                reached_last.set()
            return result

        def transport(endpoint, *args, **kwargs):
            if endpoint in {"/images", "/chat/completions"}:
                _, step = f.operation.get()
                kwargs["on_generation_id"]("rai-fixture-" + step)
            return transmit(endpoint, *args, **kwargs)

        def artifacts():
            return {k: v for k, v in f.store.data.items() if k.startswith((gallery, confirmed))}

        def receipts():
            return {k: v for k, v in f.store.data.items() if k.startswith(prefix + "requests/")}

        f.transport = transport
        with ExitStack() as stack:
            f.install(stack)
            with (patch.object(MeteredRouter, "image_workers", return_value=2),
                  patch.object(MeteredRouter, "generate", new=defer),
                  patch.object(Session, "accept_image", new=remember)):
                f.run(channel, target="images")
            saved = artifacts()
            assert sorted(k for k in saved if k.startswith(confirmed)) == sorted(
                confirmed + f"{i}.json" for i in range(7) if i != slot)
            assert all(not k.startswith(gallery + target) for k in saved)
            assert (channel, stage) not in f.sent

            if mode == "tampered-later":
                f.store.data[gallery + "image-06.jpg"] = b"corrupted synthetic image"
                _activate_pilot(stack, pipeline)
                frozen = (artifacts(), receipts(), set(f.sent))
                try:
                    f.run(channel, target="images")
                except CoreBlocked as exc:
                    assert str(exc) == "accepted_image_integrity_failed"
                else:
                    raise AssertionError("a later corrupted checkpoint must block before generation")
                assert frozen == (artifacts(), receipts(), f.sent)
                continue

            if mode in {"exact", "paid"}:
                f.raw[channel][slot] = f.raw[channel][sibling]
            if mode == "embedding":
                raw = f.raw[channel][slot] = jpg(159)
                with images.decode_candidate(raw)[0] as candidate, images.decode_candidate(f.raw[channel][sibling])[0] as old:
                    assert imagehash.phash(candidate) - imagehash.phash(old) > 6
                    f.images[digest(candidate.tobytes())] = (channel, sibling)
            if mode == "paid":
                # Preserve even a v2 history that had already paid for a
                # now-known duplicate, without accepting or overwriting it.
                try:
                    f.run(channel, target="images")
                except CoreBlocked as exc:
                    assert str(exc) == "image_duplicate"
                else:
                    raise AssertionError("an already accepted sibling was registered twice")
                saved = artifacts()
                assert gallery + target + ".jpg" in saved and confirmed + f"{slot}.json" not in saved

            _activate_pilot(stack, pipeline)
            previous_calls, old_receipts = set(f.sent), receipts()
            expected = ("image_repeated_frame_request_history" if mode == "paid"
                        else "image_decision_ambiguous")
            for repeat in (False, True):
                described = pipeline.describe_pixels.call_count
                try:
                    f.run(channel, target="images")
                except CoreBlocked as exc:
                    assert mode != "clean" and str(exc) == expected, (mode, str(exc))
                else:
                    assert mode == "clean", mode

                operations = {step for _, step in f.sent - previous_calls}
                assert operations == (set() if mode == "paid"
                                      else {stage, stage + "-qas"} if mode == "clean" else {stage})
                if mode == "exact":
                    assert pipeline.describe_pixels.call_count == described
                assert all(artifacts()[k] == v for k, v in saved.items())
                assert all(receipts()[k] == v for k, v in old_receipts.items())
                if mode == "clean":
                    assert confirmed + f"{slot}.json" in artifacts()
                    assert gallery + target + ".jpg" in artifacts()
                else:
                    assert artifacts() == saved
                    assert f.store.data[prefix + f"legends/attempts/{stage}.jpeg"] == f.raw[channel][slot]
                    if mode != "paid":
                        rows = [json.loads(data) for name, data in f.store.data.items()
                                if name.startswith(prefix + "reports/") and name.endswith(f"/{stage}-qa.json")]
                        reason = "image_duplicate" if mode == "exact" else "image_semantically_near_duplicate"
                        assert len(rows) == 1 and rows[0]["status"] == "rejected"
                        assert rows[0]["review_skipped"] == "accepted_later_frame_duplicate"
                        assert rows[0]["local_issues"] == [reason]
                assert prefix + "delivery/manifest.json" not in f.store.data
                frozen = (artifacts(), receipts(), set(f.sent))
                if repeat:
                    assert frozen == first, mode
                first = frozen
