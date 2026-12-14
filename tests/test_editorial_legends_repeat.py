"""Synthetic private executor checks for unchanged rejected Legends frames."""
from contextlib import ExitStack
from io import BytesIO
import json
import unittest
from unittest.mock import patch


class LegendsRepeatTest(unittest.TestCase):
    def test_exact_oriented_pixels_only_block_an_unchanged_bad_frame(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-repeat", "pixels"),
                         "legends repeats verified")

    def test_unchanged_frame_never_skips_an_uncertain_reply_or_charge(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-repeat", "history"),
                         "legends repeats verified")

    def test_paid_version_two_exact_retries_replay_unchanged_and_missing_proof_stops(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-repeat", "legacy"),
                         "legends repeats verified")

    def test_pilot_does_not_change_clean_version_two_payloads_or_steps(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-repeat", "parity"),
                         "legends repeats verified")


def _alternate_candidate(original, mode, jpg, decode):
    from PIL import Image

    if mode == "different":
        return jpg(159)
    if mode == "comment":
        # A JPEG comment changes container bytes but not the image.
        return original[:2] + bytes.fromhex("fffe0005616263") + original[2:]
    if mode in {"exif-same", "exif-different"}:
        # Lossless round-trip: keep exactly the same colours. Tag 6 restores
        # a counterclockwise-rotated frame; tag 2 mirrors the original instead.
        with decode(original)[0] as rgb, BytesIO() as data:
            undo = mode == "exif-same"
            exif = Image.Exif()
            exif[274] = 6 if undo else 2
            with (rgb.transpose(Image.Transpose.ROTATE_90) if undo else rgb.copy()) as stored:
                stored.save(data, format="PNG", exif=exif)
            return data.getvalue()
    return original


def _activate_pilot(stack, pipeline):
    # Only the isolated fixture can select version 3. Keep the existing v2
    # input pin and all model request bytes unchanged.
    live_pin = pipeline.pinned_legends_shot_requirements

    def rehearsal_pin(checkpoints):
        assert live_pin(checkpoints) == 2
        return 3

    stack.enter_context(patch.object(pipeline, "pinned_legends_shot_requirements", new=rehearsal_pin))


