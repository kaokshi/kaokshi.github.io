"""Commit only the byte-verified proposal in a disposable detached checkout.

No remote operations, dispatch, working branch changes or provider access.
The trusted workflow separately checks the remote and pushes the exact SHA.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess

from . import editorial_release_preflight as gate
from .editorial_release_schedule import MAX_BATCH

INDEX = re.compile(r"content/articles/[a-z]{4,20}-[0-9]{2,}-[0-9a-f]{12}\.json")
ASSET = re.compile(r"content/assets/[a-z]{4,20}/[0-9a-f]{64}/image-0[0-7]\.jpg")


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.PIPE)


def _paths(result):
    files, pins = result.get("files"), result.get("file_sha256")
    if (result.get("status") != "local_build_verified"
            or result.get("publication_authorized") is not False
            or not isinstance(files, list) or not isinstance(pins, dict)
            or not files or files != sorted(pins) or type(result.get("count")) is not int
            or sum(bool(INDEX.fullmatch(name)) for name in files) != result["count"]
            or not 1 <= result["count"] <= MAX_BATCH
            or not 8 * result["count"] <= len(files) <= 9 * result["count"]
            or any(not (INDEX.fullmatch(name) or ASSET.fullmatch(name))
                   or not isinstance(pin, str) or not gate.HEX.fullmatch(pin)
                   for name, pin in pins.items())):
        raise gate.PreflightBlocked("release_file_set_invalid")
    return pins


def _check_tree(root, base, tree, pins):
    """Check Git blobs, not just filenames or the pre-staging worktree."""
    changes = git(root, "diff", "--no-renames", "--raw", "--no-abbrev", "-z", base, tree, "--")
    fields = changes.removesuffix(b"\0").split(b"\0")
    if len(fields) != 2 * len(pins):
        raise gate.PreflightBlocked("release_tree_mismatch")
    for metadata, raw_path in zip(fields[::2], fields[1::2]):
        path = raw_path.decode("utf-8")
        old_mode, mode, _, oid, status = metadata.split()
        if path not in pins or old_mode != b":000000" or mode != b"100644" or status != b"A":
            raise gate.PreflightBlocked("release_tree_mismatch")
        raw = git(root, "cat-file", "blob", oid.decode("ascii"))
        if gate.sha(raw) != pins[path]:
            raise gate.PreflightBlocked("release_blob_mismatch")


def commit_checkout(root, base, result):
    """Return one verified commit SHA, not a mutable HEAD or branch name."""
    root = Path(root).resolve()
    if (root == gate.ROOT.resolve() or gate.ROOT.resolve() in root.parents
            or not re.fullmatch(r"[a-f0-9]{40}", base)
            or Path(git(root, "rev-parse", "--show-toplevel").decode().strip()).resolve() != root
            or git(root, "rev-parse", "HEAD").decode().strip() != base
            or git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() != b"HEAD"):
        raise gate.PreflightBlocked("release_checkout_not_detached_at_base")
    pins = _paths(result)
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise gate.PreflightBlocked("release_checkout_dirty")
    for name in pins:
        target = root / name
        if target.resolve() != target or not target.is_file() or gate.sha(target.read_bytes()) != pins[name]:
            raise gate.PreflightBlocked("release_checkout_bytes_changed")
    git(root, "--literal-pathspecs", "add", "--", *sorted(pins))
    tree = git(root, "write-tree").decode().strip()
    _check_tree(root, base, tree, pins)
    git(root, "-c", "user.name=editorial-publication-bot",
        "-c", "user.email=editorial-publication-bot@users.noreply.github.com",
        "commit", "-m", "Release verified private article after owner launch")
    candidate = git(root, "rev-parse", "HEAD").decode().strip()
    if (git(root, "show", "-s", "--format=%P", candidate).decode().strip() != base
            or git(root, "rev-parse", candidate + "^{tree}").decode().strip() != tree):
        raise gate.PreflightBlocked("release_commit_mismatch")
    return candidate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()
    try:
        candidate = commit_checkout(args.checkout, args.base, json.loads(args.result.read_bytes()))
    except gate.PreflightBlocked as exc:
        raise SystemExit(str(exc)) from None
    except (AttributeError, OSError, TypeError, ValueError, subprocess.CalledProcessError):
        raise SystemExit("release_commit_failed") from None
    print(candidate)


if __name__ == "__main__":
    main()
