"""Synthetic evidence for the scoped storage and visual optimizations."""
import base64
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.editorial_zen_cloud import GitHubStore, CoreBlocked, blob_sha, REPO, ROOT, STATE
from src.editorial_visual_matching import cgroup_headroom


class StorageVisualPerformanceTest(unittest.TestCase):
    def store(self):
        with patch.dict(os.environ, {"ZEN_CORE_PROFILE": "true"}):
            return GitHubStore("synthetic-token")

    def test_known_immutable_requires_fresh_privacy_and_metadata(self):
        store = self.store()
        data = b"exact fixture"
        name = "articles/example/accepted/1.json"
        path = ROOT + "/" + name
        sha = blob_sha(data)
        private = {"full_name": REPO, "visibility": "private", "private": True}
        obj = {"path": path, "sha": sha, "size": len(data)}
        store.api = Mock(side_effect=[private, {"content": obj}, private, obj])
        store.immutable(name, data)
        store.immutable(name, data)
        self.assertEqual(store.api.call_count, 4)
        self.assertEqual(sum(call.args[0] == "" for call in store.api.call_args_list), 2)
        self.assertEqual(sum(len(call.args) > 1 for call in store.api.call_args_list), 1)
        store.api.reset_mock()
        store.api.side_effect = [{"full_name": REPO, "visibility": "public", "private": False}]
        with self.assertRaisesRegex(CoreBlocked, "cloud_repository_not_private"):
            store.immutable(name, data)
        self.assertEqual(store.api.call_count, 1)
        store.api.side_effect = [private, {**obj, "sha": "a" * 40}]
        with self.assertRaisesRegex(CoreBlocked, "cloud_immutable_artifact_conflict"):
            store.immutable(name, data)

    def test_deleted_immutable_is_recreated_and_ledger_never_shortcut(self):
        store = self.store()
        data = b"fixture"
        name = "articles/example/artifact.json"
        sha = blob_sha(data)
        store.write = Mock()
        store._metadata = Mock(return_value=None)
        store.immutable(name, data)
        store.immutable(name, data)
        self.assertEqual(store.write.call_count, 2)
        store._metadata.assert_called_once_with(name)
        store._metadata.reset_mock()
        store.immutable(STATE, data)
        store.immutable(STATE, data)
        store._metadata.assert_not_called()
        self.assertNotIn(STATE, store._verified_immutable)

    def test_large_ledger_reuses_only_verified_git_bytes_at_fresh_revision(self):
        store = self.store()
        data = b"x" * 1_100_000
        changed = b"y" + data[1:]
        private = {"full_name": REPO, "visibility": "private", "private": True}
        metadata = {"path": ROOT + "/" + STATE, "type": "file", "encoding": "none",
                    "size": len(data), "sha": blob_sha(data), "content": ""}
        other = {**metadata, "sha": blob_sha(changed)}
        payload = {"content": base64.b64encode(data).decode()}
        new = {"content": base64.b64encode(changed).decode()}
        store.api = Mock(side_effect=[private, metadata, payload, private, metadata, private, other, new])
        self.assertEqual(store.read(STATE), (data, metadata["sha"]))
        self.assertEqual(store.read(STATE), (data, metadata["sha"]))
        self.assertEqual(store.read(STATE), (changed, other["sha"]))
        route = "/contents/" + ROOT + "/" + STATE + "?ref=main"
        self.assertEqual([call.args[0] for call in store.api.call_args_list], [
            "", route, "/git/blobs/" + metadata["sha"], "", route, "", route, "/git/blobs/" + other["sha"]])
        # A bad cached byte string is no more trustworthy than a bad GET.
        store._ledger_blob = (*store._ledger_blob[:3], data)
        store.api.side_effect = [private, other]
        with self.assertRaisesRegex(CoreBlocked, "cloud_artifact_integrity_failed"):
            store.read(STATE)
        self.assertIsNone(store._ledger_blob)
        store.api.side_effect = [private, other, payload]
        with self.assertRaisesRegex(CoreBlocked, "cloud_artifact_integrity_failed"):
            store.read(STATE)
        self.assertIsNone(store._ledger_blob)

    def test_large_ledger_checks_live_authority_invalidates_on_miss_and_keeps_writes_live(self):
        from src.editorial_zen_cloud import Conflict

        store = self.store()
        data = b"d" * 1_048_577
        private = {"full_name": REPO, "visibility": "private", "private": True}
        metadata = {"path": ROOT + "/" + STATE, "type": "file", "encoding": "none",
                    "size": len(data), "sha": blob_sha(data), "content": ""}
        payload = {"content": base64.b64encode(data).decode()}

        def cold():
            store.api = Mock(side_effect=[private, metadata, payload])
            self.assertEqual(store.read(STATE)[0], data)
            self.assertEqual(store.api.call_count, 3)

        cold()
        store.token = "different-test-scope"
        cold()
        store.branch = "another"
        cold()
        for action, replies, reason in (
                (lambda: store.read(STATE), [{**private, "private": False}], "cloud_repository_not_private"),
                (lambda: store.read(STATE), [private, {**metadata, "size": len(data) + 1}],
                 "cloud_artifact_integrity_failed"),
                (lambda: store.read(STATE), [private, {**metadata, "path": "other"}],
                 "cloud_artifact_metadata_invalid"),
                (lambda: store.write(STATE, data, None), [{**private, "private": False}],
                 "cloud_repository_not_private"),
                (lambda: store.write(STATE, data, metadata["sha"]), [private, Conflict("conflict")], "conflict")):
            store.api = Mock(side_effect=replies)
            with self.assertRaisesRegex(CoreBlocked, reason):
                action()
            self.assertEqual(store.api.call_count, len(replies))
            cold()
        store.api = Mock(side_effect=[private, None])
        self.assertEqual(store.read(STATE), (None, None))
        cold()
        store.api = Mock(side_effect=[private, {"content": metadata}])
        self.assertEqual(store.write(STATE, data, metadata["sha"]), metadata["sha"])
        self.assertEqual(store.api.call_args.args[1]["sha"], metadata["sha"])
        cold()

    def test_read_overlapping_write_never_installs_stale_bytes_or_bypasses_cas(self):
        from src.editorial_zen_cloud import StorageUnavailable

        store = self.store()
        data = b"d" * 1_048_577
        private = {"full_name": REPO, "visibility": "private", "private": True}
        metadata = {"path": ROOT + "/" + STATE, "type": "file", "encoding": "none",
                    "size": len(data), "sha": blob_sha(data), "content": ""}
        payload = {"content": base64.b64encode(data).decode()}
        calls = []
        def stale_blob(path, *args, **kwargs):
            calls.append(path)
            if not path:
                return private
            if args:
                self.assertEqual(args[0]["sha"], metadata["sha"])
                return {"content": metadata}
            if path.startswith("/git/blobs/"):
                store.write(STATE, data, metadata["sha"])
                return payload
            return metadata
        store.api = stale_blob
        self.assertEqual(store.read(STATE)[0], data)
        self.assertEqual(len(calls), 5)
        self.assertIsNone(store._ledger_blob)

        def uncertain_write(path, *args, **kwargs):
            if not path:
                return private
            if args:
                self.assertEqual(args[0]["sha"], metadata["sha"])
                self.assertEqual(store.read(STATE)[0], data)
                raise StorageUnavailable("uncertain")
            return payload if path.startswith("/git/blobs/") else metadata
        store.api = uncertain_write
        with self.assertRaisesRegex(StorageUnavailable, "uncertain"):
            store.write(STATE, data, metadata["sha"])
        self.assertIsNone(store._ledger_blob)
        store.api = Mock(side_effect=[private, metadata, payload])
        store.read(STATE)
        self.assertEqual(store.api.call_count, 3)
        def changed(path, **kwargs):
            if not path:
                return private
            store.branch = "other"
            return metadata
        store.api = changed
        with self.assertRaisesRegex(CoreBlocked, "cloud_read_scope_changed"):
            store.read(STATE)
        self.assertIsNone(store._ledger_blob)

    def test_ledger_reuse_requires_profile_and_does_not_hide_inline_bytes_or_cross_paths(self):
        data = b"z" * 1_100_000
        private = {"full_name": REPO, "visibility": "private", "private": True}
        metadata = {"path": ROOT + "/" + STATE, "type": "file", "encoding": "none",
                    "size": len(data), "sha": blob_sha(data), "content": ""}
        payload = {"content": base64.b64encode(data).decode()}
        for name, profile, limit in ((STATE, False, 2_000_000), ("other.bin", True, 2_000_000),
                                     (STATE, True, len(data)-1)):
            with patch.dict(os.environ, {"ZEN_CORE_PROFILE": str(profile).lower()}), \
                    patch("src.editorial_zen_cloud.MAX_LEDGER_REUSE", limit):
                store = GitHubStore("test")
                store.api = Mock(side_effect=[private, {**metadata, "path": ROOT + "/" + name}, payload] * 2)
                for _ in range(2):
                    self.assertEqual(store.read(name)[0], data)
                self.assertEqual(store.api.call_count, 6)
                self.assertIsNone(store._ledger_blob)
        store = self.store()
        store.api = Mock(side_effect=[private, metadata, payload,
                                     private, {**metadata, "encoding": "base64", "content": "!"}])
        store.read(STATE)
        with self.assertRaisesRegex(CoreBlocked, "cloud_artifact_encoding_invalid"):
            store.read(STATE)
        self.assertIsNone(store._ledger_blob)

    def test_nested_cgroup_honors_all_parent_memory_limits(self):
        gib = 1024 ** 3
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            leaf = root / "runner" / "job"
            leaf.mkdir(parents=True)
            for group, maximum, used in ((root, "max", gib), (leaf.parent, str(8 * gib), 3 * gib),
                                          (leaf, str(16 * gib), gib)):
                (group / "memory.max").write_text(maximum)
                (group / "memory.current").write_text(str(used))
            mem = "MemAvailable: 12582912 kB\n"
            self.assertEqual(cgroup_headroom(root, "0::/runner/job", mem), 5 * gib)
            (leaf.parent / "memory.current").write_text(str(gib))
            self.assertEqual(cgroup_headroom(root, "0::/runner/job", mem), 7 * gib)
            self.assertIsNone(cgroup_headroom(root, "0::/../runner", mem))
            self.assertIsNone(cgroup_headroom(root, "0::/unknown", mem))
            (root / "memory.max").unlink()
            self.assertIsNone(cgroup_headroom(root, "0::/runner/job", mem))