def verify_repeats(Fixture, job, group):
    # This helper only runs inside the existing no-sockets/no-processes harness.
    from src import editorial_images as images, editorial_routerai_two_articles as pipeline
    from src.editorial_memory import digest
    from src.editorial_zen_core import CoreBlocked
    from src.editorial_zen_executor import Session
    from tests.test_editorial_cinema_sources import jpg

    channel = "legends"
    key = f"{job}/{channel}/1"
    prefix = "articles/" + digest(key) + "/"
    first, second = "image-01-attempt-1", "image-01-attempt-2"
    paths = {"orphan": second + "-qas.generation.json",
             "reply": second + "-qas.json",
             "supplement-retry": second + "-features-qas-length-retry.generation.json",
             "later-attempt": "image-01-attempt-3.generation.json"}
    hold = "image_repeated_frame_request_history"
    affected = {"identical": "image_decision_ambiguous", "comment": "image_decision_ambiguous",
                "exif-same": "image_decision_ambiguous", "sibling": "image_decision_ambiguous",
                "different": None, "exif-different": None,
                **dict.fromkeys(paths, hold), "ledger": hold, "unsettled-draw": "provider_usage_unavailable"}
    modes = (("identical", "comment", "exif-same", "different", "exif-different", "sibling") if group == "pixels"
             else (*paths, "ledger", "unsettled-draw"))

    def pixel_id(raw):
        with images.decode_candidate(raw)[0] as image:
            return image.size, digest(image.tobytes())

    for mode in modes:
        f = Fixture()
        f.bad_score = False
        if mode == "sibling":
            f.raw[channel][1] = f.raw[channel][0]
        original, transmit = f.raw[channel][1], f.transport
        new = _alternate_candidate(original, mode, jpg, images.decode_candidate)
        expected = affected[mode]
        assert (new != original) == (mode in {"comment", "exif-same", "exif-different", "different"})
        assert (pixel_id(new) != pixel_id(original)) == (expected is None), mode
        path = prefix + "requests/" + paths[mode] if mode in paths else None
        charge = key + "/" + (second if mode == "unsettled-draw" else second + "-qas-length-retry")
        blocker_blob = b"Synthetic incomplete evidence"

        def transport(endpoint, *args, **kwargs):
            replacing = endpoint == "/images" and f.operation.get() == (channel, second)
            if replacing:
                f.raw[channel][1] = new
                if expected is None:
                    f.images[pixel_id(new)[1]] = (channel, 1)
                if path:
                    f.store.data[path] = blocker_blob
            result = transmit(endpoint, *args, **kwargs)
            if replacing and mode == "unsettled-draw":
                del result["usage"]
            return result

        f.transport = transport
        save_evidence = Session.evidence

        def record_pending_charge(session, filename, data):
            # Insert the synthetic ledger-only hold after this generation
            # settled, before the next image check could claim an operation.
            if (filename == f"{channel}/attempts/{second}.json"
                    and not f.cloud.access(lambda ledger: ledger.checked_spend(charge))):
                f.cloud.access(lambda ledger: ledger.reserve_call(
                    charge, key, "images", "required_check", "0.001"), change=True)
            return save_evidence(session, filename, data)

        f.replies[first + "-qas"] = {
            "passed": False, "issues": ["Synthetic defect"], "evidence": "Fixture", "fix": "Synthetic repair.",
            "required_features": [{"index": 0, "visible": False, "evidence": "Missing synthetic feature."}]}
        f.replies[first + "-retry-check"] = {"compatible": True}
        with ExitStack() as stack:
            f.install(stack)
            _activate_pilot(stack, pipeline)
            if mode == "ledger":
                stack.enter_context(patch.object(Session, "evidence", new=record_pending_charge))
            for repeat in (False, True):
                try:
                    f.run(channel, target="images")
                except CoreBlocked as exc:
                    assert str(exc) == expected, (mode, str(exc))
                else:
                    assert expected is None, mode
                calls = {first, first + "-qas", first + "-retry-check", second}
                if expected is None:
                    calls.add(second + "-qas")
                assert {stage for _, stage in f.sent if stage.startswith("image-01-")} == calls
                first_descriptions = (8 if expected is None else 7) if group == "pixels" else 2
                assert pipeline.describe_pixels.call_count == first_descriptions + bool(repeat and expected), mode
                accepted = {i for i in range(7) if prefix + f"accepted/{i}.json" in f.store.data}
                preserved = {0, 2, 3, 4, 5, 6}
                assert accepted == ((preserved if expected else set(range(7))) if group == "pixels" else {0})
                for i in accepted:
                    raw = new if i == 1 else f.raw[channel][i]
                    assert json.loads(f.store.data[prefix + f"accepted/{i}.json"])["original_sha256"] == digest(raw)
                assert f.store.data[prefix + f"legends/attempts/{first}.jpeg"] == original
                second_raw = f.store.data.get(prefix + f"legends/attempts/{second}.jpeg")
                assert second_raw == (None if mode == "unsettled-draw" else new)
                assert prefix + "delivery/manifest.json" not in f.store.data
                if path:
                    assert f.store.data[path] == blocker_blob
                if mode in ("ledger", "unsettled-draw"):
                    pending = f.cloud.access(lambda ledger: ledger.checked_spend(charge))
                    assert pending["actual"] is None
                if expected == "image_decision_ambiguous":
                    rows = [json.loads(data) for name, data in f.store.data.items()
                            if name.startswith(prefix + "reports/") and name.endswith(f"/{second}-qa.json")]
                    assert len(rows) == 1 and rows[0]["review_skipped"] == "identical_rejected_frame"
                evidence = {k: v for k, v in f.store.data.items() if k.startswith(prefix)}
                if repeat:
                    assert frozen == (evidence, f.sent), mode
                frozen = evidence, set(f.sent)


