"""Offline checks for literal cover evidence without changing paid cinema plans."""
from contextlib import ExitStack
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tests import test_editorial_three_channels as common

    forbidden = common.install_isolation()

from src import editorial_routerai_two_articles as two
from src.editorial_length import length_policy


class CinemaCoverAnchorTest(unittest.TestCase):
    intro = "Арина открывает дверь в башню и видит старый помост."
    sections = [{"heading": name, "paragraphs": [paragraph]} for name, paragraph in (
        ("Начало", "У лестницы виден отдельный знак."),
        ("Сцена", "В комнате светится зелёный фонарь."),
        ("Наблюдение", "За окном пустая площадь."),
        ("Место", "Камера держится у высокой двери."),
        ("Смысл", "Видны трещины в серой стене."),
        ("Решение", "На столе лежит старая карта."))]

    def audit(self, cover_anchor):
        images = [{"subject": "Opening tower door", "brief": "Cover frame from opening"}]
        if cover_anchor is not None:
            images[0]["anchor"] = cover_anchor
        images += [{"subject": f"Distinct movie scene {i}", "brief": f"Verified fixture {i}",
                    "anchor": section["paragraphs"][0]} for i, section in enumerate(self.sections, 1)]
        return {"style": "Storyboard", "issues": [], "images": images,
                "claims": [{"claim": self.sections[1]["paragraphs"][0], "source": "S2",
                            "quote": self.sections[1]["paragraphs"][0], "verdict": "supported"}]}

    def test_literal_opening_is_required_only_for_opted_in_cinema_cover(self):
        negatives = (self.sections[-1]["paragraphs"][0], "Под мостом плывёт пароход.", "мост", None)
        with length_policy("v3"):
            for anchor in negatives:
                with self.subTest(anchor=anchor):
                    audit = self.audit(anchor)
                    _, old = two.plan_images(audit, self.sections, cinema=True)
                    self.assertEqual(old[0]["anchor"], anchor or "Opening tower door")
                    with self.assertRaisesRegex(two.UnsafeToTest, "cinema_cover_anchor_unverified"):
                        two.plan_images(audit, self.sections, cinema=True, cinema_cover_intro=self.intro)
            _, current = two.plan_images(self.audit("открывает дверь в башню"), self.sections,
                                         cinema=True, cinema_cover_intro=self.intro)
            self.assertEqual(current[0]["anchor"], "открывает дверь в башню")
            audit = self.audit(self.intro)
            audit["images"][1]["anchor"] = "Под мостом плывёт пароход."
            with self.assertRaisesRegex(two.UnsafeToTest, "image_plan_anchor_outside_section"):
                two.plan_images(audit, self.sections, cinema=True, cinema_cover_intro=self.intro)

    def test_bad_opted_in_cover_does_not_buy_a_corrected_plan_or_request_an_image(self):
        class ReachedIllustration(RuntimeError):
            pass

        qid = "Q81234567"
        film = {"title": "Synthetic Fixture", "original_title": "Synthetic Fixture", "year": 2024, "qid": qid}
        plan = {**film, "film_title": film["title"], "title": "История о старой башне",
                "assignment": "Подготовь пробную рецензию.", "format": "review", "spoilers": False}
        source = self.sections[1]["paragraphs"][0]
        verified = {"film": film, "format": "review", "spoilers": False, "records": [
            {"url": "https://www.wikidata.org/wiki/" + qid, "text": "Test film", "status": "accessible"},
            {"url": "https://www.paramount.com/story-fixture", "text": source, "status": "accessible"}]}
        article = {"intro": [self.intro], "sections": self.sections}
        for opted_in, cover in ((False, "Под мостом плывёт пароход."),
                                (True, "Под мостом плывёт пароход."), (True, self.intro)):
            hold = opted_in and cover != self.intro
            with self.subTest(opted_in=opted_in, hold=hold):
                state = {"inputs/title-audit-contract.json": two.json_bytes({"schema": "zen-core/title-audit-contract-v1"}),
                         two.CINEMA_CONTRACT: two.json_bytes({"schema": "zen-core/cinema-review-source-v3"}),
                         two.CINEMA_REVIEW_OPTIONS: two.json_bytes([film])}
                if opted_in:
                    state[two.CINEMA_COVER_ANCHOR_CONTRACT] = two.json_bytes(
                        {"schema": "zen-core/cinema-cover-anchor-v1"})
                session = Mock(article="cover-proof/cinema/1", mode="autonomous")
                session.read.side_effect = state.get
                session.save.side_effect = state.__setitem__
                session.cinema_registry.return_value = {qid: film}
                session.cinema_correction_options.return_value = None
                session.cinema_evidence.return_value = verified
                session.editorial_replay_state.return_value = (set(), False)
                spend = Mock(image_price=Decimal(0))
                spend.chat.side_effect = AssertionError("unexpected paid visual-plan correction or image")
                resume = {"plan": json.dumps(plan), "draft": "draft", "edited": "edited", "audit": self.audit(cover)}
                with (length_policy("v3"), patch.object(two, "review_source_reader", return_value=Mock()),
                      patch.object(two, "registered_stills", return_value=[{"sha256": str(i)} for i in range(7)]),
                      patch.object(two, "check_text", side_effect=lambda *a, **k: (article, {"issues": []})),
                      patch.object(two, "grammar", return_value={"status": "completed", "issues": []}),
                      patch.object(two, "illustrate", side_effect=ReachedIllustration) as illustrate,
                      self.assertRaises(ReachedIllustration if not hold else two.UnsafeToTest) as result):
                    two.evaluate_channel("cinema", spend, Mock(), {"articles": {}}, None, None, [], ([], []), resume,
                                         checkpoints=session)
                spend.chat.assert_not_called()
                if hold:
                    self.assertEqual(str(result.exception), "cinema_cover_anchor_unverified")
                    session.approve_visual_plan.assert_not_called()
                    session.permit.assert_not_called()
                    illustrate.assert_not_called()
                else:
                    illustrate.assert_called_once()
                    self.assertEqual(illustrate.call_args.args[7][0]["anchor"], cover)


    def run_isolated_replay(self, mode):
        with tempfile.TemporaryDirectory() as work:
            env = dict(HOME=work, USERPROFILE=work, TMPDIR=work, TEMP=work, TMP=work)
            if os.name == "nt":
                env["SystemRoot"] = os.environ["SystemRoot"]
            result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), mode],
                                    cwd=work, env=env, encoding="utf-8", capture_output=True, timeout=150)
        self.assertEqual(result.returncode, 0, result.stderr[-5000:])
        self.assertEqual(result.stdout.strip(), mode + " verified")

    def test_paid_plans_without_cover_pin_replay_unchanged(self):
        self.run_isolated_replay("legacy-replay")

    def test_cover_hold_never_purchases_correction_after_process_restart(self):
        self.run_isolated_replay("opt-in-restart")


