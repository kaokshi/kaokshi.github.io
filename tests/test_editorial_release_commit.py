"""Synthetic local Git fixtures only. File transport only; no GitHub or dispatch."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from src import editorial_release_commit as commit, editorial_release_preflight as gate
from src import editorial_private_release as release


class CommitTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / "scratch"
        self.root.mkdir()
        isolated = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        isolated.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file")
        self.env = patch.dict(os.environ, isolated, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Synthetic")
        self.git("config", "user.email", "test@example.invalid")
        self.git("commit", "--allow-empty", "-m", "fixture")
        self.base = self.git("rev-parse", "HEAD")
        self.git("checkout", "--detach", self.base)
        self.index = "content/articles/science-01-aaaaaaaaaaaa.json"
        self.assets = [f"content/assets/science/{'a' * 64}/image-{i:02d}.jpg" for i in range(7)]
        self.payload = {name: f"image fixture {i}".encode() for i, name in enumerate(self.assets)}
        self.payload[self.index] = json.dumps({"image_files": self.assets}).encode()
        self.proposal = {"status": "release_proposed", "index": self.index, "files": self.payload}
        self.result = {"status": "local_build_verified", "files": sorted(self.payload), "count": 1,
                       "file_sha256": {name: gate.sha(raw) for name, raw in self.payload.items()},
                       "publication_authorized": False}

    def git(self, *args):
        return commit.git(self.root, *args).decode().strip()

    def stage(self):
        release.stage_checkout(self.proposal, self.root)

    def test_exact_detached_candidate_and_non_fast_forward_on_competing_write(self):
        self.stage()
        candidate = commit.commit_checkout(self.root, self.base, self.result)
        self.assertEqual(self.git("rev-parse", candidate + "^"), self.base)
        self.assertEqual(self.git("rev-parse", "main"), self.base)
        for name, raw in self.payload.items():
            self.assertEqual(commit.git(self.root, "cat-file", "blob", candidate + ":" + name), raw)
        # Two siblings of the same original SHA. The competing commit wins
        # locally; a subsequent non-force push cannot replace that branch.
        bare = self.root.parent / "isolated.git"
        self.git("init", "--bare", str(bare))
        target = "refs/heads/main"
        rival = self.git("commit-tree", self.base + "^{tree}", "-p", self.base, "-m", "rival")
        self.git("push", str(bare), rival + ":" + target)
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("push", str(bare), candidate + ":" + target)
        self.assertEqual(self.git("--git-dir=" + str(bare), "rev-parse", target), rival)

    def test_incomplete_or_wrong_receipts_never_move_head(self):
        self.stage()
        for mutation in ({"publication_authorized": True}, {"count": 0}, {"file_sha256": {}},
                         {"status": "existing_release_build_verified"}, {"files": self.assets}):
            with self.subTest(field=next(iter(mutation))), self.assertRaisesRegex(
                    gate.PreflightBlocked, "release_file_set_invalid"):
                commit.commit_checkout(self.root, self.base, {**self.result, **mutation})
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_changed_bytes_and_staged_extras_are_rejected(self):
        self.stage()
        asset = self.root / self.assets[0]
        asset.write_bytes(b"changed")
        with self.assertRaisesRegex(gate.PreflightBlocked, "release_checkout_bytes_changed"):
            commit.commit_checkout(self.root, self.base, self.result)
        asset.write_bytes(self.payload[self.assets[0]])
        (self.root / "other").write_bytes(b"parallel")
        self.git("add", "other")
        with self.assertRaisesRegex(gate.PreflightBlocked, "release_checkout_dirty"):
            commit.commit_checkout(self.root, self.base, self.result)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_same_path_modified_between_read_and_git_add_cannot_enter_candidate(self):
        self.stage()
        real_git = commit.git

        def concurrent(root, *args):
            if "add" in args:
                (root / self.index).write_bytes(b"changed after read")
            return real_git(root, *args)

        with patch.object(commit, "git", side_effect=concurrent), self.assertRaisesRegex(
                gate.PreflightBlocked, "release_blob_mismatch"):
            commit.commit_checkout(self.root, self.base, self.result)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_moved_head_or_attached_worktree_refuses_commit(self):
        self.stage()
        with self.assertRaisesRegex(gate.PreflightBlocked, "release_checkout_not_detached_at_base"):
            commit.commit_checkout(self.root, "0" * 40, self.result)
        self.git("checkout", "main")
        with self.assertRaisesRegex(gate.PreflightBlocked, "release_checkout_not_detached_at_base"):
            commit.commit_checkout(self.root, self.base, self.result)
        self.assertEqual(self.git("rev-parse", "main"), self.base)

    def test_conflict_mid_stage_preserves_competing_writer_bytes(self):
        first, second = (self.root / path for path in self.assets[:2])
        real_open = Path.open

        def concurrent(path, mode="r", *args, **kwargs):
            if path == second and mode == "xb":
                first.rename(self.root / "original")
                first.write_bytes(b"winner")
                second.write_bytes(b"prior")
            return real_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", concurrent), self.assertRaisesRegex(
                gate.PreflightBlocked, "release_checkout_conflict"):
            self.stage()
        self.assertEqual(first.read_bytes(), b"winner")
        self.assertEqual(second.read_bytes(), b"prior")
        self.assertFalse((self.root / self.index).exists())


if __name__ == "__main__":
    unittest.main()