def verify_payload_parity(Fixture, job):
    from src import editorial_routerai_two_articles as pipeline
    from src.editorial_memory import digest

    def trace(pilot):
        f = Fixture()
        f.bad_score = False
        sent, transmit = {}, f.transport

        def capture(path, token, body=None, **options):
            if body is not None:
                _, stage = f.operation.get()
                sent[stage] = digest(pipeline.json_bytes({"path": path, "body": body}))
            return transmit(path, token, body, **options)

        f.transport = capture
        with ExitStack() as stack:
            f.install(stack)
            if pilot:
                _activate_pilot(stack, pipeline)
            f.run("legends", target="images")
        return sent

    control, pilot = trace(False), trace(True)
    assert len(control) == 18 and control == pilot

    # A version 3 marker alone is not a production opt-in.
    f = Fixture()
    prefix = "articles/" + digest(f"{job}/legends/1") + "/"
    f.store.data[prefix + "inputs/legends-shot-requirements-v1.json"] = pipeline.json_bytes({"version": 3})
    with ExitStack() as stack:
        f.install(stack)
        try:
            f.run("legends", target="images")
        except pipeline.UnsafeToTest as exc:
            assert str(exc) == "invalid_legends_shot_requirements_contract"
        else:
            raise AssertionError("production selected the offline repeat policy")
        assert not f.sent


def verify_paid_replay(Fixture, job):
    """Keep earlier metered attempts even when one was the same frame."""
    from src import editorial_images as images, editorial_routerai_two_articles as pipeline
    from src.editorial_memory import digest
    from src.editorial_zen_core import CoreBlocked
    from src.editorial_zen_executor import Pause, Session
    from tests.test_editorial_cinema_sources import jpg

    channel = "legends"
    key = f"{job}/{channel}/1"
    prefix = "articles/" + digest(key) + "/"
    contract = prefix + "inputs/legends-shot-requirements-v1.json"
    attempts = [f"image-06-attempt-{n}" for n in (1, 2, 3)]
    second_review = prefix + "requests/" + attempts[1] + "-qas"
    for corrupt in (False, True):
        f = Fixture()
        f.bad_score = False
        f.store.data[contract] = pipeline.json_bytes({"version": 2})
        original, transmit = f.raw[channel][6], f.transport
        replacement = jpg(159)
        with images.decode_candidate(replacement)[0] as rgb:
            f.images[digest(rgb.tobytes())] = (channel, 6)

        def transport(endpoint, *args, **kwargs):
            if endpoint in {"/images", "/chat/completions"}:
                _, stage = f.operation.get()
                if endpoint == "/images" and stage == attempts[2]:
                    f.raw[channel][6] = replacement
                kwargs["on_generation_id"]("rai-fixture-" + stage)
            return transmit(endpoint, *args, **kwargs)

        f.transport = transport
        for stage in attempts[:2]:
            f.replies[stage + "-qas"] = {
                "passed": False, "issues": ["Synthetic defect"], "evidence": "Fixture", "fix": "Synthetic repair.",
                "required_features": [{"index": 0, "visible": False, "evidence": "Missing synthetic feature."}]}
            f.replies[stage + "-retry-check"] = {"compatible": True}
        accept = Session.accept_image

        def pause_before_marking(session, slot, *args):
            if slot == 6:
                raise Pause("fixture_interrupted_after_paid_review")
            return accept(session, slot, *args)

        def receipts():
            return {k: v for k, v in f.store.data.items() if k.startswith(prefix + "requests/")}

        def spend():
            return f.cloud.access(lambda ledger: [tuple(row) for row in ledger.db.execute(
                "SELECT id, main, reserve, actual FROM spend WHERE article=? ORDER BY id", (key,))])

        with ExitStack() as stack:
            f.install(stack)
            with patch.object(Session, "accept_image", new=pause_before_marking):
                f.run(channel, target="images")
            assert f.store.data[prefix + "legends/attempts/" + attempts[1] + ".jpeg"] == original
            assert prefix + "accepted/6.json" not in f.store.data
            assert second_review + ".generation.json" in receipts()
            assert second_review + ".json" in receipts()
            assert len([op for _, op in f.sent if op.startswith("image-06-")]) == 8
            if corrupt:
                altered = json.loads(f.store.data[second_review + ".json"])
                altered["replySha256"] = "0" * 64
                f.store.data[second_review + ".json"] = pipeline.json_bytes(altered)
            frozen = receipts(), spend(), set(f.sent)
            try:
                f.run(channel, target="images")
            except CoreBlocked as exc:
                assert corrupt and str(exc) == "routerai_checkpoint_evidence_invalid", str(exc)
            else:
                assert not corrupt
                assert json.loads(f.store.data[prefix + "accepted/6.json"])["original_sha256"] == digest(replacement)
            assert frozen == (receipts(), spend(), f.sent)
            assert f.store.data[contract] == pipeline.json_bytes({"version": 2})
            assert prefix + "delivery/manifest.json" not in f.store.data
