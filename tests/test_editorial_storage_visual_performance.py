"""Synthetic evidence for the scoped storage and visual optimizations."""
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
