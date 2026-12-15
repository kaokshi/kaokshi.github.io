"""Offline-only adapter proof: existing executor, no network, no new production route."""
import base64
from dataclasses import replace
from decimal import Decimal
import json
import re
import unittest
from unittest.mock import patch


class LegendsPilot(unittest.TestCase):
    def test_one_storyboard_without_new_default_steps_or_repeated_charges(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "legends-pilot"), "legends pilot verified")



def verify_storyboards(Fixture, Store, job, channels, paragraph, channel_title):
    # Imported in the guarded subprocess only. No keys, real stores or HTTP clients.
    from src import editorial_images as images, editorial_routerai_two_articles as pipeline
    from src.editorial_legends_crops import crop_pairs, fingerprint
    from src.editorial_legends_storyboard import (PLAN_RULE, inspect, repair_brief, review_key,
                                                  review_prompt, storyboard)
    from src.editorial_memory import digest
    from src.editorial_zen_core import CoreBlocked
    from src.editorial_zen_executor import MeteredRouter
    from tests.test_editorial_cinema_sources import jpg
    from tests.test_editorial_legends_crops import reframe
    from tests.test_editorial_legends_storyboard import ACTIONS, plan
    from tests.test_editorial_zen_parallel import Provider, fixture_steps, synthetic_setup

    trial_repair = {"image-06-attempt-1-retry-check", "image-06-attempt-2", "image-06-attempt-2-qas"}
    paragraphs = [a + " " + paragraph("legends", i) for i, a in enumerate(ACTIONS)]
    lines = [paragraphs[0]]
    for i in range(1, 7):
        lines.extend([f"**Архивное дело номер {i}**", paragraphs[i]])
    story = "\n\n".join([*lines, f"Подпишитесь на «{channel_title}»."])
    article, _ = pipeline.check_text(story, "legends", [])
    _, audit = plan()
    audit.update(issues=[], claims=[])
    for i, scene in enumerate(audit["images"]):
        scene["subject"] = f"Synthetic scene {i}"
    shots = storyboard(article, audit)

    def case(mode, invalid_number=None):
        def scenario(f, stack, scope, articles, _):
            key = articles["legends"]
            pin = next(g for g in scope.grants if g.article == key)
            steps = fixture_steps(key) | (
                trial_repair if mode in ("approved", "shortfall") or invalid_number is not None else set())
            ambiguous_stage = "image-06-attempt-1-qas"
            provider = Provider(f, replace(scope, grants=(replace(pin, steps=steps),)), channels)
            if mode == "crop":
                from io import BytesIO
                old = images.decode_candidate(f.raw["legends"][1])[0]
                with BytesIO() as data:
                    reframe(old, (70, 20, 770, 500)).save(data, "JPEG")
                    raw = f.raw["legends"][6] = data.getvalue()
                f.images[digest(images.decode_candidate(raw)[0].tobytes())] = ("legends", 6)
            original_funds = provider.funds

            def funds(token):
                quote = original_funds(token)
                if mode == "shortfall" and len(calls) >= 18:
                    return replace(quote, credits=Decimal(0))
                return quote

            provider.funds = funds
            f.replies.update(draft=story, edit=story, editorial_and_image_plan=audit)
            f.replies["image-06-attempt-1-retry-check"] = {"compatible": True}
            calls, reports, previews, thumbnails, fixes = {}, [None] * 7, [None] * 7, {}, {}
            crop_hints = []
            chat, generate, transmit = MeteredRouter.chat, MeteredRouter.generate, f.transport
            thumbnail, sheet = pipeline.thumbnail, pipeline.contact_sheet

            def track(path, token, body=None, **kwargs):
                if body:
                    channel, stage = f.operation.get()
                    assert channel == "legends" and stage in steps and stage not in calls
                    if path == "/images":
                        text, pictures = body["prompt"], 0
                        if stage == "image-06-attempt-2":
                            assert mode == "approved" and text == fixes[6]
                            raw = f.raw[channel][6] = jpg(159)
                            f.images[digest(images.decode_candidate(raw)[0].tobytes())] = (channel, 6)
                    else:
                        content = body["messages"][-1]["content"]
                        text, pictures = ((content, 0) if type(content) is str else
                                          (content[0]["text"], len(content) - 1))
                    calls[stage] = len(text.encode()), pictures, body.get("max_tokens")
                return transmit(path, token, body, **kwargs)

            def capture(image, *args, **kwargs):
                preview = thumbnail(image, *args, **kwargs)
                if digest(preview) not in thumbnails:
                    thumbnails[digest(preview)] = fingerprint(image)
                return preview

            def contact(options, **kwargs):
                pairs = crop_pairs([thumbnails[digest(p)] for p in options])
                if pairs:
                    # An ambiguous extra crop hint calls for review before any
                    # further cost, never a silent rejection or regeneration.
                    crop_hints.extend(pairs)
                    raise CoreBlocked("image_decision_ambiguous")
                return sheet(options, **kwargs)

            def draw(router, channel, stage, prompt, reserve, retain):
                assert channel == "legends"
                slot = int(stage.split("-")[1])
                task = shots[slot].prompt if stage.endswith("-1") else fixes[slot]
                assert (task.startswith(prompt) if stage.endswith("-1") else prompt.startswith(task))
                return generate(router, channel, stage, task, reserve, retain)

            def observed(router, channel, stage, role, prompt, cap, **kwargs):
                assert channel == "legends"
                if stage == "editorial_and_image_plan":
                    assert pipeline.LEGENDS_SHOT_RULE in prompt
                    marker = "inputs/legends-storyboard-rehearsal-v1.json"
                    contract = pipeline.json_bytes({"synthetic": True, "revision": 1})
                    saved = router.session.read(marker)
                    if saved is None:
                        assert not pipeline.has_request_marker(router.session, stage)
                        router.session.save(marker, contract)
                    else:
                        assert saved == contract
                    prompt = prompt.replace(pipeline.LEGENDS_SHOT_RULE, PLAN_RULE)
                    result = chat(router, channel, stage, role, prompt, cap, **kwargs)
                    assert storyboard(article, pipeline.image_decision_response(result)) == shots
                    return result
                match = re.fullmatch(r"image-(\d+)-attempt-(\d+)-qas", stage)
                if not match:
                    return chat(router, channel, stage, role, prompt, cap, **kwargs)
                slot, attempt = map(int, match.groups())
                assert len(kwargs["pictures"]) == 1
                previews[slot] = base64.b64decode(kwargs["pictures"][0].split(",")[1], validate=True)
                problem = slot == 6 and attempt == 1 and mode not in ("clean", "crop", "nonfinite")

                def visible(code, expected):
                    # A different angle is advisory under the existing policy.
                    if slot == 1 and code == "composition":
                        return False
                    return not expected if problem and code == "excluded:0" else expected

                observations = [{"index": i, "visible": visible(code, expected),
                                 "evidence": "Only a reflection" if problem else "Observed in this frame"}
                                for i, (code, _, expected) in enumerate(shots[slot].checks)]
                f.replies[stage] = {"passed": True, "issues": [], "evidence": "Synthetic visible action",
                                    "moment": None if problem and mode == "unknown" else slot,
                                    "observations": observations}
                if invalid_number is not None and stage == ambiguous_stage:
                    # Keep outer provider JSON valid: only the text of the settled
                    # verdict contains the numeric lexeme, exactly as received.
                    f.replies[stage] = (json.dumps(f.replies[stage])[:-1]
                                        + f',"metadata":{{"metrics":[{invalid_number}]}}}}')
                # Preserve existing section/pixel, cover, policy and provenance instructions.
                # Replace the old response schema only; no second model call for observations.
                instructions, divider, old = prompt.partition("Для каждого обязательного признака верни запись")
                sources, schema, _ = old.partition('Верни JSON {"passed":')
                assert divider and schema and pipeline.IMAGE_REVIEW_V2 in instructions
                assert "Проверенные материалы:" in sources
                shot = shots[slot]
                context = f"Абзац: {shot.paragraph}\nЗадание: {shot.prompt}\n"
                checks = review_prompt(shots, slot)
                # The same paragraph, brief and style are already part of the original check.
                assert context in checks and shot.paragraph in instructions
                assert audit["images"][slot]["brief"] in instructions
                source_rules = sources[sources.index("Проверенные материалы:"):]
                task = instructions + source_rules + checks.replace(context, "", 1)
                raw = chat(router, channel, stage, role, task, cap, **kwargs)
                reports[slot] = {"key": review_key(shots, previews[slot], slot), "response": raw}
                defects, holds = inspect(shots, previews, reports)
                if slot in holds:
                    raise CoreBlocked("image_decision_ambiguous")
                # Keep the exact paid response. Only adapt a checked in-memory
                # verdict for the old interface, including every required feature.
                verdict = pipeline.image_decision_response(raw)
                verdict["required_features"] = [r for r in verdict["observations"]
                                                if shots[slot].checks[r["index"]][0].startswith("feature:")]
                if defects.get(slot) == ["composition"] and verdict["passed"] is True:
                    verdict["issues"].append("composition")
                elif slot in defects:
                    fixes[slot] = repair_brief(shots, previews, reports, slot)
                    verdict.update(passed=False, issues=defects[slot], fix=fixes[slot])
                return json.dumps(verdict)

            f.transport = track
            if mode != "control":
                for obj, name, replacement in ((MeteredRouter, "chat", observed), (MeteredRouter, "generate", draw),
                                               (pipeline, "thumbnail", capture), (pipeline, "contact_sheet", contact)):
                    stack.enter_context(patch.object(obj, name, new=replacement))
            provider.barrier = None
            result = provider.run()
            expected = {"crop": "image_decision_ambiguous", "denied": "batch_step_not_approved",
                        "unknown": "image_decision_ambiguous", "nonfinite": "image_decision_ambiguous",
                        "shortfall": "shared_stop:routerai_balance_insufficient"}.get(mode, "sealed")
            assert result == {key: expected}, (mode, result, sorted(calls))
            assert crop_hints == ([(1, 6)] if mode == "crop" else [])
            assert provider.current is None and provider.claims == provider.closed and provider.calls == len(calls)
            assert not any("/delivery/" in p or "telegram" in p for p in f.store.data)
            if expected == "sealed":
                assert set(calls) == steps
                assert "private-batches/" + digest(key) + "/article.docx" in f.store.data
            else:
                assert not trial_repair.intersection(calls)
                assert [p for p in f.store.data if p.startswith("private-batches/")] == [
                    "private-batches/" + digest(key) + "/approval.sha256"]
            prefix = "articles/" + digest(key) + "/"
            if invalid_number is not None:
                saved = json.loads(f.store.data[prefix + "requests/" + ambiguous_stage + ".json"])
                assert saved["answer"]["choices"][0]["message"]["content"] == f.replies[ambiguous_stage]
                assert key + "/" + ambiguous_stage in provider.closed
                assert sorted(p for p in f.store.data if p.startswith(prefix + "accepted/")) == [
                    prefix + f"accepted/{i}.json" for i in range(6)]
                assert "article_visual_review" not in calls
                assert not fixes
            frozen, count = dict(f.store.data), provider.calls
            resume = provider.run()
            assert count == provider.calls
            assert all(f.store.data[p] == data for p, data in frozen.items() if "/requests/" in p)
            assert resume == result
            if expected == "sealed":
                assert frozen == f.store.data
            files = [prefix + f"legends/images/image-{i:02d}.jpg" for i in range(7)]
            return calls, [digest(f.store.data[p]) for p in files if p in f.store.data]

        return synthetic_setup(Fixture, Store, job, channels, scenario)

    (control, original), (clean, checked) = case("control"), case("clean")
    assert len(original) == 7 and original == checked
    assert len(control) == len(clean) == 19 and control.keys() == clean.keys()
    assert all(clean[k][1:] == control[k][1:] for k in control)
    # Guard the synthetic input size, not tokens, actual price, quality or latency.
    assert sum(row[0] for row in clean.values()) <= 1.15 * sum(row[0] for row in control.values())
    for mode in ("denied", "unknown", "shortfall"):
        failed, kept = case(mode)
        assert len(failed) == 18 and kept == original[:6]
    for token in ("NaN", "Infinity", "1e1000"):
        held, kept = case("nonfinite", token)
        assert len(held) == 18 and kept == original[:6]
    cropped, held = case("crop")
    assert len(cropped) == 18 and len(held) == 7 and held[:6] == original[:6]
    corrected, updated = case("approved")
    assert len(corrected) == 22
    assert updated[:6] == original[:6] and updated[6] != original[6]