def verify_cover_restart(common, mode):
    from src.editorial_zen_executor import Session

    class ReachedImageBoundary(RuntimeError):
        pass

    article_id = f"{common.JOB}/cinema/1"
    prefix = "articles/" + common.digest(article_id) + "/"
    bad_anchor = "Под мостом плывёт пароход."
    step = "editorial_and_image_plan"
    hold = "cinema_cover_anchor_unverified"

    def snapshot(fixture):
        paid_artifacts = {k: v for k, v in fixture.store.data.items()
                          if k.startswith(prefix + "requests/") or k.startswith(prefix + "cinema/")
                          or k.startswith(prefix + "accepted/")}
        spent = fixture.cloud.access(lambda ledger: tuple(map(tuple, ledger.db.execute(
            "SELECT id, main, reserve, actual FROM spend WHERE article=? ORDER BY id", (article_id,)))))
        return spent, paid_artifacts, set(fixture.sent)

    def fresh_worker(fixture):
        # Reopen the stored ledger in a new worker: no session read caches,
        # provider objects, or newly invented receipt data survive.
        restored = common.Store()
        restored.data.update(fixture.store.data)
        fixture.store = restored
        fixture.cloud = common.CloudCore(restored)

    def assert_hold(fixture):
        with unittest.TestCase().assertRaisesRegex(two.UnsafeToTest, hold):
            fixture.run("cinema", target="visual_plan")
        stage = fixture.cloud.access(lambda ledger: json.loads(ledger.db.execute(
            "SELECT result FROM stages WHERE article=? AND stage='visual_plan'", (article_id,)).fetchone()[0]))
        assert stage["status"] == "blocked" and stage["reason"] == hold, stage
        assert not any(key.startswith(prefix + "accepted/") or key.startswith(prefix + "delivery/")
                       for key in fixture.store.data)

    for version in (1, 2, 3) if mode == "legacy-replay" else (3,):
        fixture = common.Fixture()
        synthetic = common.audit("cinema")
        synthetic["images"][0]["anchor"] = bad_anchor
        fixture.replies[step] = synthetic
        session = Session(fixture.cloud, article_id)
        session.save(two.CINEMA_CONTRACT, two.json_bytes({"schema": f"zen-core/cinema-review-source-v{version}"}))
        if mode == "opt-in-restart":
            session.save(two.CINEMA_COVER_ANCHOR_CONTRACT, two.json_bytes({"schema": "zen-core/cinema-cover-anchor-v1"}))
        with ExitStack() as stack:
            fixture.install(stack)
            if mode == "opt-in-restart":
                assert_hold(fixture)
            else:
                fixture.run("cinema", target="visual_plan")
            frozen = snapshot(fixture)
            assert frozen[2] == {("cinema", k) for k in ("plan", "draft", "edit", step)}, frozen[2]
            assert len(frozen[0]) == 4 and all(row[-1] is not None for row in frozen[0])
            assert prefix + "cinema/qwen-visual-plan.json" in frozen[1]
            assert json.loads(frozen[1][prefix + "cinema/qwen-visual-plan.json"])["images"][0]["anchor"] == bad_anchor

            # Even though the fixture could now supply a good answer, replay
            # must use the exact paid audit and never buy another image plan.
            fixture.replies[step] = common.audit("cinema")
            fresh_worker(fixture)
            with patch.object(two, "illustrate", side_effect=ReachedImageBoundary) as illustrate:
                if mode == "opt-in-restart":
                    assert_hold(fixture)
                    # Explicitly retry the synthetic stage rather than rely on
                    # the previous blocked status alone to suppress dispatch.
                    fixture.cloud.access(lambda ledger: ledger.clear_blocked_stage(
                        article_id, "visual_plan", hold), change=True)
                    fresh_worker(fixture)
                    assert_hold(fixture)
                    illustrate.assert_not_called()
                else:
                    with unittest.TestCase().assertRaises(ReachedImageBoundary):
                        fixture.run("cinema", target="images")
                    illustrate.assert_called_once()
                    assert illustrate.call_args.args[7][0]["anchor"] == bad_anchor
                    assert prefix + two.CINEMA_COVER_ANCHOR_CONTRACT not in fixture.store.data
            assert snapshot(fixture) == frozen


if __name__ == "__main__":
    from src import editorial_archive as archive, editorial_cinema as cinema, editorial_images as images
    from src import editorial_review as review, editorial_subscription as subscription
    from src import editorial_visual_matching as visual, editorial_zen_core as core
    from src.editorial_ai_check import MODEL_A
    from src.editorial_memory import digest
    from src.editorial_zen_cloud import CloudCore
    from src.editorial_zen_executor import MeteredRouter, execute
    from tests.test_editorial_cinema_sources import ONE, jpg, private_entry
    from tests.test_editorial_zen_executor import Store

    # Reuse the repository's existing synthetic three-channel transport and
    # fixture. No private stores, account credentials or model calls exist.
    for name in ("archive", "cinema", "images", "review", "subscription", "visual", "core", "MODEL_A", "digest",
                 "CloudCore", "MeteredRouter", "execute", "ONE", "jpg", "private_entry", "Store"):
        setattr(common, name, globals()[name])
    common.pipeline = two
    mode = sys.argv[1]
    assert mode in ("legacy-replay", "opt-in-restart")
    verify_cover_restart(common, mode)
    assert not forbidden, forbidden
    print(mode + " verified")
