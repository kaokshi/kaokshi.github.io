"""Synthetic offline checks for the private editorial evaluation."""
import base64
from decimal import Decimal
import json
import unittest
from unittest.mock import Mock, patch

from src import editorial_routerai_two_articles as two
from src.editorial_length import length_policy


class TwoArticleTest(unittest.TestCase):
    def test_legends_requirements_stay_with_seedream_prompt_and_need_visible_evidence(self):
        text = "Synthetic fact about the prop."
        rows = [{"feature": "distinct synthetic feature", "anchor": text}]
        self.assertEqual(two.legends_shot_requirements(rows, text), rows)
        with self.assertRaisesRegex(two.UnsafeToTest, "image_plan_required_features_invalid"):
            two.legends_shot_requirements(rows, "Different synthetic section.")
        self.assertNotIn(rows[0]["feature"], two.illustration_prompt("synthetic brief", "style"))
        self.assertIn(rows[0]["feature"], two.illustration_prompt("synthetic revision", "style", rows))
        self.assertEqual(two.visible_feature_issues(rows, []), ["image_required_features_review_invalid"])
        observation = {"index": 0, "visible": False, "evidence": "Synthetic feature is absent."}
        self.assertEqual(two.visible_feature_issues(rows, [observation]), ["image_required_feature_missing"])
        self.assertEqual(two.visible_feature_issues(rows, [{**observation, "visible": True}]), [])

    def test_legends_shot_contract_preserves_previously_reserved_plan(self):
        checkpoint = Mock()
        stored = {"requests/editorial_and_image_plan.generation.json": b"historical generation receipt"}
        checkpoint.read.side_effect = stored.get
        checkpoint.save.side_effect = stored.__setitem__
        self.assertFalse(two.pinned_legends_shot_requirements(checkpoint))
        checkpoint.save.assert_not_called()
        stored.clear()
        self.assertEqual(two.pinned_legends_shot_requirements(checkpoint), 2)
        stored["requests/editorial_and_image_plan.json"] = b"new response"
        self.assertEqual(two.pinned_legends_shot_requirements(checkpoint), 2)
        checkpoint.save.assert_called_once()
        stored["inputs/legends-shot-requirements-v1.json"] = two.json_bytes({"version": 1})
        self.assertEqual(two.pinned_legends_shot_requirements(checkpoint), 1)
        checkpoint.save.assert_called_once()

    def test_working_heading_labels_are_not_reader_facing_content(self):
        for label in ("Финал-крючок", "ФИНАЛ — КРЮЧОК", "CTA", "Блок 2: проверка",
                      "Призыв к подписке", "Финал-крючок: продолжение"):
            with self.subTest(label=label):
                raw = f"Синтетическое вступление.\n\n**{label}**\n\nСинтетический абзац."
                for channel in ("science", "legends", "cinema"):
                    _, checks = two.check_text(raw, channel, [], reader_headings=True)
                    self.assertIn("working_heading: " + label, checks["issues"])
                _, legacy = two.check_text(raw, "legends", [])
                self.assertNotIn("working_heading: " + label, legacy["issues"])
        for label in ("Финал", "Крючок", "Крючок в образце", "Финал фильма", "Разделение"):
            article = {"sections": [{"heading": label, "paragraphs": ["Финал-крючок в цитате."]}]}
            self.assertEqual(two.editorial_review.working_heading_issues(article), [])

    def test_new_reader_contract_catches_decorated_labels_without_changing_prose_or_old_inputs(self):
        for label in ("[CTA]", "[Раздел 3]: пояснение", "Блок №2 — текст", "ＣＴＡ", "C\u200bTA",
                      "Финал−крючок", "Финал\u00adкрючок", "Финал\u200b-крючок", "«Призыв к подписке»"):
            raw = f"Вступление.\n\n**{label}**\n\nСодержание."
            for channel in ("science", "legends", "cinema"):
                with self.subTest(label=label, channel=channel):
                    article, current = two.check_text(raw, channel, [], reader_headings=2)
                    original, historical = two.check_text(raw, channel, [], reader_headings=1)
                    self.assertEqual(article, original)
                    self.assertEqual(article["sections"][0]["heading"], label)
                    self.assertIn("working_heading: " + label, current["issues"])
                    self.assertNotIn("working_heading: " + label, historical["issues"])
        for label in ("Финал фильма", "Блок №2 реактора", "Раздел 3 закона", "«CTA» в рекламе", "Крючок на счастье"):
            raw = f"Вступление.\n\n**{label}**\n\n[CTA] и «Финал-крючок» в цитате."
            _, checks = two.check_text(raw, "legends", [], reader_headings=2)
            self.assertFalse(any(i.startswith("working_heading: ") for i in checks["issues"]))

    def test_new_reader_contract_catches_directives_but_leaves_prose_intact(self):
        for label in ("[CTA]", "[Финал−крючок]", "Финал\u00adкрючок", "Призыв к подписке:",
                      "[ＣＴＡ] Подпишитесь на наш канал.", "CTA: Подписывайтесь на канал.",
                      "Призыв к подписке: Следите за каналом."):
            for intro, body in ((label, "Текст."), ("Вступление.", label)):
                raw = f"{intro}\n\n**Название**\n\n{body}"
                _, checks = two.check_text(raw, "legends", [], reader_headings=3)
                self.assertIn("working_paragraph_marker", checks["issues"])
            raw = f"{label}\n\n**Название**\n\n{label}"
            for channel in ("science", "legends", "cinema"):
                with self.subTest(label=label, channel=channel):
                    article, current = two.check_text(raw, channel, [], reader_headings=3)
                    self.assertEqual(current["issues"].count("working_paragraph_marker"), 1)
                    for version in (0, 1, 2):
                        original, old = two.check_text(raw, channel, [], reader_headings=version)
                        self.assertEqual(article, original)
                        self.assertNotIn("working_paragraph_marker", old["issues"])
        for line in ("Финал-крючок у режиссёра не удался.", "[CTA] и «Финал-крючок» в цитате.",
                     "CTA: как это работает?", "«CTA» в рекламе", "CTA: подписаться или прочесть?",
                     "Блок №2 реактора", "Раздел 3 закона", "Подпишитесь на наш канал."):
            for raw in (f"{line}\n\n**[CTA]**\n\nТекст.", f"Вступление.\n\n**[CTA]**\n\n{line}"):
                _, current = two.check_text(raw, "legends", [], reader_headings=3)
                self.assertIn("working_heading: [CTA]", current["issues"])
                self.assertNotIn("working_paragraph_marker", current["issues"])

    def test_reader_heading_v3_only_for_new_orders_and_old_pins_stay_byte_identical(self):
        saved = {}
        checkpoint = Mock()
        checkpoint.read.side_effect = saved.get
        checkpoint.save.side_effect = saved.__setitem__
        key = "inputs/reader-heading-contract.json"
        with length_policy("v3"):
            self.assertEqual(two.pinned_reader_heading_contract(checkpoint), 3)
            self.assertEqual(saved[key], two.json_bytes({"schema": "zen-core/reader-heading-v3"}))
            saved["requests/plan.json"] = b"paid"
            for version in (3, 2, 1):
                saved[key] = two.json_bytes({"schema": f"zen-core/reader-heading-v{version}"})
                original = dict(saved)
                self.assertEqual(two.pinned_reader_heading_contract(checkpoint), version)
                self.assertEqual(saved, original)
            checkpoint.save.assert_called_once()

    def test_reader_heading_contract_preserves_historical_paid_inputs(self):
        saved = {}
        checkpoint = Mock()
        checkpoint.read.side_effect = saved.get
        checkpoint.save.side_effect = saved.__setitem__
        for version in ("v1", "v2"):
            with length_policy(version):
                self.assertFalse(two.pinned_reader_heading_contract(checkpoint))
        with length_policy("v3"):
            for name in ("requests/plan.json", "requests/draft.generation.json",
                         "requests/edit.claudy-before.json", "requests/editorial_and_image_plan.json"):
                saved.clear()
                saved[name] = b"synthetic historical evidence"
                self.assertFalse(two.pinned_reader_heading_contract(checkpoint))
            checkpoint.save.assert_not_called()
            saved.clear()
            self.assertTrue(two.pinned_reader_heading_contract(checkpoint))
            saved["requests/plan.json"] = b"synthetic paid plan"
            self.assertTrue(two.pinned_reader_heading_contract(checkpoint))
            checkpoint.save.assert_called_once()
            saved["inputs/reader-heading-contract.json"] = b"invalid"
            with self.assertRaisesRegex(two.UnsafeToTest, "reader_heading_contract_invalid"):
                two.pinned_reader_heading_contract(checkpoint)

    def test_science_ordered_review_requires_a_positive_observation_for_every_exact_slot(self):
        from src.editorial_zen_executor import classify

        self.assertEqual(classify(two.SCIENCE_ORDERED_VISUAL_REVIEW, "draft"), ("qa", "required_check", None))
        article = {"intro": ["Synthetic introduction."],
                   "sections": [{"heading": "Synthetic section", "paragraphs": ["Synthetic section text."]}]}
        rows = [{"file": f"image-{i:02d}.jpg", "section": 1, "sha256": str(i), "kind": "diagram",
                 "scene": "Synthetic scene", "rights_status": "original_programmatic_graphic"} for i in range(2)]
        response = {"passed": True, "best_cover_slot": 0, "issues": [],
                    "matches": [{"slot": i, "match": True, "evidence": "Synthetic evidence"} for i in range(2)]}
        spend = Mock()
        spend.chat.side_effect = lambda *a, **k: two.json_bytes(response).decode()
        with patch.object(two, "contact_sheet") as sheet:
            self.assertTrue(two.science_ordered_visual_review(spend, article, "Title", rows, ["a", "b"], 0)["passed"])
            sheet.assert_called_with(["a", "b"], numbered=True)
            response["matches"][1]["slot"] = 0
            self.assertFalse(two.science_ordered_visual_review(spend, article, "Title", rows, ["a", "b"], 0)["passed"])
            self.assertFalse(two.science_ordered_visual_review(spend, article, "Title", rows[::-1], ["a", "b"], 0)["passed"])
        self.assertEqual(spend.chat.call_count, 2)

    def test_science_second_opinion_requires_source_quotes_and_every_objection_resolved(self):
        from src.editorial_zen_executor import classify

        stage = f"image-05-{two.SCIENCE_SOURCE_REVIEW_FINAL}-attempt-1"
        operation = f"{stage}-{two.SCIENCE_SOURCE_SECOND_OPINION}"
        self.assertEqual(classify(operation, "draft"), ("images", "required_check", None))
        raw = b"synthetic pinned image"
        text = "Exact article description."
        source_text = "Exact source description."
        verdict = {"passed": False, "issues": ["First defect", "Second defect"]}
        saved = {"sha256": two.digest(raw), "text": text, "issues": verdict["issues"],
                 "source": {"text": source_text}}
        checkpoint, spend = Mock(), Mock()
        checkpoint.read.return_value = two.json_bytes(saved)
        spend.models = two.MODELS
        metadata = {"rights_status": "license_metadata_verified", "ai_generated": False}
        result = {"passed": True, "evidence": "Visible feature", "anchor": text, "source_quote": source_text,
                  "findings": [{"index": 0, "blocking": False, "evidence": "Shown on left"},
                               {"index": 1, "blocking": False, "evidence": "Visible label"}]}
        spend.chat.side_effect = lambda *a, **k: two.json_bytes(result).decode()
        with patch.object(two, "decode_candidate", return_value=(None, 0)), patch.object(two, "thumbnail"):
            self.assertTrue(two.science_source_second_opinion(
                spend, checkpoint, stage, {}, text, metadata, raw, verdict, 0)["passed"])
            result["findings"][1]["blocking"] = True
            self.assertFalse(two.science_source_second_opinion(
                spend, checkpoint, stage, {}, text, metadata, raw, verdict, 0)["passed"])
            result["findings"][1]["blocking"] = False
            result["source_quote"] = "Fabricated source quotation."
            self.assertFalse(two.science_source_second_opinion(
                spend, checkpoint, stage, {}, text, metadata, raw, verdict, 0)["passed"])
        checkpoint.save.assert_not_called()

    def test_editor_applies_only_unique_non_overlapping_excerpts(self):
        text = "Untouched introduction. Synthetic error A. Keep this paragraph. Synthetic error B."
        rows = [{"before": "Synthetic error B.", "after": "Synthetic correction B."},
                {"before": "Synthetic error A.", "after": "Synthetic correction A."}]
        reply = two.json_bytes({"patches": rows}).decode()
        self.assertEqual(two.apply_editorial_patches(text, reply),
                         "Untouched introduction. Synthetic correction A. Keep this paragraph. Synthetic correction B.")
        for invalid in ([{"before": "Synthetic error", "after": "Ambiguous"}],
                        [{"before": "Missing excerpt", "after": "Missing fix"}],
                        [{"before": text, "after": "Completely different text."}],
                        [rows[1], {"before": "error A. Keep", "after": "Overlapping"}]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(two.UnsafeToTest, "editorial_patch_invalid"):
                two.apply_editorial_patches(text, two.json_bytes({"patches": invalid}).decode())

    def test_duplicate_patch_fields_are_not_retryable_or_applied_last_value_wins(self):
        from src.editorial_zen_core import CoreBlocked

        text = "Keep this. Change here."
        valid = '{"patches":[{"before":"Change here.", "after":"Updated."}]}'
        for bad in ('{"patches":[], ' + valid[1:], '{"p\\u0061tches":[], ' + valid[1:],
                    valid.replace('"before":', '"before":"Keep this.", "before":'),
                    valid.replace('"after":', '"after":"", "after":'),
                    valid[:-1] + ', "patches":[]}'):
            with self.subTest(body=bad), self.assertRaisesRegex(CoreBlocked, "editorial_patch_ambiguous"):
                two.apply_editorial_patches(text, bad)
        self.assertEqual(two.apply_editorial_patches(text, "```json\n" + valid + "\n```"),
                         "Keep this. Updated.")
        with self.assertRaisesRegex(two.UnsafeToTest, "editorial_patch_invalid"):
            two.apply_editorial_patches(text, '{"patches":[]}')

    def test_cover_review_maps_each_heading_to_its_slot_without_changing_old_prompts(self):
        article = {"sections": [{"heading": f"Section {i}"} for i in range(1, 7)]}
        old = two.cover_review_prompt(article, "Title", "Style", aligned=False)
        self.assertEqual(two.digest(old), "7c6d8cb21765eab424c167c4e06040ae546473fc415f22f7e8ca7be8aa20477e")
        prompt = two.cover_review_prompt(article, "Title", "Style", aligned=True)
        self.assertNotIn("сильнейшая Не требуй", prompt)
        self.assertIn("Слот 0 — обложка. Это лучший кадр для статьи «Title»?", prompt)
        self.assertIn("; ".join(f"{i}: Section {i}" for i in range(1, 7)), prompt)
        self.assertIn("best_cover_slot (целое от 0 до 6)", prompt)
        self.assertLess(len(prompt.encode()), len(old.encode()))

    def test_cover_review_contract_only_starts_on_unpaid_v3_plans_and_replays_unchanged(self):
        key = "inputs/cover-review-contract.json"
        stored = {}
        checkpoint = Mock(next_stage="plan")
        checkpoint.read.side_effect = stored.get
        checkpoint.save.side_effect = stored.__setitem__
        for policy in ("v1", "v2"):
            with length_policy(policy):
                self.assertFalse(two.pinned_cover_brief(checkpoint))
        with length_policy("v3"):
            self.assertFalse(two.pinned_cover_brief(None))
            for step in ("plan", "draft-length-retry.claudy-settlement", "edit.generation",
                         "editorial_and_image_plan", "article_visual_review.claudy-before"):
                stored.clear()
                stored[f"requests/{step}.json"] = b"historical evidence"
                self.assertFalse(two.pinned_cover_brief(checkpoint))
            stored.clear()
            checkpoint.next_stage = "images"
            self.assertFalse(two.pinned_cover_brief(checkpoint))
            checkpoint.save.assert_not_called()
            checkpoint.next_stage = "plan"
            self.assertTrue(two.pinned_cover_brief(checkpoint))
            stored["requests/plan.json"] = b"paid"
            checkpoint.next_stage = "qa"
            self.assertTrue(two.pinned_cover_brief(checkpoint))
            checkpoint.save.assert_called_once_with(key, two.json_bytes({"schema": "zen-core/cover-review-v1"}))
            stored[key] = b"invalid"
            with self.assertRaisesRegex(two.UnsafeToTest, "cover_review_contract_invalid"):
                two.pinned_cover_brief(checkpoint)
            checkpoint.save.assert_called_once()

    def test_editorial_patch_contract_keeps_paid_legacy_plans(self):
        stored = {}
        checkpoint = Mock()
        checkpoint.read.side_effect = stored.get
        checkpoint.save.side_effect = stored.__setitem__
        for suffix in (".json", ".generation.json", ".claudy-before.json"):
            stored.clear()
            stored["requests/plan" + suffix] = b"synthetic historical input"
            self.assertFalse(two.pinned_editorial_patch_contract(checkpoint))
            self.assertNotIn("inputs/editorial-patch-contract.json", stored)
        stored.clear()
        self.assertTrue(two.pinned_editorial_patch_contract(checkpoint))
        stored["requests/plan.json"] = b"synthetic paid plan"
        self.assertTrue(two.pinned_editorial_patch_contract(checkpoint))

    def test_patch_response_rules_are_pinned_before_requests_only_for_new_orders(self):
        key = "inputs/editorial-patch-contract.json"
        stored = {}
        checkpoint = Mock()
        checkpoint.read.side_effect = stored.get
        checkpoint.save.side_effect = stored.__setitem__
        with length_policy("v3"):
            for step in ("draft-length-retry.claudy-settlement", "edit.generation", "editorial_and_image_plan"):
                stored.clear()
                stored["requests/" + step + ".json"] = b"partial"
                self.assertEqual(two.pinned_editorial_patch_contract(checkpoint), 0)
                checkpoint.save.assert_not_called()
            stored.clear()
            self.assertEqual(two.pinned_editorial_patch_contract(checkpoint), 2)
            v2 = two.json_bytes({"schema": "zen-core/editorial-patch-v2"})
            checkpoint.save.assert_called_once_with(key, v2)
            stored["requests/plan.json"] = b"planned"
            self.assertEqual(two.pinned_editorial_patch_contract(checkpoint), 2)
            stored[key] = two.json_bytes({"schema": "zen-core/editorial-patch-v1"})
            self.assertEqual(two.pinned_editorial_patch_contract(checkpoint), 1)
            stored[key] = b"{}"
            with self.assertRaisesRegex(two.UnsafeToTest, "editorial_patch_contract_invalid"):
                two.pinned_editorial_patch_contract(checkpoint)
            checkpoint.save.assert_called_once()
        for policy in ("v1", "v2"):
            with length_policy(policy):
                stored.clear()
                self.assertEqual(two.pinned_editorial_patch_contract(checkpoint), 1)
                stored[key] = v2
                with self.assertRaisesRegex(two.UnsafeToTest, "editorial_patch_contract_invalid"):
                    two.pinned_editorial_patch_contract(checkpoint)

    def test_fresh_patches_do_not_ask_for_a_whole_article_or_a_seventh_section(self):
        with length_policy("v3"):
            full, corrections = two.editorial_prompt_rules(True, 2)
            for request in (full, corrections):
                self.assertIn("Ровно шесть смысловых разделов", request)
                self.assertNotIn("6–7", request)
                for requirement in ("3000–6000", "6001–7000", "length_exception_reason"):
                    self.assertIn(requirement, request)
            self.assertIn("возвращай только текст статьи", full)
            prompt = two.EDITORIAL_PATCH_INSTRUCTION + corrections
            self.assertIn("Верни только JSON с массивом patches", prompt)
            self.assertNotIn("возвращай только текст статьи", prompt)
        for policy in ("v1", "v2", "v3"):
            with length_policy(policy):
                for strict in (False, True):
                    old = (two.policy_strict_rules() if strict else two.policy_rules()) + " Ровно шесть разделов."
                    for contract in (0, 1):
                        self.assertEqual(two.editorial_prompt_rules(strict, contract), (old, old))

    def test_new_cinema_order_uses_standard_limit_even_with_length_exception(self):
        structural = {"chars_without_spaces": 6100, "issues": []}
        with length_policy("v3"), patch.object(two, "structural_checks", side_effect=lambda *a: {
                **structural, "issues": []}):
            _, new = two.check_text("Синтетическое вступление.", "cinema", [], standard_cinema=True)
            _, archived = two.check_text("Синтетическое вступление.", "cinema", [])
        self.assertIn("article_length_exceeds_6000", new["issues"])
        self.assertNotIn("article_length_exceeds_6000", archived["issues"])

    def test_pending_photo_is_only_a_private_fallback_after_verified_search(self):
        scene, cache = {"kind": "photo", "query": "synthetic photo"}, {}
        pending = [(b"synthetic-photo", {"rights_status": "rights_review_pending"})]
        with patch.object(two, "ranked_photo_pool", side_effect=[[], [], pending]) as lookup:
            with self.assertRaisesRegex(two.UnsafeToTest, "image_plan_photo_unavailable"):
                two.require_findable_photos([scene], cache)
            two.require_findable_photos([scene], cache, private_review=True)
            self.assertEqual(lookup.call_args.kwargs, {"pending": True})
        with patch.object(two, "ranked_photo_pool", return_value=pending) as lookup:
            two.require_findable_photos([scene], cache, private_review=True)
            lookup.assert_called_once_with(scene, cache)

    def test_science_title_recovery_requires_independent_cover_and_body_verdict(self):
        article = {"intro": ["Synthetic scientific text."], "sections": []}
        audit = {"issues": ["Synthetic heading mismatch."], "claims": []}
        spend = Mock()
        proposed = '{"title":"Synthetic replacement heading"}'
        verdict = '{"issues":[],"cover_compatible":true,"evidence":"Synthetic paragraph and pixel evidence"}'
        spend.chat.side_effect = [proposed, verdict, proposed, '{"issues":[],"cover_compatible":false}']
        title, revised, evidence = two.recover_science_title(
            spend, article, "Synthetic initial heading", audit, audit["issues"], [], "fixture-image", Decimal(0))
        self.assertEqual(title, "Synthetic replacement heading")
        self.assertEqual(revised, {"issues": [], "claims": []})
        self.assertEqual(evidence["text_sha256"], two.digest(two.canonical(article)))
        self.assertEqual(spend.chat.call_args.kwargs["pictures"], ("fixture-image",))
        with self.assertRaisesRegex(two.UnsafeToTest, "science_title_recovery_rejected"):
            two.recover_science_title(
                spend, article, "Synthetic initial heading", audit, audit["issues"], [], "fixture-image", Decimal(0))

    def test_title_contract_is_pinned_before_first_paid_plan(self):
        saved = {}
        checkpoint = Mock()
        checkpoint.read.side_effect = saved.get
        checkpoint.save.side_effect = saved.__setitem__
        with length_policy("v3"):
            self.assertTrue(two.pinned_title_contract(checkpoint))
            saved["requests/plan.json"] = b"synthetic paid checkpoint"
            self.assertTrue(two.pinned_title_contract(checkpoint))
        checkpoint.save.assert_called_once()
        self.assertIn("Fixture title", two.title_contract_instruction("Fixture title", True))
        self.assertEqual(two.title_contract_instruction("Fixture title", False), "")

    def test_a_rejected_correction_becomes_the_base_of_the_next_attempt(self):
        # A correction that is refused, for example because it fell below the
        # minimum length, still shows what the editor changed. The next attempt
        # must receive that text, otherwise it repeats the same mistake with the
        # same remark until every attempt is spent.
        revised = "исходный текст"
        article = {"sections": []}
        checks = {"issues": []}
        issues = ["старая проблема"]
        reviewed = "сокращённый текст"
        candidate = {"sections": [{"heading": "S", "paragraphs": ["текст"]}]}
        candidate_checks = {"issues": ["article_length: 100 (short_text)"],
                            "chars_without_spaces": 100}

        base, candidate_article, candidate_result, problems = two.carry_correction(
            revised, article, checks, issues, reviewed, candidate, candidate_checks)

        self.assertEqual(base, reviewed)
        self.assertEqual(candidate_article, candidate)
        self.assertEqual(candidate_result, candidate_checks)
        # The remaining problem of the refused version is passed on.
        self.assertIn("article_length: 100 (short_text)", problems)
        self.assertIn("старая проблема", problems)

    def test_final_cinema_evidence_correction_has_an_independent_pinned_request(self):
        film = {"original_title": "Synthetic Film", "year": 2001}
        article = {"intro": ["Synthetic introduction."],
                   "sections": [{"paragraphs": ["Synthetic paragraph about a verified press still."]}]}
        scene = {"kind": "photo", "subject": "Original synthetic photo", "section": 1}
        rows = {"images": [{"slot": 1, "subject": "An existing synthetic film still",
                            "brief": "Only what the source supplies",
                            "anchor": "a verified press still"}]}
        checkpoint, spend = Mock(), Mock()
        checkpoint.read.return_value = None
        spend.chat.return_value = two.json_bytes(rows).decode()
        result = two.cinema_image_repair(spend, checkpoint, article, "Synthetic press evidence",
                                        film, [scene, scene], {
                                            1: {"stage": "cinema/image-01-repair-attempt-1",
                                                "reason": "image_semantic_review_rejected"}},
                                        Decimal(0), final=True)
        self.assertEqual(set(result), {1})
        self.assertEqual(checkpoint.save.call_args.args[0], "inputs/cinema-image-repair-final.json")
        self.assertEqual(spend.chat.call_args.args[1], "cinema-image-repair-final")
        self.assertIn("непроверенным", spend.chat.call_args.args[3])

    def test_repeated_json_object_recovers_the_complete_copy_only(self):
        # A streamed reply can repeat its JSON body. The complete copy wins
        # over the one that still carries placeholder fields.
        placeholder = ('{"issues":[],"claims":[],"style":"Synthetic style",'
                       '"must_show_placeholder":true,"images":[{"subject":"A","brief":"b"}]}')
        complete = ('{"issues":[],"claims":[],"style":"Synthetic style",'
                    '"images":[{"subject":"A","brief":"b","must_show":[{"feature":"x","anchor":"y"}]}]}')
        recovered = two.object_response(placeholder + "\n" + complete, recover_repeated=True)
        self.assertEqual(recovered["images"][0]["must_show"][0]["feature"], "x")
        self.assertNotIn("must_show_placeholder", recovered)
        # A plain, single object still parses normally, with and without recovery.
        self.assertEqual(two.object_response(complete), json.loads(complete))
        self.assertEqual(two.object_response(complete, recover_repeated=True), json.loads(complete))
        # Strict parsing stays strict: an ambiguous reply is refused by default.
        with self.assertRaisesRegex(two.UnsafeToTest, "editorial_json_invalid"):
            two.object_response(placeholder + "\n" + complete)
        # Contradicting or unrelated objects are never merged into one.
        for bad in ('{"a":1}\n{"a":2}', '{"a":1}\n{"b":2}', '{"a":1}\n[1,2]',
                    'not json at all', '{"a":1}{"b":2}'):
            with self.subTest(bad=bad), self.assertRaisesRegex(two.UnsafeToTest, "editorial_json_invalid"):
                two.object_response(bad, recover_repeated=True)

    def test_all_audit_copies_must_agree_even_with_an_incomplete_first_response(self):
        from itertools import permutations

        partial = {"style": "fixture"}
        complete = {**partial, "issues": [], "images": [{"subject": "A", "anchor": "One"}]}
        for disagreement in ({**complete, "issues": ["Missing reference"]},
                             {**complete, "images": [{"subject": "A", "anchor": "Two"}]}):
            for rows in permutations((partial, complete, disagreement)):
                with self.subTest(rows=rows), self.assertRaisesRegex(two.UnsafeToTest, "editorial_json_invalid"):
                    two.object_response("\n".join(map(json.dumps, rows)), recover_repeated=True)
        bodies = [json.dumps(item) for item in (partial, complete, complete)]
        for reply in ("".join(bodies), "\n".join("```json\n" + x + "\n```" for x in bodies)):
            self.assertEqual(two.object_response(reply, recover_repeated=True), complete)

    def test_repeated_audit_never_skips_non_objects_partial_tails_or_duplicate_fields(self):
        valid = '{"issues":[],"images":[{"subject":"A"}]}'
        repeated = valid + valid
        for bad in ('{"issues":["unresolved"],"issues":[]}', '{"images":[{"subject":"A","subject":"B"}]}',
                    '{"passed":true}{"passed":1}', repeated + '[]', repeated + 'false',
                    repeated + '{"issues":', repeated + '{"issues":["unresolved"],"issues":[]}'):
            with self.subTest(body=bad), self.assertRaisesRegex(two.UnsafeToTest, "editorial_json_invalid"):
                two.object_response(bad, recover_repeated=True)

    def test_duplicate_image_decisions_cannot_be_salvaged_as_independent_approval(self):
        from src.editorial_zen_core import CoreBlocked

        replies = ('{"passed":false,"passed":true,"issues":[],"evidence":"visible"}',
                   '{"issues":["wrong scene"],"issues":[],"passed":true,"evidence":"visible"}',
                   '{"required_features":[{"index":0,"visible":false,"visible":true}]}',
                   '{"images":[{"slot":0,"candidate":1,"candidate":2}]}',
                   '{"findings":[{"index":0,"blocking":true,"blocking":false}]}')
        for body in replies:
            for parser in (two.image_decision_response, two.independent_scene_response,
                           lambda text: two.independent_scene_response(text, salvage=True),
                           lambda text: two.cinema_gallery_response("Note:\n```json\n" + text + "\n```")):
                with self.subTest(body=body, parser=parser), self.assertRaisesRegex(
                        CoreBlocked, "image_decision_ambiguous"):
                    parser(body)
        rejected = '{"passed":false,"issues":["wrong scene"],"evidence":"not visible"}'
        self.assertEqual(two.independent_scene_response(rejected, salvage=True), json.loads(rejected))

    def test_scene_review_recovers_only_quotes_in_evidence_for_versioned_reviews(self):
        malformed = '{"passed":true,"issues":[],"evidence":"Synthetic "quoted words" visible."}'
        with self.assertRaisesRegex(two.UnsafeToTest, "editorial_json_invalid"):
            two.independent_scene_response(malformed)
        self.assertEqual(two.independent_scene_response(malformed, salvage=True), {
            "passed": True, "issues": [], "evidence": 'Synthetic "quoted words" visible.'})
        for corrupted in (malformed.replace("true", "maybe"),
                          malformed.replace("[]", "[not-JSON]"),
                          malformed.replace('"quoted words"', '"unclosed'),
                          malformed + ' {"passed":false}'):
            with self.subTest(corrupted=corrupted), self.assertRaises(two.UnsafeToTest):
                two.independent_scene_response(corrupted, salvage=True)

    def test_new_gallery_preserves_assignments_when_a_slot_has_no_matching_still(self):
        context = [{"slot": 0, "text": "Synthetic scene alpha."},
                   {"slot": 1, "text": "Synthetic scene beta."}]
        sha = "a" * 64
        registry = {sha: {"sha256": sha}}
        scenes = [{"kind": "photo"}] * 2
        reply = {"images": [{"slot": 0, "candidate": 0, "subject": "Synthetic figure",
                             "brief": "Synthetic verified still", "anchor": "Synthetic scene alpha"},
                            {"slot": 1, "candidate": None}]}
        with self.assertRaisesRegex(two.UnsafeToTest, "image_semantic_review_rejected"):
            two.validate_cinema_gallery_selection(reply, context, [sha], scenes, registry)
        repairs, selected = two.validate_cinema_gallery_selection(
            reply, context, [sha], scenes, registry, allow_partial=True)
        self.assertEqual(set(repairs), {0})
        self.assertEqual(selected, {0: registry[sha]})

    def test_gallery_requires_unique_registered_still_and_literal_anchor(self):
        context = [{"slot": 1, "text": "Synthetic scene alpha."},
                   {"slot": 2, "text": "Synthetic scene beta."}]
        candidates = ["a" * 64, "b" * 64]
        registry = {sha: {"sha256": sha} for sha in candidates}
        scenes = [{"kind": "photo"} for _ in range(3)]
        first = {"slot": 1, "candidate": 0, "subject": "Synthetic figure alpha",
                 "brief": "Visible synthetic detail alpha", "anchor": "scene alpha"}
        second = {"slot": 2, "candidate": 1, "subject": "Synthetic figure beta",
                  "brief": "Visible synthetic detail beta", "anchor": "scene beta"}
        repairs, selected = two.validate_cinema_gallery_selection(
            {"images": [first, second]}, context, candidates, scenes, registry)
        self.assertEqual(set(repairs), {1, 2})
        self.assertEqual(selected[1]["sha256"], candidates[0])
        self.assertEqual(selected[2]["sha256"], candidates[1])
        for bad in ({**second, "candidate": 0}, {**second, "candidate": None},
                    {**second, "candidate": 2}, {**second, "anchor": "unrelated text"},
                    {**second, "slot": 1}):
            with self.subTest(bad=bad), self.assertRaises(two.UnsafeToTest):
                two.validate_cinema_gallery_selection(
                    {"images": [first, bad]}, context, candidates, scenes, registry)
        with self.assertRaisesRegex(two.UnsafeToTest, "film_still_unavailable"):
            two.validate_cinema_gallery_selection(
                {"images": [first, second]}, context, candidates, scenes, {candidates[0]: registry[candidates[0]]})

    def test_gallery_replays_frozen_pixels_and_scope_without_new_search(self):
        film = {"qid": "Q1", "original_title": "Synthetic Film", "year": 2001}
        article = {"intro": ["Synthetic intro."], "sections": [
            {"heading": "Alpha", "paragraphs": ["Synthetic scene alpha."]},
            {"heading": "Beta", "paragraphs": ["Synthetic scene beta."]}]}
        scenes = [{"kind": "photo", "subject": "Synthetic figure"} for _ in range(3)]
        images = [b"synthetic-image-alpha", b"synthetic-image-beta", b"accepted-cover"]
        registry = [{"sha256": two.digest(image)} for image in images]
        reply = {"images": [
            {"slot": 1, "candidate": 0, "subject": "Synthetic figure alpha",
             "brief": "Visible synthetic detail alpha", "anchor": "scene alpha"},
            {"slot": 2, "candidate": 1, "subject": "Synthetic figure beta",
             "brief": "Visible synthetic detail beta", "anchor": "scene beta"}]}
        checkpoint, spend = Mock(), Mock()
        saved = {}
        checkpoint.read.side_effect = saved.get
        checkpoint.save.side_effect = saved.__setitem__
        spend.chat.return_value = two.json_bytes(reply).decode()
        failures = {1: {}, 2: {}}
        with patch.object(two, "registered_stills", return_value=registry), \
                patch.object(two, "still_candidates", return_value=registry), \
                patch.object(two, "ranked_film_stills", return_value=[
                    (images[0], {}), (images[1], {})]) as rank, \
                patch.object(two, "decode_candidate", return_value=(Mock(), None)), \
                patch.object(two, "thumbnail", return_value="synthetic-preview"), \
                patch.object(two, "contact_sheet", return_value="synthetic-sheet"):
            first = two.cinema_gallery_recovery(
                spend, checkpoint, article, "Synthetic title", film, {}, scenes, failures,
                [{"original_sha256": registry[2]["sha256"]}], Decimal(0))
            self.assertEqual(rank.call_count, 2)
            self.assertTrue(all(registry[2] not in call.args[2] for call in rank.call_args_list))
            first_request = spend.chat.call_args
            second = two.cinema_gallery_recovery(
                spend, checkpoint, article, "Synthetic title", film, {}, scenes, {2: {}},
                [{"original_sha256": registry[0]["sha256"]},
                 {"original_sha256": registry[2]["sha256"]}], Decimal(0))
            self.assertEqual(rank.call_count, 2)
            self.assertEqual(first, second)
            self.assertEqual(spend.chat.call_args, first_request)
            checkpoint.save.assert_called_once()
            self.assertEqual(spend.chat.call_args.kwargs["pictures"], ("synthetic-sheet",))


    def cinema_story_audit_prompts(self, version, *, spoilers, retry=False):
        from src.editorial_cinema import evidence as checked_sources

        class ReachedAudit(RuntimeError):
            pass

        qid, title = "Q81234567", "Synthetic Fixture"
        option = {"qid": qid, "title": title, "original_title": title, "year": 2024}
        plan = {**option, "film_title": title, "title": "Синтетический сюжет фильма",
                "assignment": "Подготовь пробную рецензию.", "format": "retelling" if spoilers else "review",
                "spoilers": spoilers}
        urls = ["https://www.paramount.com/story-fixture", "https://www.rogerebert.com/reviews/story-fixture"]
        rows = [{"url": url, "status": "accessible", "text": title + ": " + synopsis * 24}
                for url, synopsis in zip(urls, (
                    "Arina leaves the tower before finding the map. The final reveal follows those events. ",
                    "The film shows Arina step out of the tower, then discover the map, before the final twist. "))]
        identity = {"film": {**option, "years": [2024], "cast": ["Actor"], "directors": ["Director"]},
                    "documents": [{"url": "https://www.wikidata.org/wiki/" + qid, "status": "accessible",
                                   "text": "Test film metadata"}]}
        registry = {qid: {**option, "plot_sources": [{"url": url, "reviewed": True, "version_year": 2024,
                                                     "kind": "complete_plot"} for url in urls]}}
        state = {"inputs/title-audit-contract.json": two.json_bytes({"schema": "zen-core/title-audit-contract-v1"})}
        if version is not None:
            state[two.CINEMA_CONTRACT] = two.json_bytes({"schema": f"zen-core/cinema-review-source-v{version}"})
            state[two.CINEMA_REVIEW_OPTIONS] = two.json_bytes([option])
        checkpoint = Mock(article="fixture/cinema/1", mode="autonomous")
        checkpoint.read.side_effect = state.get
        checkpoint.save.side_effect = state.__setitem__
        checkpoint.cinema_registry.return_value = registry
        checkpoint.cinema_correction_options.return_value = None
        checkpoint.editorial_replay_state.return_value = (set(), False)
        checkpoint.cinema_evidence.side_effect = lambda plan, registry, check: check(plan, registry)
        synthetic_intro = ("Сначала Арина находит карту, а затем выходит из башни. "
                           "В конце выясняется, что города не существует.")
        article = {"intro": [synthetic_intro], "sections": [
            {"heading": f"Тема {i}", "paragraphs": ["Деталь фильма."]} for i in range(6)]}
        fixed = {**article, "intro": ["Арина выходит из башни, а потом находит карту."]}
        prompts = {}
        evidence = []

        def capture(channel, operation, role, prompt, cap, **kwargs):
            if operation == "editorial_and_image_plan":
                prompts[operation] = prompt
                if retry:
                    return '{"issues":["Порядок событий перепутан"],"claims":[]}'
                raise ReachedAudit(operation)
            if retry and operation == "audit-correction-2":
                return "fixed text"
            if retry and operation == "audit-correction-2-qa":
                prompts[operation] = prompt
                raise ReachedAudit(operation)
            raise AssertionError(f"unexpected operation {operation}")

        def verified(plan, registry, **kwargs):
            result = checked_sources(plan, registry, resolver=lambda *_: identity, **kwargs)
            evidence.append(result)
            return result

        reader = lambda urls, _: [r for r in rows if r["url"] in urls]
        spend = Mock(image_price=Decimal(0))
        spend.chat.side_effect = capture
        resume = {"plan": json.dumps(plan), "draft": "draft", "edited": "edited"}
        with (length_policy("v3"),
              patch.object(two, "review_source_reader", return_value=reader),
              patch.object(two, "film_evidence", side_effect=verified),
              patch.object(two, "registered_stills", return_value=[{"sha256": str(i)} for i in range(7)]),
              patch.object(two, "check_text", side_effect=lambda raw, *_args, **_kw: (
                  fixed if raw == "fixed text" else article, {"issues": []})),
              patch.object(two, "grammar", return_value={"status": "completed", "issues": []}),
              self.assertRaises(ReachedAudit)):
            two.evaluate_channel("cinema", spend, Mock(), {"articles": {}}, None, None, [], ([], []), resume,
                                 checkpoints=checkpoint)
        self.assertEqual(state[two.CINEMA_CONTRACT], two.json_bytes(
            {"schema": f"zen-core/cinema-review-source-v{3 if version is None else version}"}))
        self.assertEqual(len(evidence), 1)
        self.assertIs(evidence[0]["spoilers"], spoilers)
        self.assertEqual(evidence[0]["format"], plan["format"])
        self.assertEqual([r["url"] for r in evidence[0]["records"][1:3]], urls)
        self.assertEqual(spend.chat.call_count, 3 if retry else 1)
        return prompts


    def test_cinema_auditors_receive_verified_spoiler_policy_and_chronology(self):
        for retry in (False, True):
            with self.subTest(retry=retry):
                review = self.cinema_story_audit_prompts(4, spoilers=False, retry=retry)
                retelling = self.cinema_story_audit_prompts(4, spoilers=True, retry=retry)
                self.assertEqual(set(review), set(retelling))
                for operation in review:
                    self.assertIn("Допустимый формат: review.", review[operation])
                    self.assertIn("Спойлеры запрещены", review[operation])
                    self.assertNotIn("Спойлеры разрешены", review[operation])
                    self.assertIn("Допустимый формат: retelling.", retelling[operation])
                    self.assertIn("Спойлеры разрешены", retelling[operation])
                    self.assertNotIn("Спойлеры запрещены", retelling[operation])
                    for prompt in (review[operation], retelling[operation]):
                        self.assertIn("Наличие двух событий в источнике ещё не подтверждает их порядок", prompt)
                        self.assertIn("Не путай порядок показа сцен и хронологию событий", prompt)


    def test_existing_cinema_audits_replay_the_same_terminal_paid_replies(self):
        from contextlib import closing
        from sqlite3 import Row, connect
        from types import SimpleNamespace
        from src.editorial_routerai_receipts import reply_proof
        from src.editorial_zen_core import CoreBlocked
        from src.editorial_zen_executor import MeteredRouter, classify

        # Exact pre-change fingerprints reconstructed by evaluate_channel
        # and the default RouterAI adapter, including model, cap and system.
        fingerprints = {
            "editorial_and_image_plan": "53c03d3df7fd31333b6d3cc100f6861f76878d1d3c275fd77e4a682fe34160b3",
            "audit-correction-2-qa": "7f0f16c34879b5cc7f59d35f7cd2c936e02f2a1fdec47e2c99120a8a8b6d7a0c",
        }
        roles = {"plan": "brain", "draft": "draft", "edit": "edit", "editorial_and_image_plan": "brain",
                 "audit-correction-2": "edit", "audit-correction-2-qa": "brain", "article_visual_review": "brain"}
        fresh = self.cinema_story_audit_prompts(4, spoilers=False, retry=True)
        for version in (1, 2, 3):
            with self.subTest(version=version), closing(connect(":memory:")) as db:
                db.row_factory = Row
                db.execute("CREATE TABLE spend (id, article, stage, reason, slot, actual, main, reserve)")
                db.execute("CREATE TABLE bounded_uncertain_charges (request, evidence_sha, maximum)")
                article = "terminal-cinema/cinema/1"
                answer = {"usage": {"cost": "0.01"}, "choices": [
                    {"finish_reason": "stop", "message": {"content": "synthetic terminal reply"}}]}
                artifacts = {}
                for step, role in roles.items():
                    operation = f"{article}/{step}"
                    model = two.MODELS[role]
                    fingerprint = fingerprints.get(step, "a" * 64)
                    phase, reason, slot = classify(step, role)
                    db.execute("INSERT INTO spend VALUES (?,?,?,?,?,?,?,?)",
                               (operation, article, phase, reason, slot, "0.01", "0.01", "0"))
                    reply = {"fingerprint": fingerprint, "answer": answer}
                    identifier = "rai-synthetic-" + step if version >= 2 else None
                    if identifier:
                        artifacts[f"requests/{step}.generation.json"] = two.json_bytes({
                            "schema": "zen-core/provider-generation-v1", "operation": operation,
                            "model": model, "fingerprint": fingerprint, "generationId": identifier})
                    if version == 3:
                        reply.update(reply_proof(operation, model, fingerprint, answer, identifier))
                    artifacts[f"requests/{step}.json"] = two.json_bytes(reply)
                snapshot = dict(artifacts)
                balance = Mock(side_effect=AssertionError("terminal replay asked for live balance"))
                transport = Mock(side_effect=AssertionError("terminal replay dispatched to provider"))
                session = Mock(next_stage="package", article=article, plan={}, package_requests=frozenset(artifacts),
                               registered_images=dict.fromkeys(range(7), b"synthetic accepted slot"))
                session.read.side_effect = artifacts.get
                ledger = SimpleNamespace(db=db, article_work=lambda _article: ({}, "package"))

                def access(read, *, change=False):
                    self.assertFalse(change, "terminal replay tried to settle or reserve a payment")
                    return read(ledger)

                session.core.access.side_effect = access
                router = MeteredRouter(session, "synthetic", transport=transport, balance=balance, use_seedream=False)
                for spoilers in (False, True):
                    prompts = self.cinema_story_audit_prompts(version, spoilers=spoilers, retry=True)
                    for stage, prompt in prompts.items():
                        self.assertEqual(router.chat("cinema", stage, "brain", prompt, 7500), "synthetic terminal reply")
                for stage, prompt in fresh.items():
                    with self.assertRaisesRegex(CoreBlocked, "paid_checkpoint_input_changed"):
                        router.chat("cinema", stage, "brain", prompt, 7500)
                self.assertEqual(len(router.report["calls"]), 4)
                self.assertTrue(all(call["replayed"] for call in router.report["calls"]))
                session.core.access.assert_called_once()
                session.save.assert_not_called()
                balance.assert_not_called()
                transport.assert_not_called()
                self.assertEqual(artifacts, snapshot)

    def test_fresh_cinema_order_uses_v3_and_v4_requires_an_existing_explicit_pin(self):
        checkpoint = Mock()
        stored = {}
        checkpoint.read.side_effect = stored.get
        checkpoint.save.side_effect = stored.__setitem__

        self.assertEqual(two.pinned_cinema_source_contract(checkpoint), 3)
        self.assertEqual(stored[two.CINEMA_CONTRACT], two.json_bytes({"schema": "zen-core/cinema-review-source-v3"}))
        self.assertEqual(self.cinema_story_audit_prompts(None, spoilers=False, retry=True),
                         self.cinema_story_audit_prompts(3, spoilers=False, retry=True))
        checkpoint.save.reset_mock()
        stored[two.CINEMA_CONTRACT] = two.json_bytes({"schema": "zen-core/cinema-review-source-v4"})
        self.assertEqual(two.pinned_cinema_source_contract(checkpoint), 4)
        checkpoint.save.assert_not_called()

    def test_existing_paid_contract_is_not_changed(self):
        for evidence in (f"requests/{stage}{suffix}" for stage in (
                "plan", "draft", "edit", "editorial_and_image_plan")
                for suffix in (".json", ".generation.json", ".claudy-before.json")):
            with self.subTest(evidence=evidence), length_policy("v2"):
                checkpoint = Mock()
                checkpoint.read.side_effect = {evidence: b"synthetic paid evidence"}.get
                self.assertFalse(two.pinned_title_contract(checkpoint))
                checkpoint.save.assert_not_called()
        with length_policy("v1"):
            checkpoint = Mock()
            self.assertFalse(two.pinned_title_contract(checkpoint))
            checkpoint.read.assert_not_called()
            checkpoint.save.assert_not_called()

    def test_invalid_title_contract_fails_closed(self):
        checkpoint = Mock()
        checkpoint.read.return_value = b"invalid"
        with length_policy("v3"):
            with self.assertRaisesRegex(two.UnsafeToTest, "title_audit_contract_invalid"):
                two.pinned_title_contract(checkpoint)
        checkpoint.save.assert_not_called()

    def test_cinema_source_contract_keeps_paid_plan_replays_unchanged(self):
        state = {}
        checkpoint = Mock()
        checkpoint.read.side_effect = state.get
        checkpoint.save.side_effect = state.__setitem__
        self.assertEqual(two.pinned_cinema_source_contract(checkpoint), 3)
        state["requests/plan.json"] = b"synthetic response"
        self.assertEqual(two.pinned_cinema_source_contract(checkpoint), 3)
        checkpoint.save.assert_called_once()
        state["inputs/cinema-review-source-contract.json"] = two.json_bytes({"schema": "zen-core/cinema-review-source-v2"})
        self.assertEqual(two.pinned_cinema_source_contract(checkpoint), 2)
        state["inputs/cinema-review-source-contract.json"] = two.json_bytes({"schema": "zen-core/cinema-review-source-v1"})
        self.assertEqual(two.pinned_cinema_source_contract(checkpoint), 1)
        del state["inputs/cinema-review-source-contract.json"]
        self.assertFalse(two.pinned_cinema_source_contract(checkpoint))

    def test_pending_plan_never_upgrades_a_legacy_cinema_contract(self):
        for suffix in (".json", ".generation.json", ".claudy-before.json"):
            with self.subTest(suffix=suffix):
                checkpoint = Mock()
                checkpoint.read.side_effect = {"requests/plan" + suffix: b"synthetic"}.get
                self.assertEqual(two.pinned_cinema_source_contract(checkpoint), 0)
                checkpoint.save.assert_not_called()

    def test_paid_review_options_are_required_before_a_plan_can_replay(self):
        manifest = "inputs/cinema-review-options.json"
        film = {"title": "Synthetic fixture", "original_title": "Fixture", "year": 2024, "qid": "Q1"}
        for version in (1, 2, 3):
            for suffix in (".json", ".generation.json", ".claudy-before.json"):
                with self.subTest(version=version, suffix=suffix), length_policy("v3"):
                    state = {"requests/plan" + suffix: b"synthetic",
                             "inputs/title-audit-contract.json": two.json_bytes(
                                 {"schema": "zen-core/title-audit-contract-v1"}),
                             "inputs/cinema-review-source-contract.json": two.json_bytes(
                                 {"schema": f"zen-core/cinema-review-source-v{version}"})}
                    checkpoint = Mock(article="fixture/cinema/1")
                    checkpoint.read.side_effect = state.get
                    checkpoint.save.side_effect = state.__setitem__
                    checkpoint.cinema_registry.return_value = {"Q1": film}
                    spend = Mock(image_price=Decimal(0))
                    spend.chat.side_effect = RuntimeError("plan boundary")

                    def evaluate():
                        two.evaluate_channel("cinema", spend, Mock(), {"articles": {}}, None, None,
                                             [], ([], []), None, checkpoints=checkpoint)

                    with (patch.object(two, "registered_stills", return_value=[{"sha256": str(i)} for i in range(7)]),
                          patch.object(two, "cinema_options_with_headroom") as ranking,
                          patch.object(two, "review_source_urls") as lookup):
                        with self.assertRaisesRegex(two.UnsafeToTest, "cinema_paid_review_options_missing"):
                            evaluate()
                        self.assertNotIn(manifest, state)
                        spend.chat.assert_not_called()
                        state[manifest] = two.json_bytes([{**film, "reviewSources": ["https://example.invalid/pinned"]}])
                        with self.assertRaisesRegex(RuntimeError, "plan boundary"):
                            evaluate()
                        self.assertIn("https://example.invalid/pinned", spend.chat.call_args.args[3])
                        ranking.assert_not_called()
                        lookup.assert_not_called()
                        checkpoint.save.assert_not_called()

    def test_partial_review_improvement_never_trades_away_fact_checks(self):
        self.assertTrue(two.improves_review(["a", "b"], ["f"], ["a"], ["f"]))
        self.assertFalse(two.improves_review(["a", "b"], [], ["a"], ["new fact issue"]))
        self.assertFalse(two.improves_review(["a"], ["f"], ["a"], ["f"]))

    def test_new_unresolved_editorial_issues_never_deferred(self):
        with length_policy("v3"):
            self.assertFalse(two.may_defer_editorial_issues(True, [], ["title mismatch"], 5))
            self.assertFalse(two.may_defer_editorial_issues(True, [], ["title mismatch"], 4))
            self.assertTrue(two.may_defer_editorial_issues(False, [], ["title mismatch"], 5))
            self.assertFalse(two.may_defer_editorial_issues(False, ["unsupported fact"], ["title mismatch"], 5))
        with length_policy("v1"):
            self.assertFalse(two.may_defer_editorial_issues(False, [], ["title mismatch"], 5))

    def test_selected_models_and_caps(self):
        self.assertEqual(two.MODELS, {
            "brain": "qwen/qwen3.6-plus",
            "draft": "anthropic/claude-sonnet-5.5",
            "edit": "deepseek/deepseek-v4-pro-0813",
            "image": "bytedance-seed/seedream-5-0-flash",
        })
        self.assertEqual(set(two.PILOT_CHANNELS), {"legends", "science"})
        self.assertEqual((two.BUDGET, two.DAILY, two.MONTHLY), (70, 300, 9000))

    def test_truncated_reply_uses_one_separately_metered_retry(self):
        spend = two.Spend.__new__(two.Spend)
        spend.report, spend.reasoning = {"calls": []}, {"brain": "high"}
        calls = []

        def request(channel, stage, role, path, payload, bound, **kwargs):
            calls.append((stage, payload["max_tokens"], payload["reasoning"], bound))
            spend.report["calls"].append({"cost_rub": "0.01"})
            return {"choices": [{"finish_reason": "length" if len(calls) == 1 else "stop",
                                 "message": {"content": "Synthetic output"}}]}

        with patch.object(spend, "request", side_effect=request), patch.object(
                spend, "text_bound", side_effect=lambda role, input_tokens, output_tokens: Decimal(output_tokens)):
            self.assertEqual(spend.chat("science", "image-01-attempt-1-retry-check", "brain", "fixture", 200),
                             "Synthetic output")
        self.assertEqual(calls, [
            ("image-01-attempt-1-retry-check", 200, {"enabled": False}, Decimal(200)),
            ("image-01-attempt-1-retry-check-length-retry", 712, {"enabled": False}, Decimal(712)),
        ])

    def test_archived_nps_photos_require_the_article_source_and_pinned_bytes(self):
        checkpoint = Mock()
        checkpoint.read.return_value = None
        scenes = [{"kind": "photo", "subject": "Synthetic mineral column"}]
        source = [{"url": two.CAVE_SOURCE, "status": "accessible"}]
        raw = b"synthetic photo"
        assets = {("column",): ("https://www.nps.gov/fixture.jpg", "Synthetic NPS credit", two.digest(raw))}
        with patch.object(two, "NPS_ARCHIVED_PHOTOS", assets), patch.object(two, "request") as fetch:
            self.assertEqual(two.archived_nps_photos(checkpoint, scenes, [0], [], []), ({}, {}))
            fetch.assert_not_called()
            fetch.return_value = b"changed photo"
            self.assertEqual(two.archived_nps_photos(checkpoint, scenes, [0], source, []), ({}, {}))
            fetch.return_value = raw
            repairs, images = two.archived_nps_photos(checkpoint, scenes, [0], source, [])
            self.assertEqual(repairs, {0: scenes[0]})
            self.assertEqual(images[0][0], raw)
            self.assertEqual(images[0][1]["rights_status"], "license_metadata_verified")

    def test_archived_nps_detail_requires_the_approved_macro_subject(self):
        from src.editorial_zen_executor import classify

        for review in ("qas", "scene-review"):
            self.assertEqual(classify(f"image-02-nps-detail-recovery-attempt-1-{review}", "brain"),
                             ("images", "required_check", None))
        checkpoint = Mock()
        checkpoint.read.return_value = None
        source = [{"url": two.CAVE_SOURCE, "status": "accessible"}]
        raw = b"synthetic photo"
        terms = ("macro", "calcite", "stalactite")
        assets = {terms: ("https://npgallery.nps.gov/fixture.jpg", "Synthetic NPS credit", two.digest(raw))}
        scenes = [{"kind": "photo", "subject": "Synthetic cave column with stalactite"},
                  {"kind": "photo", "subject": "Synthetic macro of a calcite stalactite"}]
        with patch.object(two, "NPS_DETAIL_PHOTOS", assets), patch.object(two, "request", return_value=raw):
            repairs, images = two.archived_nps_photos(checkpoint, scenes, [0, 1], source, [], detailed=True)
        self.assertEqual(repairs, {1: scenes[1]})
        self.assertEqual(images[1][1]["source_page"], two.NPS_DETAIL_PAGE)

    def test_science_source_editor_reuses_frozen_verified_asset_and_requires_literal_anchor(self):
        from src.editorial_zen_executor import classify

        self.assertEqual(classify(two.SCIENCE_SOURCE_EDITOR, "brain"), ("images", "required_check", None))
        self.assertEqual(classify(two.SCIENCE_SOURCE_EDITOR_FINAL, "brain"), ("images", "required_check", None))
        for review in ("qas", "scene-review"):
            self.assertEqual(classify(f"image-00-{two.SCIENCE_SOURCE_REVIEW}-attempt-1-{review}", "brain"),
                             ("images", "required_check", None))
            self.assertEqual(classify(f"image-00-{two.SCIENCE_SOURCE_REVIEW_FINAL}-attempt-1-{review}", "brain"),
                             ("images", "required_check", None))
        raw = b"synthetic diagram"
        sha = two.digest(raw)
        meta = {"kind": "diagram", "sha256": sha, "title": "Synthetic scheme"}
        frozen = {"candidates": [{"slot": 0, "text": "Synthetic literal anchor.", "asset": meta}],
                  "pictures": ["synthetic preview"]}
        stored = {f"inputs/{two.SCIENCE_SOURCE_EDITOR}.json": two.json_bytes(frozen),
                  f"inputs/science-source-asset-{sha}.bin": raw}
        spend, checkpoint = Mock(), Mock()
        checkpoint.read.side_effect = stored.get
        row = {"slot": 0, "subject": "Synthetic object", "brief": "Synthetic application",
               "anchor": "different anchor"}
        spend.chat.side_effect = lambda *args, **kwargs: two.json_bytes({"images": [row]}).decode()
        with patch.object(two, "request") as fetch:
            self.assertEqual(two.science_source_asset_edit(spend, checkpoint, {}, [], [0], [], [], 0), ({}, {}))
            row["anchor"] = "Synthetic literal anchor"
            repairs, assets = two.science_source_asset_edit(spend, checkpoint, {}, [], [0], [], [], 0)
            fetch.assert_not_called()
        self.assertEqual(spend.chat.call_args.kwargs["pictures"], ("synthetic preview",))
        self.assertEqual(repairs[0]["kind"], "diagram")
        self.assertEqual(assets[0][0], raw)
        self.assertEqual(assets[0][1]["rights_status"], "license_metadata_verified")

        frozen["candidates"][0]["slot"] = 6
        stored[f"inputs/{two.SCIENCE_SOURCE_EDITOR}.json"] = two.json_bytes(frozen)
        repairs, _ = two.science_source_asset_edit(spend, checkpoint, {}, [], [6], [], [], 0)
        self.assertEqual(set(repairs), {6})
        frozen["candidates"].append({**frozen["candidates"][0], "slot": 5})
        stored[f"inputs/{two.SCIENCE_SOURCE_EDITOR}.json"] = two.json_bytes(frozen)
        self.assertEqual(two.science_source_asset_edit(spend, checkpoint, {}, [], [5, 6], [], [], 0), ({}, {}))


    def test_only_a_complete_unmodified_photo_plan_can_skip_discovery_after_images(self):
        state = {}
        checkpoint = Mock(registered_images=dict.fromkeys(range(7), "registered"))
        checkpoint.read.side_effect = state.get
        for stage in ("plan", "visual_plan", "images", "qa", "package"):
            checkpoint.next_stage = stage
            self.assertEqual(two.completed_science_photos("science", checkpoint, 7), stage in ("qa", "package"))
            self.assertFalse(two.completed_science_photos("legends", checkpoint, 7))
        for key in ("science/qwen-visual-plan-correction.json", "inputs/science-plan-photo-recovery.json",
                    "requests/image-plan-correction.json", "requests/image-plan-correction-length-retry.generation.json",
                    "requests/image-plan-correction.claudy-before.json", "requests/science-plan-photo-recovery.json"):
            with self.subTest(key=key):
                state[key] = b"existing"
                self.assertFalse(two.completed_science_photos("science", checkpoint, 7))
                state.clear()
        for slots in (range(6), range(1, 8), range(8)):
            checkpoint.registered_images = dict.fromkeys(slots, "registered")
            self.assertFalse(two.completed_science_photos("science", checkpoint, 7))

    def test_science_brief_names_only_renderable_diagrams_and_allows_photos_alone(self):
        names = sorted(two.TEMPLATES)
        row = {"url": two.CAVE_SOURCE, "status": "accessible", "text": "No matching terms."}
        for records in ([], [row], [{**row, "url": "https://www.usgs.gov/example",
                                     "text": "stalactites stalagmites columns"}]):
            with self.subTest(records=records):
                prompt = two.science_visual_rule(records, True, names)
                self.assertIn("только kind photo с query", prompt)
                for text in ("Используй оба вида", "diagram", "illustration", *names):
                    self.assertNotIn(text, prompt)
                mixed = two.science_visual_rule(records, False, names)
                self.assertIn("kind illustration", mixed)
                self.assertNotIn("diagram", mixed)
                self.assertNotIn("все три вида", mixed)
        records = [{**row, "text": "Water table, zone of saturation, zone of aeration."}]
        prompt = two.science_visual_rule(records, True, names)
        self.assertIn("kind photo", prompt)
        self.assertIn("kind diagram", prompt)
        self.assertNotIn("kind illustration", prompt)
        self.assertEqual([name for name in names if name in prompt], ["cave-groundwater-zones"])
        self.assertNotIn("cave-groundwater-zones", two.science_visual_rule(records, True, []))

    def test_science_brief_is_pinned_before_dispatch_without_backfilling_prior_requests(self):
        key = "inputs/science-visual-templates-v1.json"
        state = {}
        checkpoint = Mock()
        checkpoint.read.side_effect = state.get
        checkpoint.save.side_effect = state.__setitem__
        for version in ("v1", "v2"):
            with length_policy(version):
                self.assertIsNone(two.pinned_science_templates(checkpoint))
        with length_policy("v3"):
            for suffix in (".json", ".generation.json", ".claudy-before.json", ".claudy-after.json",
                           ".claudy-settlement.json", "-length-retry.json"):
                for stage in ("plan", "draft", "edit", "editorial_and_image_plan"):
                    state.clear()
                    state[f"requests/{stage}{suffix}"] = b"old"
                    self.assertIsNone(two.pinned_science_templates(checkpoint))
            checkpoint.save.assert_not_called()
            state.clear()
            names = two.pinned_science_templates(checkpoint)
            self.assertEqual(names, sorted(two.TEMPLATES))
            state["requests/plan.json"] = b"paid"
            with patch.dict(two.TEMPLATES, {"future-template": Mock()}):
                self.assertEqual(two.pinned_science_templates(checkpoint), names)
            for raw in (b"{}", b"broken", b'{"templates": null}',
                        two.json_bytes({"templates": ["unknown"]}), two.json_bytes({"templates": names * 2})):
                state[key] = raw
                with self.assertRaisesRegex(two.UnsafeToTest, "science_visual_templates_invalid"):
                    two.pinned_science_templates(checkpoint)
            checkpoint.save.assert_called_once()

    def test_science_diagram_choices_follow_checked_records_not_headline(self):
        from src.editorial_routerai_diagrams import TEMPLATES
        urls = [two.CAVE_SOURCE] + [f"https://www.usgs.gov/example-{i}" for i in range(4)]
        topic = {"title": "Synthetic caves", "angle": "Caves", "sources": [*urls, two.ASTEROID_SOURCE]}
        other = {"title": "Synthetic sky", "angle": "Sky", "sources": [two.ASTEROID_SOURCE]}
        rows = [{"url": url, "status": "accessible", "text": "stalactites stalagmites columns"}
                for url in urls]
        article = {"intro": ["Body"], "sections": [{"heading": "Section", "paragraphs": ["Body"]}] * 6}
        expected = sorted(key for key, entry in TEMPLATES.items() if entry.source == two.CAVE_SOURCE)
        self.assertIn("cave-formations", expected)
        for headline in (topic["title"], other["title"], "An independent headline"):
            with self.subTest(headline=headline), length_policy("v3"):
                checkpoint = Mock(article="fixture/science/1")
                checkpoint.read.return_value = None
                checkpoint.source_records.return_value = rows
                plan = {"title": headline, "source_topic": topic["title"], "assignment": "Synthetic plan"}
                resume = {"plan": json.dumps(plan), "draft": "draft", "edited": "edited"}
                spend = Mock(image_price=Decimal(0))
                spend.chat.side_effect = RuntimeError("visual plan boundary")
                with (patch.object(two, "check_text", return_value=(article, {"issues": []})),
                      patch.object(two, "grammar", return_value={"status": "completed", "issues": []}),
                      self.assertRaisesRegex(RuntimeError, "visual plan boundary")):
                    two.evaluate_channel("science", spend, Mock(), {"articles": {}}, None, None,
                                         [topic, other], ([], []), resume, checkpoints=checkpoint)
                self.assertEqual(checkpoint.source_records.call_args.args[0], topic["sources"])
                spend.chat.assert_called_once()
                self.assertEqual(spend.chat.call_args.args[1], "editorial_and_image_plan")
                self.assertIn("diagram с template из списка: " + ", ".join(expected) + ".",
                              spend.chat.call_args.args[3])

    def test_failed_diagram_plan_can_use_the_existing_source_backed_brief(self):
        stored = {"inputs/archived-photo-repair.json": two.json_bytes([{"slot": 0}])}
        checkpoint = Mock()
        checkpoint.read.side_effect = stored.get
        checkpoint.save.side_effect = stored.__setitem__
        old = {"kind": "diagram", "template": "cave-formations", "subject": "Synthetic morphology",
               "brief": "Synthetic classification chart"}
        records = [{"url": two.CAVE_SOURCE, "status": "accessible", "text": "stalactites stalagmites columns"}]
        self.assertEqual(two.recover_archived_diagram_briefs(checkpoint, [old], []), {})
        result = two.recover_archived_diagram_briefs(checkpoint, [old], records)
        self.assertEqual(result[0]["template"], "cave-speleothem-types")
        self.assertEqual(old["template"], "cave-formations")
        self.assertEqual(two.recover_archived_diagram_briefs(checkpoint, [old], records), result)

    def test_archived_diagram_repair_accepts_unique_titles_and_keeps_literal_case(self):
        article = {"intro": ["Synthetic anchor for the cover."], "sections": []}
        scenes = [{"kind": "photo"}]
        spend, checkpoint = Mock(), Mock()
        checkpoint.read.return_value = None
        row = {"slot": 0, "template": "Kinetic deflection · before and after",
               "subject": "Synthetic subject", "brief": "Synthetic explanatory diagram",
               "anchor": "synthetic anchor"}
        records = [{"url": two.ASTEROID_SOURCE, "status": "accessible", "text": "dart dimorphos deflect"}]
        spend.chat.return_value = two.json_bytes({"images": [row]}).decode()
        result = two.archived_diagram_repair(spend, checkpoint, article, scenes, {0: {}}, records, 0)
        self.assertEqual(result[0]["template"], "asteroid-kinetic-deflection")
        self.assertEqual(result[0]["anchor"], "Synthetic anchor")

    def test_seedream_assignment_will_not_recheck_the_same_pixels_for_the_same_slot(self):
        from src.editorial_zen_executor import classify, MODELS

        image = b"synthetic pixels"
        candidate = {"sha": two.digest(image), "path": "legends/attempts/synthetic", "slots": [1]}
        stored = {"context": [{"slot": 0, "text": "Synthetic intro anchor."}],
                  "candidates": [candidate], "pictures": []}
        checkpoint, spend = Mock(), Mock()
        checkpoint.read.side_effect = lambda _: two.json_bytes(stored)
        metadata = {"kind": "illustration", "model": MODELS["image"], "ai_generated": True}
        checkpoint.read_attempt_asset.return_value = (image, metadata)
        reply = {"images": [{"slot": 0, "candidate": 0, "subject": "Synthetic scene",
                             "brief": "Synthetic scene description", "anchor": "Synthetic intro anchor"}]}
        spend.chat.return_value = two.json_bytes(reply).decode()
        result, assets = two.assign_saved_seedream(spend, checkpoint, {}, "Synthetic title",
                                                   [{"kind": "illustration"}], {0: {}}, [], 0)
        self.assertEqual(set(result), {0})
        self.assertEqual(assets, {0: (image, metadata)})
        self.assertEqual(classify("image-00-seedream-assignment-attempt-1-qas", "brain"),
                         ("images", "required_check", None))
        candidate["slots"] = [0]
        with self.assertRaisesRegex(two.UnsafeToTest, "image_semantic_review_rejected"):
            two.assign_saved_seedream(spend, checkpoint, {}, "Synthetic title",
                                      [{"kind": "illustration"}], {0: {}}, [], 0)

    def test_seedream_assignment_skips_low_contrast_before_freezing_the_gallery(self):
        low_contrast, distinct = b"synthetic low contrast image", b"synthetic distinct image"
        stored = {}
        checkpoint, spend = Mock(), Mock()
        checkpoint.read.side_effect = stored.get
        checkpoint.save.side_effect = stored.__setitem__
        bad = "legends/attempts/image-00-seedream-recovery-attempt-1"
        good = "legends/attempts/image-01-seedream-recovery-attempt-1"
        metadata = {"kind": "illustration", "model": two.MODELS["image"], "ai_generated": True}
        artifacts = {bad + ".jpeg": (low_contrast, metadata), good + ".jpeg": (distinct, metadata)}
        checkpoint.read_attempt_asset.side_effect = lambda name, _: artifacts.get(name)
        article = {"intro": ["Synthetic cover anchor."], "sections": []}
        reply = {"images": [{"slot": 0, "candidate": 0, "subject": "Synthetic scene",
                             "brief": "Synthetic scene description", "anchor": "Synthetic cover anchor"}]}
        spend.chat.return_value = two.json_bytes(reply).decode()
        with (patch.object(two, "decode_candidate", side_effect=[ValueError("image_low_contrast"), (distinct, 25)]),
              patch.object(two, "thumbnail", return_value="synthetic thumbnail"),
              patch.object(two, "contact_sheet", return_value="synthetic contact sheet")):
            _, assets = two.assign_saved_seedream(spend, checkpoint, article, "Synthetic title",
                                                 [{"kind": "illustration"}] * 2, {0: {}}, [], 0)
        gallery = two.json.loads(stored["inputs/legends-seedream-assignment.json"])
        self.assertEqual(gallery["candidates"], [{"sha": two.digest(distinct), "path": good, "slots": [1]}])
        self.assertEqual(assets, {0: (distinct, metadata)})

    def test_seedream_editor_round_reuses_pinned_inputs_and_declines_the_old_prompt(self):
        from src.editorial_zen_executor import classify

        self.assertEqual(classify(two.SEEDREAM_EDITOR_PLAN, "edit"), ("images", "required_check", None))
        stage = f"image-00-{two.SEEDREAM_EDITOR_ROUND}-attempt-1"
        self.assertEqual(classify(stage, "image"), ("images", "image_correction", 0))
        self.assertEqual(classify(stage + "-qas", "brain"), ("images", "required_check", None))
        checkpoint, spend = Mock(), Mock()
        scene = {"kind": "illustration", "brief": "Synthetic original brief"}
        visual = "Synthetic style"
        context = [{"slot": 0, "scene": scene, "text": "Synthetic passage.",
                    "past_prompts": [two.illustration_prompt(scene["brief"], visual)], "findings": []}]
        checkpoint.read.return_value = two.json_bytes(context)
        row = {"slot": 0, "subject": "Synthetic object", "brief": scene["brief"], "anchor": "Synthetic passage"}
        spend.chat.side_effect = lambda *a, **k: two.json_bytes({"images": [row]}).decode()
        self.assertEqual(two.seedream_editor_repairs(spend, checkpoint, {}, visual, [], [0], 0), {})
        row["brief"] = "Synthetic revised brief"
        self.assertEqual(two.seedream_editor_repairs(spend, checkpoint, {}, visual, [], [0], 0)[0]["brief"],
                         row["brief"])
        checkpoint.save.assert_not_called()

    def test_archived_diagram_repair_requires_a_verified_source_and_exact_slot_anchor(self):
        article = {"intro": ["Synthetic anchor for the cover."], "sections": []}
        scenes = [{"kind": "photo"}]
        spend, checkpoint = Mock(), Mock()
        checkpoint.read.return_value = None
        row = {"slot": 0, "template": "cave-speleothem-types", "subject": "Synthetic subject",
               "brief": "Synthetic explanatory diagram", "anchor": "Synthetic anchor"}
        self.assertEqual(two.archived_diagram_repair(spend, checkpoint, article, scenes, {0: {}}, [], 0), {})
        spend.chat.assert_not_called()
        records = [{"url": two.CAVE_SOURCE, "status": "accessible", "text": "stalactites stalagmites columns"}]
        spend.chat.return_value = two.json_bytes({"images": [row]}).decode()
        result = two.archived_diagram_repair(spend, checkpoint, article, scenes, {0: {}}, records, 0)
        self.assertEqual(result[0]["template"], row["template"])
        spend.chat.return_value = two.json_bytes({"images": [{**row, "template": "asteroid-observations"}]}).decode()
        with self.assertRaisesRegex(two.UnsafeToTest, "science_image_repair_plan_invalid"):
            two.archived_diagram_repair(spend, checkpoint, article, scenes, {0: {}}, records, 0)

    def test_archived_photo_repair_requires_exact_anchor_and_preserves_old_scene(self):
        article = {"intro": ["Synthetic cover anchor."],
                   "sections": [{"paragraphs": ["Synthetic section anchor."]}]}
        scenes = [{"kind": "illustration", "subject": "Original cover"},
                  {"kind": "illustration", "subject": "Original section"}]
        spend, checkpoint = Mock(), Mock()
        checkpoint.read.return_value = None
        row = {"slot": 1, "subject": "Fixture object", "brief": "An ordinary documented prop",
               "kind": "photo", "anchor": "Synthetic section anchor", "query": "ordinary test prop"}
        failures = {1: {"stage": "legends/image-01-attempt-3", "reason": "image_semantic_review_rejected"}}
        with length_policy("v1"):
            spend.chat.return_value = two.json_bytes({"images": [row]}).decode()
            result = two.science_image_repair(spend, checkpoint, article, "Fixture style", scenes, failures,
                                              Decimal(0), archived_channel="legends")
            self.assertEqual(set(result), {1})
            self.assertEqual(scenes[1]["kind"], "illustration")
            self.assertEqual(spend.chat.call_args.args[:2], ("legends", "archived-photo-repair"))
            spend.chat.return_value = two.json_bytes({"images": [{**row, "anchor": "Not in the article"}]}).decode()
            with self.assertRaisesRegex(two.UnsafeToTest, "image_plan_anchor_outside_section"):
                two.science_image_repair(spend, checkpoint, article, "Fixture style", scenes, failures,
                                         Decimal(0), archived_channel="legends")

    def test_science_source_repair_pins_only_failed_slots_and_preserves_plan(self):
        article = {"intro": ["Synthetic cover anchor."],
                   "sections": [{"paragraphs": ["Synthetic section anchor."]}]}
        scenes = [
            {"kind": "diagram", "subject": "Fixture cover", "brief": "Old cover scene",
             "anchor": "Synthetic cover", "template": "unused"},
            {"kind": "photo", "subject": "Fixture section", "brief": "Keep this photo",
             "anchor": "Synthetic section", "query": "synthetic subject"},
        ]
        changes = [{"slot": 0, "kind": "photo", "subject": "New fixture cover",
                    "brief": "Use a different photo", "anchor": "Synthetic cover", "query": "test repair"}]
        spend = Mock()
        spend.chat.return_value = two.json_bytes({"images": changes}).decode()
        saved = {}
        checkpoint = Mock()
        checkpoint.read.side_effect = saved.get
        checkpoint.save.side_effect = saved.__setitem__
        with length_policy("v2"):
            first = two.science_image_repair(spend, checkpoint, article, "Example style", scenes, {
                0: {"stage": "science/image-00-attempt-1", "reason": "image_semantic_review_rejected"},
            }, Decimal(0))
            second = two.science_image_repair(spend, checkpoint, article, "Example style", scenes,
                                              {}, Decimal(0))
        self.assertEqual(first, second)
        self.assertEqual(set(first), {0})
        self.assertEqual(first[0]["query"], "test repair")
        self.assertEqual(scenes[0]["kind"], "diagram")
        self.assertEqual(spend.chat.call_args_list[0], spend.chat.call_args_list[1])
        checkpoint.save.assert_called_once()
        self.assertNotIn("Keep this photo", spend.chat.call_args.args[3])
        with length_policy("v2"):
            cover = two.science_image_repair(spend, checkpoint, article, "Example style", scenes, {
                0: {"stage": "science/image-00-repair-attempt-1", "reason": "image_semantic_review_rejected"},
            }, Decimal(0), title="Synthetic target object")
        self.assertEqual(cover, first)
        self.assertEqual(spend.chat.call_args.args[1], "science-cover-repair")
        self.assertIn("Synthetic target object", spend.chat.call_args.args[3])
        with length_policy("v2"):
            photo = two.science_image_repair(spend, checkpoint, article, "Example style",
                                             [{**scenes[0], "kind": "photo", "query": "unfindable subject"},
                                              scenes[1]], {
                0: {"stage": "science/science-plan-photo-recovery", "reason": "image_plan_photo_unavailable"},
            }, Decimal(0), plan_recovery=True)
        self.assertEqual(photo, first)
        self.assertEqual(spend.chat.call_args.args[1], "science-plan-photo-recovery")
        self.assertIn("inputs/science-plan-photo-recovery.json", saved)

    def test_science_repair_missing_preserved_slot_blocks_before_paid_calls(self):
        from pathlib import Path
        spend, save, checkpoint = Mock(), Mock(), Mock()
        checkpoint.image.return_value = None
        report = {}
        scenes = [{"kind": "photo"}, {"kind": "photo"}]
        with self.assertRaisesRegex(two.UnsafeToTest, "image_repair_accepted_checkpoint_missing"):
            two.illustrate(spend, save, report, "science", {}, "Fixture", "", scenes,
                           Mock(), Path("."), 0, [], checkpoints=checkpoint,
                           repairs={0: scenes[0]})
        self.assertEqual(report["image_attempt_failures"][1]["reason"],
                         "image_repair_accepted_checkpoint_missing")
        self.assertEqual(spend.mock_calls, [])
        save.assert_not_called()

    def test_finish_filter_and_second_truncation_stop_with_distinct_reasons(self):
        for reason, expected, attempts in (("length", "routerai_length_retry_exhausted", 2),
                                           ("content_filter", "routerai_response_content_filtered", 1),
                                           ("tool_calls", "routerai_unexpected_tool_calls", 1),
                                           (None, "routerai_unknown_finish_reason", 1)):
            with self.subTest(reason=reason):
                spend = two.Spend.__new__(two.Spend)
                spend.report, spend.reasoning = {"calls": []}, {"brain": "low"}

                def request(*args, **kwargs):
                    spend.report["calls"].append({})
                    return {"choices": [{"finish_reason": reason, "message": {"content": "Fixture"}}]}

                with patch.object(spend, "request", side_effect=request) as transport, patch.object(
                        spend, "text_bound", return_value=Decimal(1)):
                    with self.assertRaisesRegex(two.UnsafeToTest, expected):
                        spend.chat("science", "plan", "brain", "fixture", 1200)
                    self.assertEqual(transport.call_count, attempts)

    def test_private_storage_failure_prevents_spend(self):
        with patch.object(two, "Spend") as spend:
            with self.assertRaisesRegex(two.UnsafeToTest, "private_storage_secret_missing"):
                two.evaluate("routerai-validation/123", "", "synthetic", {})
            spend.assert_not_called()

    def test_private_repo_visibility_checked_before_writing(self):
        with patch.object(two, "urlopen") as transport, patch.object(
                two.json, "load", return_value={"full_name": two.PRIVATE_REPO, "visibility": "public"}):
            with self.assertRaisesRegex(two.UnsafeToTest, "visibility_unverified"):
                two.github_private("routerai-validation/123", "synthetic", "test.json", b"fixture")
            self.assertEqual(transport.call_count, 1)
            self.assertEqual(transport.call_args.args[0].get_method(), "GET")

    def test_budget_blocks_payment_when_reserve_would_be_breached(self):
        report = {"calls": []}
        spend = two.Spend.__new__(two.Spend)
        spend.token, spend.report = "synthetic", report
        spend.initial, spend.total = Decimal(100), Decimal(60)
        with patch.object(two, "credits", return_value=Decimal(40)), patch.object(two, "call") as api:
            with self.assertRaisesRegex(two.UnsafeToTest, "next_stage_forecast"):
                spend.request("science", "image", "image", "/images", {}, Decimal(3), reserve=Decimal(8))
            api.assert_not_called()
            self.assertEqual(report["calls"], [])

    def test_usage_budget_stops_when_balance_has_not_updated(self):
        report = {"calls": []}
        spend = two.Spend.__new__(two.Spend)
        spend.token, spend.report = "synthetic", report
        spend.initial, spend.total = Decimal(100), Decimal(68)
        with patch.object(two, "credits", return_value=Decimal(100)), patch.object(
                two, "call", return_value={"usage": {"cost": 3}, "data": [{}]}):
            with self.assertRaisesRegex(two.UnsafeToTest, "actual_spend_outside_estimate"):
                spend.request("science", "image", "image", "/images", {}, Decimal(2))
        self.assertEqual(report["calls"][0]["cost_rub"], "3")
        self.assertEqual(report["calls"][0]["images"], 1)

    def test_paid_bytes_survive_a_post_request_budget_stop(self):
        spend = two.Spend.__new__(two.Spend)
        spend.token, spend.report = "synthetic", {"calls": []}
        spend.initial, spend.total = Decimal(100), Decimal(69)
        save = []
        answer = {"usage": {"cost": "1.05"},
                  "data": [{"b64_json": base64.b64encode(b"paid bytes").decode()}]}
        with patch.object(two, "credits", side_effect=[Decimal(31), Decimal("29.95")]), patch.object(
                two, "call", return_value=answer):
            with self.assertRaisesRegex(two.UnsafeToTest, "actual_spend_outside_estimate"):
                spend.request("science", "image", "image", "/images", {}, Decimal(1),
                              retain_image=save.append)
        self.assertEqual(save, [b"paid bytes"])
        self.assertTrue(spend.report["calls"][0]["image_retained"])
        self.assertEqual(spend.total, Decimal("70.05"))

    def test_exact_tariff_accepts_balance_rounding_noise(self):
        spend = two.Spend.__new__(two.Spend)
        spend.token, spend.report = "synthetic", {"calls": []}
        spend.initial, spend.total = Decimal(100), Decimal(0)
        with patch.object(two, "credits", side_effect=[Decimal(100), Decimal("98.07771807999999")]), patch.object(
                two, "call", return_value={"usage": {"cost": "1.92228192"}, "data": [{}]}):
            spend.request("science", "image", "image", "/images", {}, Decimal("1.92228192"))
        self.assertEqual(spend.total, Decimal("1.92228192"))

    def test_scene_anchor_must_be_from_the_assigned_section(self):
        rows = [{"subject": "Subject", "brief": "Cover scene", "anchor": "Short intro"},
                {"subject": "Subject", "brief": "Section scene", "anchor": "Other section"}]
        with self.assertRaisesRegex(two.UnsafeToTest, "image_plan_anchor_outside_section"):
            two.plan_images({"style": "Style", "images": rows}, [{"paragraphs": ["Actual section"]}])

    def test_private_preview_keeps_missing_slots_visible(self):
        article = {"intro": ["Вступление."],
                   "sections": [{"heading": "Раздел", "paragraphs": ["Текст."]}]}
        preview = two.render(article, "Заголовок", None, {}, [], private_preview=True)
        self.assertEqual(preview.count("Иллюстрация ожидает"), 2)
        self.assertIn("выпуск не согласован", preview)

    def test_visual_approval_requires_evidence_and_preserves_hard_failures(self):
        approved = {"passed": True, "issues": [], "evidence": "A visible detail"}
        self.assertTrue(two.visual_passes(approved, [], has_pixels=True))
        self.assertFalse(two.visual_passes(approved, ["image_duplicate"], has_pixels=True))
        self.assertFalse(two.visual_passes(approved, [], has_pixels=False))
        self.assertFalse(two.visual_passes({**approved, "evidence": ""}, [], has_pixels=True))

    def test_layout_places_illustrations_after_headings(self):
        sections = [{"heading": f"Блок {i}", "paragraphs": [f"Строка {i}."]} for i in range(6)]
        article = {"intro": ["Вступление."], "sections": sections}
        rows = [{"section": max(1, i), "file": f"image-{i}.jpg", "sha256": str(i),
                 "cover_score": int(i == 0)} for i in range(7)]
        cover, pictures = two.arrange(article, rows)
        output = two.render(article, "Заголовок", cover, pictures, [])
        self.assertLess(output.index("image-0.jpg"), output.index("Вступление."))
        for i in range(6):
            self.assertIn(f"**Блок {i}**\n![ИИ-иллюстрация](images/image-{i + 1}.jpg)", output)



    def test_conflicting_brief_or_compatibility_never_starts_another_image(self):
        import tempfile
        from pathlib import Path
        from src.editorial_zen_core import CoreBlocked

        article = {"intro": ["A synthetic introduction."]}
        scene = {"kind": "illustration", "brief": "An open door", "subject": "Door"}
        for conflict in ("correction", "retry-check", "revised-brief", "revised-brief-check"):
            with self.subTest(conflict=conflict), tempfile.TemporaryDirectory() as directory, length_policy("v3"):
                replies = {"qas": '{"passed":false,"issues":["blur"],"evidence":"unreadable"}',
                           "correction": '{"fix":"A clear open door"}',
                           "retry-check": '{"compatible":false}',
                           "revised-brief": '{"fix":"A clear open door in the hall"}'}
                replies[conflict] = ('{"compatible":false,"compatible":true}' if conflict.endswith("check")
                                     else '{"fix":"Another room","fix":"A door in the hall"}')
                spend, checkpoints = Mock(image_price=Decimal("0.01"), models=two.MODELS, last_call={}), Mock()
                spend.chat.side_effect = lambda _, stage, *a, **kw: replies[stage.split("-attempt-1-")[1]]
                spend.generate.side_effect = lambda *args: args[-1](b"fixture")
                checkpoints.image.return_value = None
                checkpoints.closed_without_response.return_value = False
                index = Mock()
                index.save.side_effect = OSError("fixture")
                with self.assertRaisesRegex(CoreBlocked, "image_decision_ambiguous"):
                    two.illustrate(spend, Mock(), {}, "legends", article, "Title", "Style", [scene], index,
                                   Path(directory), 0, [], checkpoints=checkpoints)
                self.assertEqual(spend.chat.call_args.args[1], "image-00-attempt-1-" + conflict)
                spend.generate.assert_called_once()
                checkpoints.accept_image.assert_not_called()

    def test_retry_clears_local_state_so_a_good_frame_can_pass(self):
        import tempfile
        from pathlib import Path
        state = {"decode": 0}
        def decode(raw):
            state["decode"] += 1
            if state["decode"] == 1:
                raise OSError("first frame is unreadable")
            return "image", None
        class Spend:
            image_price = Decimal("0.01")
            def generate(self, channel, stage, prompt, reserve, retain):
                retain(b"frame")
            def chat(self, channel, stage, role, prompt, cap, pictures=(), reserve=0):
                if stage.endswith("-qas"):
                    return '{"passed": true, "issues": [], "evidence": "Visible scene"}'
                if stage.endswith("-correction"):
                    return '{"fix": "Тот же герой у окна в том же помещении"}'
                if stage.endswith("-retry-check"):
                    return '{"compatible": true}'
                raise AssertionError(stage)
        class Index:
            def save(self, raw, metadata, scene, title, target, *, require_scene_score=False, inspect_pixels):
                inspect_pixels(two.decode_candidate(raw)[0])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
                return {"file": target.name, "sha256": "a" * 64, "original_sha256": "a" * 64,
                        "perceptual_hash": "0" * 16, "image_embedding": [0.0],
                        "scene_similarity": 0.5, "topic_similarity": 0.5,
                        "scene_score_flags": [], "cover_score": 1}
        scene = {"kind": "illustration", "brief": "Герой у окна", "subject": "герой у окна"}
        article = {"intro": ["Вступление."],
                   "sections": [{"heading": "Раздел", "paragraphs": ["Текст."]}]}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(two, "decode_candidate", side_effect=decode), \
                patch.object(two, "thumbnail", return_value="preview"), \
                patch.object(two, "describe_pixels", return_value="кадр у окна"), \
                patch.object(two, "compare_pixels", return_value=([0.5, 0.1], [0.0])):
            rows, _, failed = two.illustrate(Spend(), lambda name, data: None, {}, "cinema",
                                             article, "Заголовок", "стиль", [scene], Index(),
                                             Path(directory), 0, [])
        self.assertEqual(failed, [])
        self.assertEqual([row["file"] for row in rows], ["image-00.jpg"])
        self.assertEqual(state["decode"], 2)


if __name__ == "__main__":
    unittest.main()


class CinemaPlanFixtureTest(unittest.TestCase):
    def test_cinema_recovery_keeps_the_movie_and_requires_anchors_for_missing_slots(self):
        film = {"original_title": "Synthetic Film", "year": 2001}
        scene = {"kind": "photo", "subject": "Film logo", "section": 1}
        scenes = [scene, {"kind": "photo", "subject": "Keep this slot", "section": 1}, scene]
        spend = Mock()
        result = {"subject": "A character opens a door", "brief": "A verified scene",
                  "anchor": "a character opens a door"}
        second = {"subject": "A coat on a chair", "brief": "Another verified scene", "anchor": "a coat on a chair"}
        spend.chat.return_value = two.json_bytes({"images": [{**result, "slot": 0}, {**second, "slot": 2}]}).decode()
        article = {"intro": ["In the opening, a character opens a door."],
                   "sections": [{"paragraphs": ["Keep this section"]}, {"paragraphs": ["There is a coat on a chair."]}]}
        failures = {slot: {"reason": "image_semantic_review_rejected",
                           "stage": f"cinema/image-{slot:02d}-attempt-5"} for slot in (0, 2)}
        saved = {}
        checkpoint = Mock()
        checkpoint.read.side_effect = saved.get
        checkpoint.save.side_effect = saved.__setitem__
        fixed = two.cinema_image_repair(spend, checkpoint, article, "Synthetic title", film,
                                       scenes, failures, Decimal(0))
        self.assertEqual(fixed, {0: {**scene, **result}, 2: {**scene, **second}})
        self.assertIn("Synthetic Film (2001)", spend.chat.call_args.args[3])
        self.assertNotIn("Keep this slot", spend.chat.call_args.args[3])
        second["anchor"] = "An unrelated invented scene"
        spend.chat.return_value = two.json_bytes({"images": [{**result, "slot": 0}, {**second, "slot": 2}]}).decode()
        with self.assertRaisesRegex(two.UnsafeToTest, "cinema_image_repair_plan_invalid"):
            two.cinema_image_repair(spend, checkpoint, article, "Synthetic title", film, scenes, failures, Decimal(0))
        checkpoint.save.assert_called_once()

    def test_cinema_plan_cannot_request_a_logo_as_a_film_still(self):
        image = {"subject": "Official film title logo on dark cinematic background",
                 "brief": "Synthetic image brief", "anchor": "Synthetic intro"}
        plan = {"style": "Synthetic style", "images": [image]}
        with length_policy("v3"):
            with self.assertRaisesRegex(two.UnsafeToTest, "cinema_scene_still_required"):
                two.plan_images(plan, [], cinema=True)
            image["subject"] = "A character encounters the logo on a door"
            _, scenes = two.plan_images(plan, [], cinema=True)
            self.assertEqual(scenes[0]["kind"], "photo")

    def test_common_schema_reuses_exact_catalogue_identity_without_spoilers(self):
        from src.editorial_routerai_two_articles import resolve_cinema_plan, UnsafeToTest

        film = {"title": "Synthetic title", "original_title": "Synthetic original", "year": 2025, "qid": "Q1"}
        original = {"source_topic": film["title"], "title": "Synthetic fixture", "assignment": "Synthetic"}
        resolved = resolve_cinema_plan(original, [film])
        self.assertEqual(resolved["qid"], "Q1")
        self.assertEqual(resolved["format"], "review")
        self.assertFalse(resolved["spoilers"])
        self.assertNotIn("qid", original)
        with self.assertRaisesRegex(UnsafeToTest, "cinema_film_outside_approved_catalogue"):
            resolve_cinema_plan(original, [film, {**film, "qid": "Q2"}])
        with self.assertRaisesRegex(UnsafeToTest, "cinema_film_outside_approved_catalogue"):
            resolve_cinema_plan({**original, "qid": "Q2"}, [film])


class CommonsPhotoRecoveryTest(unittest.TestCase):
    def test_query_fallback_keeps_licence_checks_and_distinct_attempt_offsets(self):
        from unittest.mock import patch
        from src.editorial_routerai_two_articles import science_asset

        first = {"asset_url": "first", "rights_status": "license_metadata_verified", "domains": ("fixture",)}
        second = {**first, "asset_url": "second"}
        unverified = {**first, "asset_url": "unverified", "rights_status": "rights_review_pending"}
        def discover(query):
            return {"Soviet apartment building entrance evening": [unverified],
                    "apartment building entrance": [first],
                    "apartment building": [first, second]}.get(query, [])

        scene = {"kind": "photo", "query": "Soviet apartment building entrance evening"}
        cache = {}
        with patch("src.editorial_routerai_two_articles.commons_photos", side_effect=discover) as search, \
                patch("src.editorial_routerai_two_articles.request", side_effect=lambda url, *_, **__: url.encode()) as get:
            self.assertEqual(science_asset(scene, [], 0, cache)[0], b"first")
            self.assertEqual(science_asset(scene, [], 1, cache)[0], b"second")
            self.assertEqual(search.call_count, 3)
            self.assertEqual(get.call_count, 2)
