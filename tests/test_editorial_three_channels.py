"""Offline: real executor, three synthetic articles, sealed packages and a retry."""
import base64
from contextlib import ExitStack, nullcontext
from contextvars import ContextVar
from decimal import Decimal
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile


class ThreeChannelRegression(unittest.TestCase):
    def run_fixture(self, *args):
        # An audit hook cannot be removed. Keep it, the fake torch module and
        # any unexpected import-time side effects out of the parent test suite.
        with tempfile.TemporaryDirectory() as work:
            env = dict(HOME=work, USERPROFILE=work, TMPDIR=work, TEMP=work, TMP=work)
            if os.name == "nt":
                env["SystemRoot"] = os.environ["SystemRoot"]
            result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), *args],
                                    env=env, cwd=work, capture_output=True, encoding="utf-8", timeout=150)
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        return result.stdout.strip()

    def test_from_plan_to_sealed_package_without_a_live_connection(self):
        self.assertEqual(self.run_fixture(), "three synthetic packages verified")

    def test_package_replays_exact_sealed_files_without_prices_or_account_mutations(self):
        self.assertEqual(self.run_fixture("package-replay"), "package receipts verified")

    def test_exact_legends_verdict_mixed_findings_and_paid_replay(self):
        self.assertEqual(self.run_fixture("legends-verdict"), "legends verdict verified")

    def test_conflicting_patch_keys_stop_both_edit_paths_without_a_new_request(self):
        self.assertEqual(self.run_fixture("ambiguous-patch"), "ambiguous patches stopped")

    def test_unusable_patch_has_one_retry_and_preserves_later_paid_edits(self):
        self.assertEqual(self.run_fixture("invalid-patch-retry"), "patch retry verified")

    def test_cinema_intro_repairs_do_not_pay_repeatedly_to_drop_a_section(self):
        self.assertEqual(self.run_fixture("cinema-intro-retry"), "intro retry verified")

    def test_pinned_intro_only_cinema_preserves_six_sections_and_routes_failure(self):
        self.assertEqual(self.run_fixture("cinema-intro-contract"), "intro contract verified")

    def test_repeated_visible_prose_does_not_buy_another_audit(self):
        self.assertEqual(self.run_fixture("visible-recheck"), "same text stopped")

    def test_accepted_third_edit_replays_from_its_exact_original_or_rejected_base(self):
        self.assertEqual(self.run_fixture("correction-base"), "correction bases verified")

    def test_ambiguous_image_verdict_never_confirms_or_rebuys_the_candidate(self):
        self.assertEqual(self.run_fixture("ambiguous-image"), "ambiguous image stopped")


def install_isolation():
    forbidden = []
    if os.name == "nt":
        # NumPy queries platform.machine() lazily during image checks. Prime
        # the Windows uname cache without reading the host or allowing sockets.
        import platform
        with patch("socket.gethostname", return_value="offline"):
            platform.uname()

    def guard(event, args):
        if event.startswith("socket.") or event in {
                "subprocess.Popen", "os.exec", "os.spawn", "os.posix_spawn", "os.system", "os.fork"}:
            forbidden.append(event)
            raise AssertionError(f"offline fixture: forbidden {event}")

    sys.addaudithook(guard)
    # Emit only a synthetic audit event: never try to connect, even as a test.
    try:
        sys.audit("socket.connect", None, None)
    except AssertionError:
        pass
    assert forbidden == ["socket.connect"]
    forbidden.clear()
    return forbidden


JOB = "agent:01010101-1212-4242-a232-900090009000"
CHANNELS = ("cinema", "science", "legends")
TITLES = {"cinema": "Свет в окне заброшенного маяка", "science": "Учебное наблюдение за мерцанием кристаллов",
          "legends": "Последний трамвай за синей рекой"}
FACTS = {"cinema": "В пустой комнате горит зелёный фонарь.",
         "science": "Кристаллы меняют оттенок при нагревании.", "legends": "Из окна видна старая набережная."}
NOUNS = {
    "cinema": "фонарь комната режиссёр объектив кадры силуэт прожектор берег лестница стекло актёр герой сцена киноплёнка",
    "science": "кристалл оттенок лаборатория спектр отражение оптика учёный опыт наблюдение пробирка образец нагревание реакция",
    "legends": "трамвай вагон набережная дорога река пассажир улица вокзал билеты проезд кондуктор мост остановка",
}
SCIENCE = ["https://www.usgs.gov/synthetic-first", "https://www.usgs.gov/synthetic-second"]
CINEMA = ["https://www.paramount.com/synthetic", "https://www.rogerebert.com/reviews/synthetic"]


def paragraph(channel, slot):
    # Synthetic vocabulary is disjoint across channels. The real length,
    # section and duplicate checks run, not a judgment of writing quality.
    alphabet = "абвгдежзиклмнопрстуфхцчшщэюя"
    nouns = NOUNS[channel].split()
    words = []
    for i in range(60):
        hi, lo = divmod(slot * 64 + i, len(alphabet))
        words.append(nouns[(slot + i) % len(nouns)] + alphabet[hi] + alphabet[lo] + ("." if i % 10 == 9 else ""))
    return " ".join(words)


def article(channel):
    rows = [FACTS[channel] + " " + paragraph(channel, 0)]
    for i in range(1, 7):
        rows.extend(["**" + NOUNS[channel].split()[i].title() + " на рассвете**", paragraph(channel, i)])
    return "\n\n".join([*rows, f"Подпишитесь на «{subscription.CHANNELS[channel]}»."])


def audit(channel):
    claims = [] if channel == "legends" else [{
        "claim": FACTS[channel], "quote": FACTS[channel],
        "source": "S2" if channel == "cinema" else "S1", "verdict": "supported"}]
    scenes = []
    for i in range(7):
        anchor = paragraph(channel, i).split(".")[0] if i else FACTS[channel]
        scenes.append({"subject": f"Synthetic scene {i}", "brief": f"Distinct visual fixture for scene {i}",
                       "kind": "illustration" if channel == "legends" else "photo", "query": f"fixture{i}",
                       "anchor": anchor, "must_show": [{"anchor": anchor, "feature": f"Видимый предмет {i}"}]})
    return {"issues": [], "claims": claims, "style": "Local test images.", "images": scenes}


class Tensor:
    def __init__(self, values):
        self.values = values

    def __truediv__(self, scale):
        return self

    def __getitem__(self, index):
        return self

    def tolist(self):
        return self.values