class VisualResidencyTest(unittest.TestCase):
    def setUp(self):
        from src import editorial_visual_matching as visual
        self.visual = visual
        env = patch.dict(os.environ, ZEN_CORE_PROFILE="true")
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ZEN_CORE_CHANNEL", None)
        visual._resident_models.cache_clear()
        self.addCleanup(visual._resident_models.cache_clear)

    def test_late_channel_uses_two_only_with_known_memory_and_drops_old_scope(self):
        v = self.visual
        with patch.object(v, "_load_model", side_effect=lambda _: object()) as load, \
             patch.object(v, "configured_visual_cache_capacity", return_value=2) as capacity:
            # The worker may assign its lane only after the executor imports.
            v.load_model("florence")
            v.load_model("siglip")
            v.load_model("florence")
            self.assertEqual(load.call_count, 3)
            os.environ["ZEN_CORE_CHANNEL"] = "legends"
            caption, compare = v.load_model("florence"), v.load_model("siglip")
            for _ in range(6):
                self.assertIs(v.load_model("florence"), caption)
                self.assertIs(v.load_model("siglip"), compare)
            self.assertEqual(load.call_count, 5)
            self.assertEqual(capacity.call_count, 14)
            os.environ["ZEN_CORE_CHANNEL"] = "science"
            self.assertIsNot(v.load_model("siglip"), compare)
            old = v.load_model("florence")
            with patch.object(v, "FLORENCE", ("fixture", "new-revision")):
                self.assertIsNot(v.load_model("florence"), old)
            self.assertIsNot(v.load_model("florence"), old)

    def test_shrink_on_hit_and_evict_before_loading_another_kind(self):
        import weakref
        v = self.visual
        class Token:
            pass
        living = []
        def load(kind):
            self.assertLess(sum(ref() is not None for ref in living), capacity.return_value)
            model = Token()
            living.append(weakref.ref(model))
            return model
        os.environ["ZEN_CORE_CHANNEL"] = "legends"
        with patch.object(v, "_load_model", new=load), \
             patch.object(v, "configured_visual_cache_capacity", return_value=2) as capacity:
            for kind in ("siglip", "florence", "clip"):
                v.load_model(kind)
            self.assertEqual([x() is not None for x in living], [False, True, True])
            capacity.return_value = 1
            v.load_model("florence")
            self.assertEqual([x() is not None for x in living], [False, True, False])
            v.load_model("siglip")
            self.assertEqual([x() is not None for x in living], [False, False, False, True])

    def test_failure_is_not_swallowed_or_cached(self):
        from types import SimpleNamespace
        v = self.visual
        proc, model = Mock(), Mock()
        proc.from_pretrained.side_effect = [OSError("fixture"), object()]
        fake = SimpleNamespace(AutoProcessor=proc, CLIPModel=None, Florence2ForConditionalGeneration=model,
                               SiglipModel=None)
        with patch.dict("sys.modules", {"transformers": fake}):
            with self.assertRaisesRegex(v.Blocked, "florence_unavailable_OSError"):
                v.load_model("florence")
            loaded = v.load_model("florence")
            self.assertIs(v.load_model("florence"), loaded)
            self.assertEqual(proc.from_pretrained.call_count, 2)
            path, revision = v.FLORENCE
            proc.from_pretrained.assert_called_with(path, revision=revision, trust_remote_code=False, use_fast=False)
            model.from_pretrained.assert_called_once_with(path, revision=revision, use_safetensors=True)

    def test_parallel_waiters_do_not_repeat_a_cold_load(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        v = self.visual
        ready = Barrier(3, timeout=10)
        def fetch(_):
            ready.wait()
            return v.load_model("siglip")
        with patch.object(v, "_load_model", side_effect=lambda _: object()) as loader, ThreadPoolExecutor(3) as pool:
            first, *others = pool.map(fetch, range(3))
            self.assertTrue(all(obj is first for obj in others))
            loader.assert_called_once_with("siglip")