class Fixture:
    def __init__(self, *, claudy_edit=False):
        self.store = Store()
        self.cloud = CloudCore(self.store)
        self.models = json.loads(core.CONFIG.read_bytes())["future_order_models"]
        reasoning = dict.fromkeys(self.models, "off")
        settings = {"models": {"revision": 7, "value": self.models,
                               "hash": digest(core.settings_canonical(self.models, reasoning))},
                    "reasoning": reasoning}
        if claudy_edit:
            from tests.test_editorial_claudy_executor import SONNET, settings as mixed_settings
            self.models["edit"] = SONNET
            providers = {r: "claudy" if r == "edit" else "routerai" for r in self.models}
            settings = mixed_settings(providers=providers, models=self.models, reasoning=reasoning)
        job = {"id": JOB, "mode": "autonomous", "editorialSettings": settings,
               "plan": {"items": [{"channel": ch, "count": 1} for ch in CHANNELS], "day": None, "instructions": ""}}
        # Original synthetic owner intent, independent of the serialized executor ledger.
        self.owner_envelope = {"schema": "zen-core/intake-v1", "mode": "intents_only",
                               "executionEnabled": False, "publicationAuthorized": False, "rssEnabled": False,
                               "intent": {k: job[k] for k in ("id", "plan", "mode")} | {"releaseAt": None},
                               "editorialSettings": settings}
        self.cloud.access(lambda c: c.submit(job), change=True)
        self.store.data["sources/science.json"] = json.dumps([
            {"title": TITLES["science"], "angle": "Вымышленная линза.", "sources": SCIENCE}]).encode()
        library, files = private_entry(ONE)
        self.store.data["sources/cinema-library.json"] = json.dumps({ONE["qid"]: library}).encode()
        self.store.data.update(files)
        self.raw = {ch: [jpg(k * 10 + i) for i in range(7)] for k, ch in enumerate(CHANNELS)}
        self.images = {digest(images.decode_candidate(raw)[0].tobytes()): (ch, i)
                       for ch in CHANNELS for i, raw in enumerate(self.raw[ch])}
        self.operation = ContextVar("operation")
        self.replies = {}
        self.sent, self.lock, self.bad_score = set(), Lock(), True

    def model(self, kind):
        def forward(image, labels):
            channel, index = self.images[digest(image.tobytes())]
            values = [.93 if label == f"Synthetic scene {index}" else .08 if "unrelated" in label else .3
                      for label in labels]
            if kind == "clip" and channel == "legends" and index == 0 and self.bad_score:
                values[-1] = math.nan  # NaN must never count as a successful negative comparison.
            vector = [float(i == CHANNELS.index(channel) * 7 + index) for i in range(21)]
            return SimpleNamespace(logits_per_image=Tensor(values), image_embeds=Tensor(vector))
        return Mock(side_effect=forward)

    def transport(self, path, token, body=None, **options):
        if path == "/models":
            costs = dict.fromkeys(("prompt", "completion", "image_input", "image_output"), "0.000001")
            return {"data": [{"id": name, "pricing": costs, "pricing_units": dict.fromkeys(costs, "token"),
                              "supported_aspect_ratios": ["16:9"], "supported_image_sizes": ["1K"],
                              "supported_qualities": ["medium"]} for name in set(self.models.values())]}
        if path.endswith("/endpoints"):
            return {"data": {"endpoints": [{"provider_name": "OpenAI"}]}}
        channel, stage = self.operation.get()
        with self.lock:
            assert (channel, stage) not in self.sent, ("duplicate dispatch", channel, stage)
            self.sent.add((channel, stage))
        usage = {"cost": "0.0001"}
        if path == "/images":
            assert channel == "legends"
            i = int(re.match(r"image-(\d+)", stage)[1])
            return {"usage": usage, "data": [{"b64_json": base64.b64encode(self.raw[channel][i]).decode()}]}
        assert path == "/chat/completions"
        if stage in self.replies:
            reply = self.replies[stage]
        elif stage == "plan":
            reply = {"title": TITLES[channel], "assignment": "Подготовь развёрнутый материал на вымышленную тему."}
            if channel == "cinema":
                reply.update(source_topic=ONE["title"], sources=CINEMA)
            if channel == "science":
                reply.update(source_topic=TITLES[channel])  # Headline is the catalogue title.
        elif stage in ("draft", "edit"):
            reply = article(channel)
        elif stage == "editorial_and_image_plan":
            reply = audit(channel)
        elif stage.endswith("-qas"):
            reply = {"passed": True, "issues": [], "evidence": "Synthetic scene",
                     "required_features": [{"index": 0, "visible": True, "evidence": "Local fixture"}]}
        elif stage == "article_visual_review":
            prefix = "articles/" + digest(f"{JOB}/{channel}/1") + f"/{channel}/images/"
            previews = [pipeline.thumbnail(images.decode_candidate(
                self.store.data[prefix + f"image-{i:02d}.jpg"])[0]) for i in range(7)]
            pictures = [item["image_url"]["url"] for item in body["messages"][-1]["content"]
                        if item["type"] == "image_url"]
            assert pictures == [pipeline.contact_sheet(previews)]
            reply = {"passed": True, "issues": [], "best_cover_slot": 0}
        else:
            raise AssertionError((channel, stage))
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return {"usage": usage, "choices": [{"finish_reason": "stop", "message": {"content": text}}]}

    @staticmethod
    def source(url, *args, **kwargs):
        assert url in CINEMA + SCIENCE
        ch = "cinema" if url in CINEMA else "science"
        return f"<html><body><p>{ONE['title']} {FACTS[ch]} {url} {paragraph(ch, 1)}</p></body></html>".encode()

    @staticmethod
    def film(proposal, registry, **kwargs):
        data = {"film": {**ONE, "years": [ONE["year"]], "cast": ["Actor"], "directors": ["Director"]},
                "documents": [{"url": "https://www.wikidata.org/wiki/" + ONE["qid"], "text": "Test catalogue"}]}
        return cinema.evidence(proposal, registry, resolver=lambda *_: data, **kwargs)

    @staticmethod
    def photos(query, **options):
        slot = int(query.removeprefix("fixture"))
        url = f"https://upload.wikimedia.org/fixture-{slot}.jpg"
        return [{"kind": "photo", "asset_url": url, "original_asset_url": url, "creator": "Fixture",
                 "source_page": f"https://commons.wikimedia.org/wiki/File:fixture-{slot}.jpg",
                 "license": "CC BY 4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/",
                 "rights_status": "license_metadata_verified", "source": "Wikimedia Commons",
                 "attribution": "Fixture", "domains": ("upload.wikimedia.org",)}]

    def asset(self, url, *args, **kwargs):
        slot = re.fullmatch(r"https://upload\.wikimedia\.org/fixture-(\d)\.jpg", url)
        assert slot
        return self.raw["science"][int(slot[1])]

    def install(self, stack):
        def replace(obj, name, **options):
            stack.enter_context(patch.object(obj, name, **options))

        def processor(images, text, **options):
            return {"image": images, "labels": text}

        # Observe the real request without replacing pricing, receipts, or recovery.
        request = MeteredRouter.request

        def observe(router, channel, stage, *args, **kwargs):
            key = self.operation.set((channel, stage))
            try:
                return request(router, channel, stage, *args, **kwargs)
            finally:
                self.operation.reset(key)

        sys.modules["torch"] = SimpleNamespace(
            inference_mode=nullcontext, nn=SimpleNamespace(functional=SimpleNamespace(normalize=lambda x, dim: x)))
        replace(MeteredRouter, "request", new=observe)
        replace(images, "clip_model", return_value=("fixture", processor, self.model("clip")))
        replace(visual, "load_model", side_effect=lambda kind: (processor, self.model(kind)))
        replace(pipeline, "describe_pixels", return_value="A fixture with the intended scene.")
        replace(archive, "archive", side_effect=lambda _: ({ch: [] for ch in CHANNELS}, [], []))
        replace(pipeline, "film_evidence", side_effect=self.film)
        replace(pipeline, "commons_photos", side_effect=self.photos)
        replace(pipeline, "request", side_effect=self.asset)
        replace(review, "request", side_effect=self.source)
        checks = {name: {"status": "completed", "data": {"score_percent": 25.0}} for name in MODEL_A}
        checks["ai_accent_detector"] = {"status": "completed", "data": {"ai_accent_score": .2}}
        replace(review, "measure_text", return_value=checks)
        for module in (review, pipeline):
            replace(module, "grammar", return_value={"status": "completed", "issues": []})

    def run(self, channel, target=None):
        execute(self.cloud, f"{JOB}/{channel}/1", "fixture", target=target,
                transport=self.transport, balance=lambda _: 1000,
                guard=lambda *_: 0, account=lambda *a, **k: {}, claudy=Mock(side_effect=AssertionError))

    def verify(self, channel):
        key = f"{JOB}/{channel}/1"
        prefix = "articles/" + digest(key) + "/"
        files = {k[len(prefix):]: v for k, v in self.store.data.items() if k.startswith(prefix)}
        manifest = json.loads(files["delivery/manifest.json"])
        feed = json.loads(files["delivery/rss-article.json"])
        metadata = json.loads(files[channel + "/article-meta.json"])
        assert all(item["publication_authorized"] is False for item in (manifest, feed, metadata))
        assert manifest["article"] == feed["article"] == key
        assert digest(metadata["title"]) == manifest["title_sha256"]
        assert metadata["text_sha256"] == manifest["source_markdown_sha256"]
        rebuilt, pictures, rows, _, _, proof = verified_package(self.store, prefix, channel, manifest)
        assert len(rows) == len(pictures) == len(set(rebuilt["image_paths"])) == 7
        assert proof["canonical_sha256"] == manifest["text_sha256"]
        assert proof["image_metadata_sha256"] == digest(
            json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
        if channel == "cinema":
            from src.editorial_publish import public_article, PublishBlocked

            # Read only the synthetic package. A second ID must not disappear
            # during JSON decoding, even if the last ID matches every picture.
            copy = Store()
            copy.data = dict(self.store.data)
            name = prefix + "inputs/cinema-evidence.json"
            copy.data[name] = copy.data[name].replace(b'"qid":', b'"qid":"Q2","qid":', 1)
            before = dict(copy.data)
            try:
                public_article(copy, key, owner_approved=True)
            except PublishBlocked as exc:
                assert str(exc) == "film_evidence_missing"
            else:
                raise AssertionError("ambiguous film identity")
            assert copy.data == before
        target = subscription.approved_url(channel)
        assert target in feed["body_html"]
        with ZipFile(BytesIO(files["delivery/dzen-upload.zip"])) as bundle:
            assert bundle.read("Статья.docx") == files["delivery/article.docx"]
            assert target in bundle.read("Вставить с иллюстрациями.html").decode()
            for i, data in enumerate(pictures):
                assert bundle.read(f"images/{i:02d}.jpg") == data

        def ledger(c):
            assert c.article_work(key)[1] is None
            statuses = {stage: json.loads(result)["status"] for stage, result in
                        c.db.execute("SELECT stage,result FROM stages WHERE article=?", (key,))}
            assert statuses == dict.fromkeys(core.STAGES, "passed")
            charges = list(c.db.execute("SELECT actual FROM spend WHERE article=?", (key,)))
            assert len(charges) == sum(ch == channel for ch, stage in self.sent)
            assert all(Decimal(row[0]) == Decimal("0.0001") for row in charges)

        self.cloud.access(ledger)
        return rows

    def resume_after_review(self, channel):
        # No pause between rendering and paid review. Packaging then restores
        # the accepted JPEGs and must reuse the exact same request receipt.
        self.run(channel, target="qa")
        prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/requests/"
        paid = {k: v for k, v in self.store.data.items() if k.startswith(prefix)}
        before_package = dict(self.store.data)
        assert (channel, "article_visual_review") in self.sent
        self.run(channel, target="package")
        assert paid == {k: v for k, v in self.store.data.items() if k.startswith(prefix)}

        # Simulate interruption after the seal but before the final ledger
        # transition. A replay must not recreate either lost review in place.
        root = prefix.removesuffix("requests/")
        delivery = {k: v for k, v in self.store.data.items() if k.startswith(root + "delivery/")}
        seal = json.loads(delivery[root + "delivery/manifest.json"])
        for missing in (f"quality/{seal['quality_sha256']}.json",
                        f"reports/{seal['text_qa_sha256']}/{channel}/text-qa.json"):
            store = Store()
            store.data = {**before_package, **delivery}
            del store.data[root + missing]
            with patch.object(self, "cloud", CloudCore(store)):
                try:
                    self.run(channel, target="package")
                except core.CoreBlocked as exc:
                    assert str(exc) == "delivery_review_conflict"
                else:
                    raise AssertionError("missing pinned report regenerated")
            assert root + missing not in store.data
            assert all(store.data[k] == v for k, v in {**delivery, **paid}.items())

    def reject_bad_provenance_before_spend(self):
        # Corrupt only an isolated copy. The clean snapshot still has to pass.
        store = Store()
        store.data = dict(self.store.data)
        key = f"{JOB}/science/1"
        prefix = "articles/" + digest(key) + "/"
        record = prefix + "accepted/3.json"
        row = json.loads(store.data[record])
        row["rights_status"] = "invalid"
        store.data[record] = pipeline.json_bytes(row)
        before = set(self.sent)
        with patch.object(self, "cloud", CloudCore(store)):
            # Model a bad status present at initial admission, so that a matching
            # digest alone cannot satisfy the independent rights gate.
            def register_fixture(c):
                with c.db:
                    c.db.execute("UPDATE images SET evidence=? WHERE article=? AND slot=3",
                                 (core.image_evidence(row), key))

            self.cloud.access(register_fixture, change=True)
            try:
                self.run("science", target="qa")
            except core.CoreBlocked as exc:
                assert str(exc) == "quality_gate_incomplete"
            else:
                raise AssertionError("bad provenance accepted")
            result = self.cloud.access(lambda c: json.loads(c.check_stage(key, "qa")["qa"]))
            assert result["status"] == "blocked" and result["checks"]["rights"] == "blocked"
        assert before == self.sent
        assert not any(name.startswith(prefix + "delivery/") for name in store.data)

    def retry_bad_score(self):
        channel = "legends"
        prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
        for attempt in range(2):
            try:
                self.run(channel)
            except Blocked as exc:
                assert str(exc) == "visual_matcher_invalid_result"
            else:
                raise AssertionError("invalid CLIP score reached the package")
            assert not any(key.startswith((prefix + "accepted/", prefix + "delivery/")) for key in self.store.data)
            assert {stage for ch, stage in self.sent if ch == channel} == {
                "plan", "draft", "edit", "editorial_and_image_plan", "image-00-attempt-1"}
            if not attempt:
                paid = {k: v for k, v in self.store.data.items() if k.startswith(prefix + "requests/")}
                assert len(paid) == 5
        self.bad_score = False
        self.resume_after_review(channel)
        assert all(self.store.data[k] == v for k, v in paid.items())


def verify_repeat_unreadable():
    # Two attempts at one scene return the same non-image. A corrected
    # prompt cannot justify buying a third copy; the other six still finish.
    channel = "legends"
    prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
    f = Fixture()
    f.bad_score = False
    f.raw[channel][1] = b"synthetic unreadable image"
    f.replies["image-01-attempt-1-correction"] = {"fix": "Open door in the light."}
    f.replies["image-01-attempt-1-retry-check"] = {"compatible": True}
    with ExitStack() as stack:
        f.install(stack)
        for run in range(2):
            try:
                f.run(channel, target="images")
            except core.CoreBlocked as exc:
                assert str(exc) == "image_repeated_unreadable", str(exc)
            else:
                raise AssertionError("unreadable image accepted")
            assert {stage for _, stage in f.sent if stage.startswith("image-01-")} == {
                "image-01-attempt-1", "image-01-attempt-1-correction",
                "image-01-attempt-1-retry-check", "image-01-attempt-2"}
            assert {i for i in range(7) if prefix + f"accepted/{i}.json" in f.store.data} == {0, 2, 3, 4, 5, 6}
            assert prefix + "delivery/manifest.json" not in f.store.data
            for n in (1, 2):
                path = prefix + f"legends/attempts/image-01-attempt-{n}"
                assert f.store.data[path + ".jpeg"] == f.raw[channel][1]
                suffix = "/" + path.removeprefix(prefix) + "-qa.json"
                reports = [json.loads(data) for key, data in f.store.data.items()
                           if key.startswith(prefix + "reports/") and key.endswith(suffix)]
                assert len(reports) == 1 and reports[0]["status"] == "rejected"
            evidence = {k: v for k, v in f.store.data.items() if k.startswith(prefix)}
            if not run:
                frozen = evidence, set(f.sent)
            else:
                assert frozen == (evidence, f.sent)


def verify_ambiguous_image():
    for channel in CHANNELS:
        prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
        f = Fixture()
        f.bad_score = False
        operation = "image-00-attempt-1-qas"
        f.replies[operation] = ('{"passed":false,"passed":true,"issues":[],"evidence":"Local fixture",'
                                '"required_features":[{"index":0,"visible":true,"evidence":"Visible"}]}')
        with ExitStack() as stack:
            f.install(stack)
            for run in range(2):
                try:
                    f.run(channel, target="images")
                except core.CoreBlocked as exc:
                    assert str(exc) == "image_decision_ambiguous"
                else:
                    raise AssertionError("ambiguous image approved")
                assert (channel, operation) in f.sent
                assert prefix + "accepted/0.json" not in f.store.data
                assert all(not stage.startswith("image-00-") or stage in ("image-00-attempt-1", operation)
                           for _, stage in f.sent)
                records = {k: v for k, v in f.store.data.items() if "/requests/" in k}
                if not run:
                    frozen = records, set(f.sent)
                else:
                    assert frozen == (records, f.sent)


def verify_partial_feature_decisions():
    channel = "legends"
    prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
    review, supplement = "image-00-attempt-1-qas", "image-00-attempt-1-features-qas"
    yes = {"index": 0, "visible": True, "evidence": "Window is visible."}
    no = {"index": 0, "visible": False, "evidence": "Window is missing."}
    complete = [yes, {**yes, "index": 1}]
    for mode, rows in (("conflict", [no, yes]), ("malformed", [no, None]), ("partial", [yes])):
        f = Fixture()
        f.bad_score = False
        plan = audit(channel)
        plan["images"][0]["must_show"].append({"feature": "Blue river", "anchor": FACTS[channel]})
        f.replies["editorial_and_image_plan"] = plan
        f.replies[review] = {"passed": True, "issues": [], "evidence": "Fixture", "required_features": rows}
        f.replies[supplement] = {"required_features": complete}
        with ExitStack() as stack:
            f.install(stack)
            for repeat in (False, True):
                try:
                    f.run(channel, target="images")
                except core.CoreBlocked as exc:
                    assert mode != "partial" and str(exc) == "image_decision_ambiguous"
                else:
                    assert mode == "partial"
                assert (channel, review) in f.sent
                assert ((channel, supplement) in f.sent) == (mode == "partial")
                assert (prefix + "accepted/0.json" in f.store.data) == (mode == "partial")
                assert not any(stage.startswith("image-00-attempt-2") for _, stage in f.sent)
                requests = {k: v for k, v in f.store.data.items() if "/requests/" in k}
                if repeat:
                    assert frozen == (requests, f.sent)
                frozen = requests, set(f.sent)


def verify_legends_feature_supplement():
    # The first review saw only one of two required features. A second
    # inconclusive reply must neither approve the last frame nor buy a new one.
    channel = "legends"
    prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
    op = "image-06-attempt-1"
    yes = {"index": 0, "visible": True, "evidence": "Synthetic observation."}
    no = {**yes, "visible": False}
    complete = [yes, {**yes, "index": 1}]
    missing = [yes, {**no, "index": 1}]
    for mode, proof in (
            ("hold", {"passed": False, "required_features": complete}),
            ("hold", {"passed": True, "required_features": missing}),
            ("hold", {"passed": 1, "required_features": complete}),
            ("hold", {"required_features": [yes, no]}),
            ("hold", {"required_features": [yes]}),
            ("hold", {"required_features": [no, complete[1]]}),
            ("hold", "truncated"),
            ("accept", {"required_features": complete}),
            ("repair", {"required_features": missing})):
        f = Fixture()
        f.bad_score = False
        original, transmit = f.raw[channel][6], f.transport

        def transport(path, *args, **kwargs):
            if path == "/images" and f.operation.get() == (channel, "image-06-attempt-2"):
                replacement = f.raw[channel][6] = jpg(159)
                f.images[digest(images.decode_candidate(replacement)[0].tobytes())] = (channel, 6)
            return transmit(path, *args, **kwargs)

        f.transport = transport
        plan = audit(channel)
        scene = plan["images"][6]
        scene["must_show"].append({"feature": "Synthetic feature 2", "anchor": scene["anchor"]})
        f.replies["editorial_and_image_plan"] = plan
        first = {"passed": True, "issues": [], "evidence": "Fixture", "required_features": [yes],
                 "fix": "Synthetic repair."}
        f.replies[op + "-qas"] = first
        f.replies[op + "-features-qas"] = proof
        f.replies[op + "-retry-check"] = {"compatible": True}
        f.replies["image-06-attempt-2-qas"] = {**first, "required_features": complete}
        with ExitStack() as stack:
            f.install(stack)
            for repeat in (False, True):
                try:
                    f.run(channel, target="images")
                except core.CoreBlocked as exc:
                    assert mode == "hold" and str(exc) == "image_decision_ambiguous", (mode, str(exc))
                else:
                    assert mode != "hold", proof
                expected = {op, op + "-qas", op + "-features-qas"}
                if mode == "repair":
                    expected.update({op + "-retry-check", "image-06-attempt-2", "image-06-attempt-2-qas"})
                assert {stage for _, stage in f.sent if stage.startswith("image-06-")} == expected
                assert {i for i in range(7) if prefix + f"accepted/{i}.json" in f.store.data} == set(
                    range(6 if mode == "hold" else 7))
                assert f.store.data[prefix + "legends/attempts/" + op + ".jpeg"] == original
                assert (original != f.raw[channel][6]) == (mode == "repair")
                for i, raw in enumerate(f.raw[channel][:6 if mode == "hold" else 7]):
                    assert json.loads(f.store.data[prefix + f"accepted/{i}.json"])["original_sha256"] == digest(raw)
                assert (prefix + "legends/images/image-06.jpg" in f.store.data) == (mode != "hold")
                assert prefix + "delivery/manifest.json" not in f.store.data
                stored = {k: v for k, v in f.store.data.items()
                          if k.startswith((prefix + "requests/", prefix + "accepted/", prefix + "legends/images/"))}
                if repeat:
                    assert frozen == (stored, f.sent)
                frozen = stored, set(f.sent)


def verify_ambiguous_patch():
    channel = "legends"
    prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
    for operation in ("edit-correction-2", "audit-correction-2"):
        f = Fixture()
        if operation.startswith("edit-"):
            f.replies["edit"] = article(channel).replace("Подпишитесь на", "<bad>Подпишитесь на")
            f.replies[operation] = ('{"patches":[{"before":"<bad>Подпишитесь на",'
                                    '"after":"Не подписывайтесь", "after":"Подпишитесь на"}]}')
        else:
            f.replies["editorial_and_image_plan"] = {**audit(channel), "issues": ["Уточнить призыв."]}
            f.replies[operation] = '{"patches":[{"before":"Подпишитесь на","after":"Читайте"}],"patches":[]}'
        with ExitStack() as stack:
            f.install(stack)
            for run in range(2):
                try:
                    f.run(channel, target="visual_plan")
                except core.CoreBlocked as exc:
                    assert str(exc) == "editorial_patch_ambiguous"
                else:
                    raise AssertionError("ambiguous patch accepted")
                assert (channel, operation) in f.sent
                assert prefix + "inputs/editorial-selection.json" not in f.store.data
                records = {k: v for k, v in f.store.data.items() if "/requests/" in k}
                if not run:
                    frozen = records, set(f.sent)
                else:
                    assert frozen == (records, f.sent)


def verify_cinema_intro_retry():
    from src.editorial_zen_executor import Session, Pause

    channel = "cinema"
    prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
    correct = article(channel)
    intro, separator, base = correct.partition("\n\n")
    first = base.split("\n\n", 1)[0]
    assert first.startswith("**") and base.count("**") == 12
    ops = [f"edit-correction-{n}" for n in range(2, 6)]
    for case in ("hold", "older_paid", "clean_second", "mixed_failure"):
        f = Fixture()
        f.replies["edit"] = base
        for n, op in enumerate(ops,2):
            # Well-formed transport and patch, but moves the first section
            # into the intro instead of preserving the six structural headings.
            f.replies[op] = {"patches":[{"before":first, "after":"Вступление номер " + str(n) + "."}]}
        clean = {"patches":[{"before":first, "after":intro + separator + first}]}
        if case == "clean_second":
            f.replies[ops[1]] = clean
        if case in ("older_paid", "mixed_failure"):
            f.replies[ops[2]] = clean
        if case == "mixed_failure":
            f.replies[ops[0]] = {"patches":[]}
        with ExitStack() as stack:
            # Exercise the historical correction format and existing replies.
            from src import editorial_cinema_intro_contract as intro_contract
            stack.enter_context(patch.object(intro_contract, "pinned", return_value=False))
            f.install(stack)
            if case == "older_paid":
                with patch.object(Session,"stop_repeated_invalid_patch",return_value=False), patch.object(
                        Session,"approve_visual_plan",side_effect=Pause("verified")):
                    f.run(channel,target="visual_plan")
            for replay in range(2):
                with patch.object(Session,"approve_visual_plan",side_effect=Pause("verified")) as approved:
                    try:
                        f.run(channel,target="visual_plan")
                    except (core.CoreBlocked, pipeline.UnsafeToTest) as exc:
                        assert case == "hold" and str(exc) == "edited_text_structural_check_failed", (case,str(exc))
                        approved.assert_not_called()
                        reports = [json.loads(v) for k,v in f.store.data.items() if k.endswith("/text-structural-qa.json")]
                        assert len(reports)==1 and reports[0]["issues"] == ["intro_missing"], reports
                        assert reports[0]["patch_retry"]["reason"] == "intro_repair_lost_section"
                        assert reports[0]["patch_retry"]["operations"] == ops[:2]
                        assert not any(k.startswith(prefix+"accepted/") for k in f.store.data)
                    else:
                        assert case != "hold"
                        approved.assert_called_once()
                calls = {step for _,step in f.sent if step in ops}
                assert calls == set(ops[:2 if case in ("hold","clean_second") else 3]), (case,calls)
                snapshot = {k:v for k,v in f.store.data.items() if k.startswith(prefix+"requests/")}
                if replay:
                    assert frozen == snapshot
                else:
                    frozen = snapshot


def verify_cinema_intro_contract():
    from src.editorial_zen_executor import Session, Pause
    from src import editorial_cinema_intro_contract as contract
    channel = "cinema"
    prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
    good = FACTS[channel] + " Это синтетический абзац для проверки контракта."
    base = article(channel).partition("\n\n")[2]
    op2, op3 = "edit-correction-2", "edit-correction-3"
    for case in ("first", "retry", "copied", "invalid", "ambiguous", "legacy", "bad-pin"):
        f = Fixture()
        f.replies["edit"] = base
        source_lead = base.split("\n\n")[1][:450]
        f.replies[op2] = {"intro":good}
        f.replies[op3] = {"intro":good}
        if case in ("retry", "invalid"):
            f.replies[op2] = {"patches":[{"before":base[:90], "after":good}]}
        if case == "invalid":
            f.replies[op3] = {"intro": good + "\n\n**Заметка**"}
        if case == "copied":
            f.replies[op2] = f.replies[op3] = {"intro":source_lead}
        if case == "ambiguous":
            f.replies[op2] = '{"intro":"' + good + '","intro":"' + good + '"}'
        prompts = {}
        original_transport = f.transport
        def observed(path, token, body=None, **kw):
            ch, op = f.operation.get((None,None))
            if op in (op2, op3) and path == "/chat/completions":
                prompts[op] = str(body["messages"][-1]["content"])
            return original_transport(path, token, body, **kw)
        f.transport = observed
        with ExitStack() as stack:
            f.install(stack)
            if case == "legacy":
                # Represent an article already charged before installation of the contract.
                with patch.object(contract, "pinned", return_value=False):
                    f.run(channel, target="draft")
                first = base.split("\n\n")[0]
                f.replies[op2] = {"patches":[{"before":first, "after":good + "\n\n" + first}]}
            if case == "bad-pin":
                f.store.data[prefix + contract.KEY] = b"unexpected"
            for replay in range(2):
                with patch.object(Session,"approve_visual_plan",side_effect=Pause("verified")) as approved:
                    try:
                        f.run(channel,target="visual_plan")
                    except (core.CoreBlocked, pipeline.UnsafeToTest) as exc:
                        reason = str(exc)
                        if case == "ambiguous":
                            assert reason == "editorial_patch_ambiguous", reason
                        elif case == "bad-pin":
                            assert reason == "cinema_intro_contract_invalid", reason
                        else:
                            assert case in ("copied", "invalid") and reason == "edited_text_structural_check_failed", (case, reason)
                            qa = [json.loads(v) for k,v in f.store.data.items() if k.endswith("/text-structural-qa.json")]
                            assert len(qa) == 1 and qa[0]["patch_retry"]["reason"] == "intro_only_retry_exhausted"
                            assert qa[0]["issues"] == ["intro_missing"] and qa[0]["patch_retry"]["operations"] == [op2, op3]
                        approved.assert_not_called()
                    else:
                        assert case in ("first", "retry", "legacy"), case
                        approved.assert_called_once()
                        op = op3 if case == "retry" else op2
                        v = f.store.data[prefix + "cinema/deepseek-correction-" + op[-1] + ".md"]
                        assert v == (good + "\n\n").encode() + base.encode()
                calls = sorted(o for _,o in f.sent if o.startswith("edit-correction-"))
                expected = ([op2, op3] if case in ("retry", "copied", "invalid") else
                            [] if case == "bad-pin" else [op2])
                assert calls == expected, (case,calls)
                if case != "bad-pin":
                    assert (prefix + contract.KEY in f.store.data) == (case != "legacy"), case
                if op3 in prompts:
                    assert prompts[op2] != prompts[op3] and "Предыдущая попытка отклонена" in prompts[op3]
                if case == "legacy":
                    assert "Верни только JSON с массивом patches" in prompts[op2]
                saved = {k:v for k,v in f.store.data.items() if k.startswith(prefix+"requests/") or k.startswith(prefix+"inputs/")}
                if replay:
                    assert frozen == saved, (case,"changed on replay")
                else:
                    frozen = saved
            if case in ("first", "retry"):
                # Exercise the entire private package path, not only the edit gate.
                f.run(channel)
                f.verify(channel)
                m = json.loads(f.store.data[prefix + "delivery/manifest.json"])
                assert m["publication_authorized"] is False
                assert not any((channel,f"edit-correction-{n}") in f.sent for n in (4,5))


def verify_invalid_patch_retry():
    from src.editorial_zen_executor import Pause, Session

    def check(channel, lane, case):
        key = f"{JOB}/{channel}/1"
        prefix = "articles/" + digest(key) + "/"
        f = Fixture()
        structural = lane == "edit"
        previous = case in ("legacy", "mismatch", "missing-reply")
        before, after = "Подпишитесь на", "Подпишитесь сегодня на"
        if structural:
            before, after = "<bad>Подпишитесь на", before
            f.replies["edit"] = article(channel).replace(after, before)
        else:
            f.replies["editorial_and_image_plan"] = {**audit(channel), "issues": ["Уточнить призыв."]}
        steps = [f"{lane}-correction-{n}" for n in range(2, 6)]
        invalid = [{"before": "<missing>", "after": ""}] if case == "missing" else []
        f.replies.update(dict.fromkeys(steps, {"patches": invalid}))
        good = steps[1 if case == "recovered" else 2]
        if previous or case in ("recovered", "new-finding"):
            f.replies[good] = {"patches": [{"before": before, "after": after}]}
            if not structural:
                f.replies[good + "-qa"] = audit(channel)
        with ExitStack() as stack:
            f.install(stack)
            if case == "new-finding":
                # The next checker supplies different feedback. Two earlier
                # failures must not consume a retry for this new assignment.
                for step in steps[:2]:
                    f.store.data[prefix + f"inputs/{step}-fact-checker.json"] = pipeline.json_bytes({"version": "v8"})

                def findings(version, *args):
                    return [], ["synthetic_legacy_finding"] if version == "v8" else []

                stack.enter_context(patch.object(review, "fact_evidence_for_version", new=findings))
            if case == "later-marker":
                record = Session.evidence

                def partial(session, name, data):
                    record(session, name, data)
                    if name.endswith("correction-3-qa.json"):
                        f.store.data[prefix + f"requests/{steps[-1]}.claudy-before.json"] = b"pending"

                stack.enter_context(patch.object(Session, "evidence", new=partial))
            if previous:
                # Recreate a paid later correction and interrupt just after
                # selection. Never invent its receipt or accept it by presence.
                with patch.object(Session, "stop_repeated_invalid_patch", return_value=False), \
                        patch.object(Session, "approve_visual_plan", side_effect=Pause("interrupted")):
                    f.run(channel, target="visual_plan")
                path = prefix + f"requests/{good}.json"
                if case == "mismatch":
                    row = json.loads(f.store.data[path])
                    f.store.data[path] = pipeline.json_bytes({**row, "fingerprint": "0" * 64})
                if case == "missing-reply":
                    del f.store.data[prefix + "inputs/editorial-selection.json"]
                    del f.store.data[path]  # The ledger and downstream receipts survive.
            for replay in (False, True):
                with patch.object(Session, "approve_visual_plan", side_effect=Pause("verified")) as approved:
                    try:
                        f.run(channel, target="visual_plan")
                    except (core.CoreBlocked, pipeline.UnsafeToTest) as exc:
                        approved.assert_not_called()
                        if case == "mismatch":
                            assert str(exc) == "paid_checkpoint_input_changed", str(exc)
                        elif case in ("missing-reply", "later-marker"):
                            assert str(exc) == "editorial_patch_history_incomplete", str(exc)
                        else:
                            assert case in ("empty", "missing"), (case, str(exc))
                            assert str(exc) == ("edited_text_structural_check_failed" if structural
                                                else "qwen_text_or_source_qa_failed"), str(exc)
                            assert prefix + "inputs/editorial-selection.json" not in f.store.data
                            assert prefix + f"inputs/{steps[2]}-fact-checker.json" not in f.store.data
                            name = "text-structural-qa.json" if structural else "text-qa.json"
                            report, = [json.loads(v) for k, v in f.store.data.items() if k.endswith("/" + name)]
                            assert report["issues" if structural else "editorial_issues"]
                            assert report["editorial_attempts"] == 3
                            assert report["patch_retry"]["status"] == "exhausted"
                            assert report["patch_retry"]["operations"] == steps[:2]
                            assert report["patch_retry"]["reason"] == "editorial_patch_invalid"
                            evidence, = [json.loads(v) for k, v in f.store.data.items() if "/diagnostics/" in k]
                            assert evidence["reason"] == str(exc) and evidence["attempt"] == 3, evidence
                            assert evidence["patch_retry"] == report["patch_retry"]
                    else:
                        assert case in ("legacy", "recovered", "new-finding"), (case, f.sent)
                        approved.assert_called_once()
                        pin = json.loads(f.store.data[prefix + "inputs/editorial-selection.json"])
                        corrected = article(channel) if structural else article(channel).replace(before, after)
                        assert pin["text_sha256"] == digest(corrected)
                        assert pin["attempt"] == (0 if structural else int(good[-1]))
                sent = {s for _, s in f.sent if s.startswith(lane + "-correction-") and not s.endswith("-qa")}
                assert sent == set(steps[:3 if previous or case == "new-finding" else 2]), (case, sent)
                fingerprints = [json.loads(f.store.data[prefix + f"requests/{step}.json"])["fingerprint"]
                                for step in steps[:2]]
                assert fingerprints[0] == fingerprints[1]
                assert prefix + "delivery/manifest.json" not in f.store.data
                records = {k: v for k, v in f.store.data.items() if "/requests/" in k or "/inputs/" in k}
                if replay:
                    assert snapshot == (records, f.sent)
                snapshot = records, set(f.sent)

    for lane in ("edit", "audit"):
        for channel in CHANNELS:
            for case in ("empty", "missing", "recovered"):
                check(channel, lane, case)
        for case in ("legacy", "mismatch", "missing-reply", "later-marker"):
            check("science", lane, case)
    check("science", "audit", "new-finding")


def verify_patch_batch():
    from dataclasses import replace
    from tests.test_editorial_zen_parallel import Provider, synthetic_setup

    def scenario(f, stack, scope, articles, review_step):
        key = articles["science"]
        steps = [f"audit-correction-{n}" for n in range(2, 6)]
        grants = tuple(replace(g, steps=g.steps.union(steps)) if g.article == key else g for g in scope.grants)
        p = Provider(f, replace(scope, grants=grants), CHANNELS)
        f.replies.update(dict.fromkeys(steps, {"patches": []}))
        transport = f.transport

        def inject(path, token, body=None, **options):
            result = transport(path, token, body, **options)
            if body is not None:
                ch, operation = f.operation.get()
                if ch == "science" and operation == "editorial_and_image_plan":
                    result["choices"][0]["message"]["content"] = json.dumps({**audit(ch), "issues": ["Уточнить призыв."]})
                if uncertain and operation == steps[1]:
                    del result["usage"]
            return result

        stack.enter_context(patch.object(f, "transport", new=inject))
        result = p.run()
        assert not any("/delivery/" in name or "telegram" in name for name in f.store.data)
        assert [s for s in steps if ("science", s) in f.sent] == steps[:2]
        if uncertain:
            assert result[key] == "shared_stop:provider_usage_unavailable"
            assert p.current == key + "/" + steps[1] and p.current not in p.closed
            with unittest.TestCase().assertRaisesRegex(core.CoreBlocked, "batch_unsettled"):
                p.run()
        else:
            assert result == {a: "qwen_text_or_source_qa_failed" if a == key else "sealed" for a in articles.values()}
            assert p.current is None and p.claims == p.closed
            frozen = dict(f.store.data), list(p.claims), p.headroom
            p.barrier = None
            assert p.run() == result and frozen == (f.store.data, p.claims, p.headroom)

    for uncertain in (False, True):
        synthetic_setup(Fixture, Store, JOB, CHANNELS, scenario)


def verify_visible_recheck():
    """Changing the raw Markdown need not change the text sent to the auditor."""
    from src.editorial_zen_executor import Pause, Session

    def visible(text):
        return review.canonical(review.parse_article(text))

    step = "audit-correction-2"
    for channel in CHANNELS:
        key = f"{JOB}/{channel}/1"
        prefix = "articles/" + digest(key) + "/"
        for mode in ("unchanged", "changed", "settled", "mismatch", "pending", "ledger", "later", "cycle"):
            f = Fixture()
            before = "Подпишитесь на"
            after = "Подпишитесь сегодня на" if mode in ("changed", "cycle") else "Подпишитесь\nна"
            original = article(channel)
            edited = original.replace(before, after)
            assert original != edited
            assert (visible(original) == visible(edited)) == (mode not in ("changed", "cycle"))
            issues = ["Уточнить призыв."]
            if mode == "cycle":
                issues.append("Проверить концовку.")
                f.replies["audit-correction-3"] = {"patches": [{"before": after, "after": before}]}
                f.replies["audit-correction-3-qa"] = audit(channel)
            f.replies["editorial_and_image_plan"] = {**audit(channel), "issues": issues}
            f.replies[step] = {"patches": [{"before": before, "after": after}]}
            f.replies[step + "-qa"] = {**audit(channel), "issues": issues[1:]}
            with ExitStack() as stack:
                f.install(stack)
                if mode in ("settled", "mismatch"):
                    # Simulate an old, completed check, interrupted after selection.
                    with patch.object(Session, "skip_repeated_text_review", return_value=False), \
                            patch.object(Session, "approve_visual_plan", side_effect=Pause("interrupted")):
                        f.run(channel, target="visual_plan")
                    if mode == "mismatch":
                        path = prefix + "requests/" + step + "-qa.json"
                        answer = json.loads(f.store.data[path])
                        f.store.data[path] = pipeline.json_bytes({**answer, "fingerprint": "0" * 64})
                    saved = {k: v for k, v in f.store.data.items() if "/requests/" in k or "/inputs/" in k}
                if mode in ("pending", "ledger", "later"):
                    # A marker or an outstanding hold must not become a local rejection.
                    save = Session.evidence
                    charge = key + "/" + step + "-qa-length-retry"

                    def partial(session, name, data):
                        save(session, name, data)
                        if name != f"{channel}/deepseek-{step}.md":
                            return
                        if mode == "pending":
                            f.store.data[prefix + "requests/" + step + "-qa.generation.json"] = b"pending"
                        elif mode == "later":
                            f.store.data[prefix + "requests/audit-correction-4.claudy-before.json"] = b"pending"
                        elif not f.cloud.access(lambda c: c.checked_spend(charge)):
                            f.cloud.access(lambda c: c.reserve_call(
                                charge, key, "visual_plan", "required_check", "0.001"), change=True)

                    stack.enter_context(patch.object(Session, "evidence", new=partial))
                for replay in (False, True):
                    try:
                        with patch.object(Session, "approve_visual_plan", side_effect=Pause("verified")) as approve:
                            f.run(channel, target="visual_plan")
                    except (core.CoreBlocked, pipeline.UnsafeToTest) as exc:
                        assert mode not in ("changed", "settled")
                        if mode == "mismatch":
                            assert str(exc) == "paid_checkpoint_input_changed", (mode, str(exc))
                        elif mode in ("pending", "ledger", "later"):
                            assert str(exc) == "editorial_recheck_history_incomplete", (mode, str(exc))
                        else:
                            assert str(exc) == "qwen_text_or_source_qa_failed", (mode, str(exc))
                            reports = [json.loads(v) for k, v in f.store.data.items()
                                       if "/reports/" in k and "/audit-correction-" in k and k.endswith("-qa.json")]
                            assert reports[-1]["issues"] == ["editorial_audit_text_repeated"]
                            assert reports[-1]["canonical_sha256"] == digest(visible(original))
                        approve.assert_not_called()
                        if mode != "mismatch":
                            assert prefix + "inputs/editorial-selection.json" not in f.store.data
                    else:
                        assert mode in ("changed", "settled"), (channel, mode, sorted(f.sent))
                        approve.assert_called_once()
                        pin = json.loads(f.store.data[prefix + "inputs/editorial-selection.json"])
                        assert pin["attempt"] == 2 and pin["text_sha256"] == digest(edited)
                    expected = {step}
                    if mode in ("changed", "settled", "mismatch", "cycle"):
                        expected.add(step + "-qa")
                    if mode == "cycle":
                        expected.add("audit-correction-3")
                    assert {s for _, s in f.sent if s.startswith("audit-correction-")} == expected
                    assert prefix + "delivery/manifest.json" not in f.store.data
                    records = {k: v for k, v in f.store.data.items() if "/requests/" in k or "/inputs/" in k}
                    if mode in ("settled", "mismatch"):
                        assert records == saved
                    if replay:
                        assert frozen == (records, f.sent)
                    frozen = records, set(f.sent)


def verify_correction_base():
    from src.editorial_zen_executor import Pause, Session

    def legacy(text, story, checks, issues, *unused):
        return text, story, checks, issues

    for channel, mode in (("cinema", "carried"), ("legends", "legacy"), ("science", "mismatch")):
        f = Fixture()
        original = "**" + NOUNS[channel].split()[1].title() + " на рассвете**"
        rejected = "**Финал-крючок**"
        corrected = original.replace("рассвете", "закате")
        f.replies["editorial_and_image_plan"] = {**audit(channel), "issues": ["Уточнить первый подзаголовок."]}
        f.replies["audit-correction-2"] = {"patches": [{"before": original, "after": rejected}]}
        f.replies["audit-correction-3"] = {"patches": [
            {"before": original if mode == "legacy" else rejected, "after": corrected}]}
        f.replies["audit-correction-3-qa"] = audit(channel)
        prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
        with ExitStack() as stack:
            f.install(stack)
            # Stop after the selection is stored but before the stage is committed.
            carry = legacy if mode == "legacy" else pipeline.carry_correction
            with patch.object(pipeline, "carry_correction", carry), patch.object(
                    Session, "approve_visual_plan", side_effect=Pause("fixture interrupted")):
                f.run(channel, target="visual_plan")
            assert json.loads(f.store.data[prefix + "inputs/editorial-selection.json"])["attempt"] == 3
            if mode == "mismatch":
                key = prefix + "requests/audit-correction-3.json"
                saved = json.loads(f.store.data[key])
                f.store.data[key] = pipeline.json_bytes({**saved, "fingerprint": "0" * 64})
            frozen = {k: v for k, v in f.store.data.items() if "/requests/" in k or "/inputs/" in k}
            sent = set(f.sent)
            with patch.object(Session, "approve_visual_plan", side_effect=Pause("fixture verified")) as approve:
                try:
                    f.run(channel, target="visual_plan")
                except (core.CoreBlocked, pipeline.UnsafeToTest) as exc:
                    assert mode == "mismatch" and str(exc) == "paid_checkpoint_input_changed"
                    approve.assert_not_called()
                else:
                    assert mode != "mismatch"
                    approve.assert_called_once()
                    assert corrected.strip("*") in approve.call_args.args[0]
            assert f.sent == sent
            assert all(f.store.data[k] == v for k, v in frozen.items())


def verify_closed_pixel_review():
    from src.editorial_zen_executor import Session

    f = Fixture()
    f.bad_score = False
    channel = "legends"
    article_id = f"{JOB}/{channel}/1"
    prefix = "articles/" + digest(article_id) + "/"
    step = "image-01-attempt-1-qas"
    previous = Session.closed_without_response
    replacement = jpg(129)
    f.images[digest(images.decode_candidate(replacement)[0].tobytes())] = (channel, 1)
    original = f.raw[channel][1]

    def closed(session, operation):
        if operation == step and f.raw[channel][1] == original:
            # Synthetic owner reconciliation of an unavailable QA result.
            def hold(c):
                request = article_id + "/" + step
                c.reserve_call(request, article_id, "images", "required_check", 1)
                c.retain_bounded_uncertain(request, 1, "a" * 64)
            f.cloud.access(hold, change=True)
            f.raw[channel][1] = replacement
        return previous(session, operation)

    with ExitStack() as stack:
        f.install(stack)
        with patch.object(Session, "closed_without_response", closed):
            f.run(channel, target="qa")
        denied = Mock(side_effect=AssertionError("paid work in package-only replay"))
        pin = prefix + f"inputs/closed-review-{step}.json"
        ref = json.loads(f.store.data[pin])
        base = "legends/attempts/image-01-attempt-1"
        direct = prefix + base + "-qa.json"
        report = prefix + f"reports/{ref['sha256']}/" + base + "-qa.json"
        frozen = f.store.data.copy()
        assert direct not in frozen and digest(frozen[report]) == ref["sha256"]
        assert json.loads(frozen[report])["original_sha256"] == digest(original)
        assert json.loads(frozen[prefix + "accepted/1.json"])["original_sha256"] == digest(replacement)

        for case in ("no-pin", "no-report", "damaged", "foreign", "changed-attempt", "changed-bytes",
                     "ambiguous", "selected", "legacy", "intact"):
            f.store.data = frozen.copy()
            data = f.store.data
            if case in ("no-pin", "legacy"):
                del data[pin]
            if case == "legacy":
                data[direct] = data[report]
            if case == "no-report":
                del data[report]
            if case == "damaged":
                data[report] += b" "
            if case == "foreign":
                data[pin] = pipeline.json_bytes({**ref, "operation": "another/legends/1/" + step})
            if case == "changed-attempt":
                data[prefix + base + ".json"] = b"{}"
            if case == "changed-bytes":
                data[prefix + base + ".jpeg"] = replacement
            if case == "ambiguous":
                data[direct] = b"{}"
            if case == "selected":
                # Even a matching pointer and raw attempt cannot excuse missing
                # QA for pixels that were actually used by the package.
                for path in (report, prefix + base + ".json"):
                    data[path] = pipeline.json_bytes({**json.loads(data[path]), "original_sha256": digest(replacement)})
                data[prefix + base + ".jpeg"] = replacement
                sha = digest(data[report])
                data[pin] = pipeline.json_bytes({**ref, "sha256": sha})
                data[report.replace(ref["sha256"], sha)] = data[report]
            before = data.copy()
            try:
                execute(f.cloud, article_id, "fixture", target="package", transport=denied,
                        balance=denied, guard=lambda *_: 0, account=denied, claudy=denied)
            except core.CoreBlocked as exc:
                assert case not in ("intact", "legacy") and str(exc) == "package_required_reply_missing", (case, str(exc))
                assert prefix + "delivery/manifest.json" not in f.store.data
            else:
                assert case in ("intact", "legacy") and prefix + "delivery/manifest.json" in f.store.data
            denied.assert_not_called()
            assert all(f.store.data.get(k) == value for k, value in before.items() if k.startswith(prefix))


def verify_package_replay():
    from src.editorial_routerai_receipts import reply_proof
    from src.editorial_zen_executor import Session
    from tests.test_editorial_claudy_executor import FakeClaudy, T0, counter

    for channel in CHANNELS:
        mixed = channel == "science"
        f = Fixture(claudy_edit=mixed)
        f.bad_score = False
        key = f"{JOB}/{channel}/1"
        root = "articles/" + digest(key) + "/"
        history, paths = {}, []
        original = Session.pass_stage

        def freeze(session, stage, *args, **kwargs):
            original(session, stage, *args, **kwargs)
            if stage == "edit" and channel == "legends":
                # An unselected lost correction is neither a bill nor a repeat.
                def lost(c):
                    op = key + "/audit-correction-2"
                    c.reserve_call(op, key, "visual_plan", "required_correction", 1)
                    c.retain_bounded_uncertain(op, 1, "a" * 64)
                f.cloud.access(lost, change=True)
            if stage in ("images", "qa"):
                history[stage] = f.store.data.copy()

        def tracked(path, token, body=None, **options):
            paths.append(path)
            if "on_generation_id" in options:
                options["on_generation_id"]("rai-fixture-" + f.operation.get()[1])
            return f.transport(path, token, body, **options)

        def files():
            return {name: digest(data) for name, data in f.store.data.items() if name.startswith(root + "delivery/")}

        def billing(c):
            return list(map(tuple, c.db.execute("SELECT * FROM spend ORDER BY id"))), c.snapshot()["budget"]

        with ExitStack() as stack:
            f.install(stack)
            # ZIP and DOCX encode local timestamps; compare actual bytes at the same time.
            stack.enter_context(patch("time.time", return_value=1796126400.0))
            # A target of "package" alone never suppresses discovery or balance checks.
            if channel == "cinema":
                fresh = f.store.data.copy()
                for missing, credit, reason in ((True, 1000, "required_model_missing_in_catalog"),
                                                (False, 0, "routerai_balance_insufficient")):
                    f.store.data = fresh.copy()
                    transport = Mock(return_value={"data": []}) if missing else Mock(wraps=f.transport)
                    balance = Mock(return_value=credit)
                    try:
                        execute(f.cloud, key, "fixture", target="package", transport=transport, balance=balance,
                                guard=lambda *_: 0, account=Mock(side_effect=AssertionError))
                    except core.CoreBlocked as exc:
                        assert str(exc) == reason
                    else:
                        raise AssertionError(reason)
                    assert transport.call_count == 1 and transport.call_args.args[0] == "/models"
                    assert balance.call_count == int(not missing) and not f.sent
                f.store.data = fresh

            provider = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("100.05", T0 + 9000)])
            provider.reply["content"][0]["text"] = article(channel)
            with patch.object(Session, "pass_stage", new=freeze):
                execute(f.cloud, key, "fixture", transport=tracked, balance=lambda _: 1000,
                        guard=lambda *_: 0, account=lambda *a, **k: {}, claudy=provider)
            assert paths.count("/models") == 1 and provider.sends == int(mixed)
            direct = files()
            assert len(direct) == 4
            cases = ["intact", "missing", "bounded", "header", "amount", "changed-input", "earlier"]
            if mixed:
                cases += ["settlement", "counter"]
            for case in cases:
                f.store.data = history["images" if case == "earlier" else "qa"].copy()
                assert not files()
                requests = root + "requests/"
                step = "article_visual_review"
                reply = requests + step + ".json"
                if case in ("missing", "bounded"):
                    del f.store.data[reply]
                if case == "earlier":
                    del f.store.data[requests + "draft.json"]
                if case == "header":
                    del f.store.data[requests + "image-00-attempt-1-qas.generation.json"]
                if case == "settlement":
                    del f.store.data[requests + "edit.claudy-settlement.json"]
                if case == "counter":
                    f.store.data[requests + "edit.claudy-after.json"] = b"{"
                if case in ("amount", "bounded"):
                    def change(c):
                        with c.db:
                            c.db.execute("UPDATE spend SET actual=? WHERE id=?",
                                         (None if case == "bounded" else "0.12", key + "/" + step))
                        if case == "bounded":
                            c.retain_bounded_uncertain(key + "/" + step, "0.0001", "b" * 64)
                    f.cloud.access(change, change=True)
                if case == "changed-input":
                    # A self-consistent receipt for a different request is still wrong.
                    header = requests + step + ".generation.json"
                    saved, gen = (json.loads(f.store.data[k]) for k in (reply, header))
                    saved["fingerprint"] = gen["fingerprint"] = "0" * 64
                    saved.update(reply_proof(key + "/" + step, saved["requestModel"], gen["fingerprint"],
                                             saved["answer"], gen["generationId"]))
                    f.store.data[reply], f.store.data[header] = map(pipeline.json_bytes, (saved, gen))

                def evidence():
                    return {k: v for k, v in f.store.data.items() if k.startswith((requests, root + "inputs/"))}

                frozen = evidence(), f.cloud.access(billing)
                denied = Mock(side_effect=AssertionError("unexpected provider or billing call"))
                with ExitStack() as blocked:
                    for obj, field in ((core.Core, "settle"), (core.Core, "reserve_call"), (pipeline, "commons_photos"),
                                       (pipeline, "film_evidence"), (pipeline, "request"), (review, "request")):
                        blocked.enter_context(patch.object(obj, field, new=denied))
                    try:
                        execute(f.cloud, key, "fixture", target="package", transport=denied, balance=denied,
                                guard=lambda *_: 0, account=denied, claudy=Mock(send=denied, counter=denied))
                    except (core.CoreBlocked, pipeline.UnsafeToTest) as exc:
                        assert case != "intact" and not files(), (channel, case, str(exc))
                        expected = {"bounded": "package_required_reply_missing", "missing": "package_required_reply_missing",
                                    "earlier": "article_parent_reply_missing", "changed-input": "paid_checkpoint_input_changed"}
                        assert str(exc) == expected.get(case, "package_receipt_invalid"), (case, str(exc))
                    else:
                        assert case == "intact" and files() == direct, (channel, case)
                        assert f.cloud.access(lambda c: c.article_work(key)[1]) is None
                denied.assert_not_called()
                assert frozen == (evidence(), f.cloud.access(billing))


def verify_legends_verdict():
    channel = "legends"
    note = "Отсутствуют существенные проблемы, мешающие публикации в жанре художественной городской мистики."
    assert not pipeline.legends_clear_verdict("cinema", [note])
    assert not pipeline.legends_clear_verdict("science", [note])
    assert not pipeline.legends_clear_verdict(channel, [note + " "])
    prefix = "articles/" + digest(f"{JOB}/{channel}/1") + "/"
    for case in ("positive", "mixed", "paid"):
        f = Fixture()
        f.bad_score = False
        issues = [note, "Уточнить призыв."] if case == "mixed" else [note]
        f.replies["editorial_and_image_plan"] = {**audit(channel), "issues": issues}
        if case != "positive":
            f.replies["audit-correction-2"] = {"patches": [
                {"before": "Подпишитесь на", "after": "Подпишитесь сегодня на"}]}
            f.replies["audit-correction-2-qa"] = {**audit(channel), "issues": [note] if case == "mixed" else []}
        with ExitStack() as stack:
            f.install(stack)
            if case == "paid":
                # The legacy path bought a correction even for the positive
                # verdict. Reproduce that settled selection before replay.
                with patch.object(pipeline, "legends_clear_verdict", return_value=False):
                    f.run(channel, target="visual_plan")
                assert (channel, "audit-correction-2-qa") in f.sent
            frozen = {k: v for k, v in f.store.data.items() if "/requests/" in k or k.endswith("editorial-selection.json")}
            f.run(channel, target="package")
            f.verify(channel)
            assert all(f.store.data[k] == v for k, v in frozen.items())
            assert ((channel, "audit-correction-2") in f.sent) == (case != "positive")
            selection = json.loads(f.store.data[prefix + "inputs/editorial-selection.json"])
            assert selection["attempt"] == (0 if case == "positive" else 2)
            raw = f.store.data[prefix + channel + "/qwen-visual-plan.json"]
            assert digest(raw) == selection["audit_sha256"]
            assert json.loads(raw)["issues"] == ([] if case == "paid" else [note])
            seal = json.loads(f.store.data[prefix + "delivery/manifest.json"])
            text = json.loads(f.store.data[prefix + "reports/" + seal["text_qa_sha256"] + "/legends/text-qa.json"])
            assert text["editorial_issues"] == []
            assert text["editorial_verdict"] == (None if case == "paid" else note)


if __name__ == "__main__":
    forbidden = install_isolation()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from src import editorial_archive as archive, editorial_cinema as cinema, editorial_images as images
    from src import editorial_review as review, editorial_routerai_two_articles as pipeline
    from src import editorial_subscription as subscription, editorial_visual_matching as visual, editorial_zen_core as core
    from src.editorial_ai_check import MODEL_A
    from src.editorial_http import Blocked
    from src.editorial_memory import digest
    from src.editorial_publish import verified_package
    from src.editorial_zen_cloud import CloudCore
    from src.editorial_zen_executor import MeteredRouter, execute
    from tests.test_editorial_cinema_sources import ONE, jpg, private_entry
    from tests.test_editorial_zen_executor import Store

    if sys.argv[1:] == ["legends-pilot"]:
        from scripts.zen_private_batch_offline import clean_environment
        from tests.test_editorial_legends_rehearsal import verify_storyboards
        if not clean_environment():
            raise SystemExit(1)
        verify_storyboards(Fixture, Store, JOB, CHANNELS, paragraph, subscription.CHANNELS["legends"])
        assert not forbidden
        print("legends pilot verified")
        sys.exit(0)

    if len(sys.argv) == 3 and sys.argv[1] == "legends-exact-sibling":
        from scripts.zen_private_batch_offline import clean_environment
        from tests.test_editorial_legends_exact_sibling import verify_exact_sibling
        if not clean_environment():
            raise SystemExit(1)
        verify_exact_sibling(Fixture, JOB, sys.argv[2])
        assert not forbidden
        print("legends exact sibling verified")
        sys.exit(0)

    if sys.argv[1:] in (["legends-accepted-placement"], ["legends-accepted-placement", "terminal"]):
        from scripts.zen_private_batch_offline import clean_environment
        from tests.test_editorial_legends_accepted_placement import verify_restored_gallery, verify_terminal
        if not clean_environment():
            raise SystemExit(1)
        if sys.argv[-1] == "terminal":
            result = verify_terminal(Fixture, JOB)
            assert not forbidden
            print(json.dumps({**result, "externalRequests": len(forbidden)}, ensure_ascii=False))
        else:
            verify_restored_gallery(Fixture, JOB)
            assert not forbidden
            print("legends accepted placement verified")
        sys.exit(0)

    if sys.argv[1:] == ["legends-contact-sheet"]:
        from scripts.zen_private_batch_offline import clean_environment
        from tests.test_editorial_legends_contact_sheet import verify_contact_sheet_review
        if not clean_environment():
            raise SystemExit(1)
        verify_contact_sheet_review(Fixture, JOB, article, paragraph)
        assert not forbidden
        print("legends contact sheet verified")
        sys.exit(0)

    if sys.argv[1:] == ["legends-archive-resume"]:
        from scripts.zen_private_batch_offline import clean_environment
        from tests.test_editorial_legends_archive_resume import verify_archive_resume
        if not clean_environment():
            raise SystemExit(1)
        verify_archive_resume(Fixture, JOB)
        assert not forbidden
        print("legends archive resume verified")
        sys.exit(0)

    if sys.argv[1:] == ["legends-resume-gallery"]:
        from scripts.zen_private_batch_offline import clean_environment
        from tests.test_editorial_legends_resume_gallery import verify_resume_gallery
        if not clean_environment():
            raise SystemExit(1)
        verify_resume_gallery(Fixture, JOB)
        assert not forbidden
        print("legends gallery resume verified")
        sys.exit(0)

    if (len(sys.argv) == 3 and sys.argv[1] == "legends-repeat"
            and sys.argv[2] in ("pixels", "history", "legacy", "parity")):
        from scripts.zen_private_batch_offline import clean_environment
        from tests.test_editorial_legends_repeat import verify_paid_replay, verify_payload_parity, verify_repeats
        if not clean_environment():
            raise SystemExit(1)
        if sys.argv[2] == "legacy":
            verify_paid_replay(Fixture, JOB)
        elif sys.argv[2] == "parity":
            verify_payload_parity(Fixture, JOB)
        else:
            verify_repeats(Fixture, JOB, sys.argv[2])
        assert not forbidden
        print("legends repeats verified")
        sys.exit(0)

    if sys.argv[1:] == ["private-offline"]:
        from scripts.zen_private_batch_offline import clean_environment
        from tests.test_editorial_zen_parallel import rehearse
        if not clean_environment():
            raise SystemExit(1)
        report = rehearse(Fixture, Store, JOB, CHANNELS)
        if forbidden:
            raise SystemExit(1)
        print(json.dumps({**report, "externalRequests": len(forbidden)}, sort_keys=True))
        sys.exit(0)

    if sys.argv[1:] == ["dispatch-fence"]:
        from scripts.zen_private_batch_offline import clean_environment
        from tests.test_editorial_zen_dispatch_fence import verify_cut
        if not clean_environment():
            raise SystemExit(1)
        verify_cut(Fixture, Store, JOB, CHANNELS)
        assert not forbidden
        print("synthetic dispatch fence verified")
        sys.exit(0)

    if sys.argv[1:] == ["pair-guard"]:
        from tests.test_editorial_zen_pair_guard import verify_pair
        verify_pair(Fixture, Store, JOB, CHANNELS)
        assert not forbidden
        print("private pair verified")
        sys.exit(0)

    if sys.argv[1:] == ["private-batch"]:
        from tests.test_editorial_zen_parallel import verify_batches
        verify_batches(Fixture, JOB, CHANNELS)
        assert not forbidden
        print("private batch verified")
        sys.exit(0)

    if sys.argv[1:] == ["package-replay"]:
        verify_package_replay()
        verify_closed_pixel_review()
        assert not forbidden
        print("package receipts verified")
        sys.exit(0)

    if sys.argv[1:] == ["cinema-intro-contract"]:
        verify_cinema_intro_contract()
        assert not forbidden
        print("intro contract verified")
        sys.exit(0)
    if sys.argv[1:] == ["cinema-intro-retry"]:
        verify_cinema_intro_retry()
        assert not forbidden
        print("intro retry verified")
        sys.exit(0)

    if sys.argv[1:] == ["invalid-patch-retry"]:
        verify_invalid_patch_retry()
        verify_patch_batch()
        assert not forbidden
        print("patch retry verified")
        sys.exit(0)

    if sys.argv[1:] == ["visible-recheck"]:
        verify_visible_recheck()
        assert not forbidden
        print("same text stopped")
        sys.exit(0)

    if sys.argv[1:] == ["correction-base"]:
        verify_correction_base()
        assert not forbidden
        print("correction bases verified")
        sys.exit(0)

    if sys.argv[1:] == ["ambiguous-image"]:
        verify_ambiguous_image()
        verify_partial_feature_decisions()
        verify_legends_feature_supplement()
        verify_repeat_unreadable()
        assert not forbidden
        print("ambiguous image stopped")
        sys.exit(0)

    if sys.argv[1:] == ["ambiguous-patch"]:
        verify_ambiguous_patch()
        assert not forbidden
        print("ambiguous patches stopped")
        sys.exit(0)

    if sys.argv[1:] == ["legends-verdict"]:
        verify_legends_verdict()
        assert not forbidden
        print("legends verdict verified")
        sys.exit(0)

    fixture = Fixture()
    with ExitStack() as stack:
        fixture.install(stack)
        rows = []
        for channel in CHANNELS:
            if channel == "legends":
                fixture.retry_bad_score()
            elif channel == "science":
                fixture.run(channel, target="images")
                # Losing the photo catalogue now must not stop QA or packaging.
                with patch.object(pipeline, "commons_photos", side_effect=AssertionError("repeat lookup")) as search:
                    fixture.reject_bad_provenance_before_spend()
                    fixture.run(channel, target="qa")
                    fixture.run(channel, target="package")
                    search.assert_not_called()
            else:
                fixture.resume_after_review(channel)
            rows.extend(fixture.verify(channel))
        for field in ("sha256", "original_sha256", "perceptual_hash"):
            assert len({row[field] for row in rows}) == 21
        frozen = dict(fixture.store.data), set(fixture.sent)
        for channel in reversed(CHANNELS):
            fixture.run(channel)
        assert frozen == (fixture.store.data, fixture.sent)
    assert not forbidden, forbidden
    print("three synthetic packages verified")
