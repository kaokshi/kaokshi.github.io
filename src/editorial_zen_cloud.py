"""Private GitHub storage for ZEN CORE. Finance updates use blob compare-and-swap."""
import base64
from collections import OrderedDict
import os
import random
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import re
import time
from threading import RLock
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, build_opener
from weakref import ref

try:
    from .editorial_performance import LocalCheckCache, timed
    from .editorial_http import NoRedirect
    from .editorial_zen_core import Core, CoreBlocked
except ImportError:  # imported flat from src/
    from editorial_performance import LocalCheckCache, timed
    from editorial_http import NoRedirect
    from editorial_zen_core import Core, CoreBlocked

REPO = "kaokshi/zen-editorial-review"
ROOT = "zen-core/v1"
STATE = "ledger.sqlite"
MAX_BYTES = 20_000_000
MAX_LEDGER_REUSE = 8 * 1024 * 1024


class Conflict(CoreBlocked):
    pass


class StorageUnavailable(CoreBlocked):
    pass


def blob_sha(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()


class GitHubStore:
    # Legacy test/adapter instances that omit initialization retain old behavior.
    _profile_storage = False

    def __init__(self, token, branch="main"):
        if not token or not re.fullmatch(r"[a-zA-Z0-9_-]+", branch):
            raise CoreBlocked("invalid_cloud_storage_config")
        self.branch = branch
        self.token = token
        self.opener = build_opener(NoRedirect)
        self._profile_storage = os.getenv("ZEN_CORE_PROFILE") == "true"
        self._verified_immutable = OrderedDict()
        self._immutable_lock = RLock()
        self._ledger_generation = None
        self._ledger_blob = None

    @timed("github_api")
    def api(self, route, payload=None, *, missing=False, accept=None):
        req = Request("https://api.github.com/repos/" + REPO + route,
                      method="PUT" if payload is not None else "GET",
                      data=json.dumps(payload).encode() if payload is not None else None,
                      headers={"Authorization": "Bearer " + self.token,
                               "Accept": accept or "application/vnd.github.object+json",
                               "Content-Type": "application/json",
                               "X-GitHub-Api-Version": "2022-11-28"})
        attempts = 3 if payload is None else 1
        for attempt in range(attempts):
            try:
                with self.opener.open(req, timeout=45) as response:
                    raw = response.read(30_000_001)
                    if len(raw) > 30_000_000:
                        raise CoreBlocked("cloud_response_too_large")
                    return json.loads(raw)
            except HTTPError as exc:
                if exc.code == 404 and missing:
                    return None
                if payload is not None and exc.code in (409, 422):
                    raise Conflict("cloud_compare_and_swap_conflict") from None
                headers = exc.headers or {}
                if exc.code == 429 or (exc.code == 403 and (
                        headers.get("Retry-After") or headers.get("X-RateLimit-Remaining") == "0")):
                    raise StorageUnavailable("cloud_storage_rate_limited") from None
                if not 500 <= exc.code < 600:
                    raise CoreBlocked(f"cloud_http_{exc.code}") from None
            except (URLError, OSError, ValueError):
                pass
            if attempt + 1 < attempts:
                time.sleep(0.5 * (attempt + 1))
        raise StorageUnavailable("cloud_storage_unavailable")

    @timed("github_privacy_check")
    def verified_path(self, name):
        if not re.fullmatch(r"[a-zA-Z0-9_./-]+", name) or ".." in name or name.startswith("/"):
            raise CoreBlocked("invalid_cloud_artifact_path")
        repo = self.api("")
        if repo.get("full_name") != REPO or repo.get("visibility") != "private" or repo.get("private") is not True:
            raise CoreBlocked("cloud_repository_not_private")
        return ROOT + "/" + name

    def delegate_request_inventory(self, view, prefixes):
        """Opt in only if the view maps these request folders to this store unchanged."""
        return RequestInventory(ref(view), self, self.branch, frozenset(prefixes))

    def _metadata(self, name):
        path = self.verified_path(name)
        obj = self.api("/contents/" + path + "?ref=" + quote(self.branch), missing=True)
        if obj is None:
            return None
        if (not isinstance(obj, dict) or obj.get("path") != path
                or not isinstance(obj.get("sha"), str)
                or not re.fullmatch(r"[0-9a-f]{40}", obj["sha"])
                or type(obj.get("size")) is not int or not 0 <= obj["size"] <= MAX_BYTES):
            raise CoreBlocked("cloud_artifact_metadata_invalid")
        return obj

    def list(self, name, *, require_complete=False):
        """The names of the artifacts of one folder of the private store.

        The names are returned in the order of the store, so a caller that
        needs a fixed order sorts them itself.
        """
        path = self.verified_path(name)
        # A path with a trailing slash makes the API answer with a redirect,
        # and the store refuses to follow a redirect, so the name is trimmed.
        route = "/contents/" + path.rstrip("/") + "?ref=" + quote(self.branch)
        obj = self.api(route, missing=True, accept="application/vnd.github+json")
        if obj is None:
            return []
        if not isinstance(obj, list):
            raise CoreBlocked("cloud_artifact_metadata_invalid")
        # Contents can truncate a directory at 1,000 entries. Never use a
        # truncated or ambiguous inventory to authorize a new paid request.
        if require_complete and len(obj) >= 1000:
            raise CoreBlocked("cloud_request_inventory_incomplete")
        names = []
        for item in obj:
            if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    or not isinstance(item.get("type"), str)):
                raise CoreBlocked("cloud_artifact_metadata_invalid")
            if require_complete and (
                    item["type"] != "file" or not item["name"] or "/" in item["name"]
                    or item.get("path") != path.rstrip("/") + "/" + item["name"]):
                raise CoreBlocked("cloud_request_inventory_incomplete")
            if item["type"] == "file":
                names.append(name + item["name"])
        if require_complete and len(set(names)) != len(names):
            raise CoreBlocked("cloud_request_inventory_incomplete")
        return names

    def folders(self, name):
        """The names of the subfolders of one folder of the private store."""
        path = self.verified_path(name)
        # A path with a trailing slash makes the API answer with a redirect,
        # and the store refuses to follow a redirect, so the name is trimmed.
        route = "/contents/" + path.rstrip("/") + "?ref=" + quote(self.branch)
        obj = self.api(route, missing=True, accept="application/vnd.github+json")
        if obj is None:
            return []
        if not isinstance(obj, list):
            raise CoreBlocked("cloud_artifact_metadata_invalid")
        names = []
        for item in obj:
            if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    or item.get("type") != "dir"):
                continue
            names.append(name + item["name"] + "/")
        return sorted(names)

    def _take_ledger_blob(self):
        # A failed read or a write, including an ambiguous write, discards
        # the previous bytes. An overlapping read must not put them back.
        with self._immutable_lock:
            self._ledger_generation = object()
            cached, self._ledger_blob = self._ledger_blob, None
            return self._ledger_generation, cached

    @timed("github_read")
    def read(self, name):
        ledger = self._profile_storage and name == STATE
        if ledger:
            generation, cached = self._take_ledger_blob()
            token, branch = self.token, self.branch
        # Always check live privacy, branch path, size and revision. Only
        # the extra immutable Git blob GET is eligible, never the ledger read.
        obj = self._metadata(name)
        if obj is None:
            return None, None
        sha = obj["sha"]
        if ledger and (token is not self.token or branch != self.branch):
            raise CoreBlocked("cloud_read_scope_changed")
        reusable = (ledger and obj.get("type") == "file" and obj.get("encoding") == "none"
                    and obj.get("content") == "" and 1_000_000 < obj["size"] <= MAX_LEDGER_REUSE)
        if reusable:
            key = (hashlib.sha256(token.encode()).digest(), branch, sha)
        if reusable and cached is not None and cached[:3] == key:
            data = cached[3]
        else:
            cached = None  # Do not retain the old revision while downloading its replacement.
            encoded = obj if obj.get("encoding") == "base64" else self.api("/git/blobs/" + sha)
            try:
                data = base64.b64decode("".join(encoded["content"].split()), validate=True)
            except (KeyError, ValueError, TypeError, AttributeError):
                raise CoreBlocked("cloud_artifact_encoding_invalid") from None
        if len(data) != obj["size"] or blob_sha(data) != sha:
            raise CoreBlocked("cloud_artifact_integrity_failed")
        if reusable:
            with self._immutable_lock:
                if token is not self.token or branch != self.branch:
                    raise CoreBlocked("cloud_read_scope_changed")
                if self._ledger_generation is generation:
                    self._ledger_blob = (*key, data)
        return data, sha

    @timed("github_write")
    def write(self, name, data, previous):
        if not self._profile_storage or name != STATE:
            return self._write(name, data, previous)
        self._take_ledger_blob()
        try:
            return self._write(name, data, previous)
        finally:
            self._take_ledger_blob()

    def _write(self, name, data, previous):
        path = self.verified_path(name)
        if len(data) > MAX_BYTES:
            raise CoreBlocked("cloud_artifact_too_large")
        payload = {"message": "Checkpoint private ZEN CORE state",
                   "content": base64.b64encode(data).decode(), "branch": self.branch}
        if previous is not None:
            payload["sha"] = previous
        receipt = self.api("/contents/" + path, payload).get("content") or {}
        if receipt.get("path") != path or receipt.get("sha") != blob_sha(data):
            raise CoreBlocked("cloud_write_receipt_invalid")
        return receipt["sha"]

    def _remember_immutable(self, name, sha):
        if not self._profile_storage or name == STATE:
            return
        with self._immutable_lock:
            self._verified_immutable[name] = sha
            self._verified_immutable.move_to_end(name)
            while len(self._verified_immutable) > 512:
                self._verified_immutable.popitem(last=False)

    @timed("github_immutable_confirm")
    def _confirm_known_immutable(self, name, data, sha):
        # A previous successful write/read is not authority for the current
        # branch. Reverify private repository identity AND live file metadata.
        # Avoid the predictable failed create and duplicate blob download only.
        if not self._profile_storage or name == STATE:
            return False
        with self._immutable_lock:
            known = self._verified_immutable.get(name)
        if known != sha:
            return False
        obj = self._metadata(name)
        if obj is None:
            return False
        if obj["sha"] != sha or obj["size"] != len(data):
            raise CoreBlocked("cloud_immutable_artifact_conflict")
        return True

    @timed("github_replay_immutable")
    def replay_immutable(self, name, data):
        """Expect an earlier stage's file, not authority to skip checking it."""
        if not self._profile_storage or name == STATE:
            return self.immutable(name, data)
        token, branch = self.token, self.branch
        existing, _ = self.read(name)  # Current privacy, metadata, size, Git SHA and bytes.
        if token is not self.token or branch != self.branch:
            raise CoreBlocked("cloud_read_scope_changed")
        if existing is None:
            return self.immutable(name, data)  # Full create-only CAS including conflict reconciliation.
        if existing != data:
            raise CoreBlocked("cloud_immutable_artifact_conflict")

    @timed("github_immutable")
    def immutable(self, name, data, *, attempts=6, sleep=time.sleep):
        # Parallel channel jobs commit to the same branch; GitHub then rejects a
        # create with 409/422 although the file does not exist yet. Retry those
        # instead of reporting an artifact conflict (owner decision 2026-11-29).
        sha = blob_sha(data) if self._profile_storage else None
        if self._profile_storage and self._confirm_known_immutable(name, data, sha):
            return
        for attempt in range(attempts):
            try:
                self.write(name, data, None)
                self._remember_immutable(name, sha)
                return
            except (Conflict, StorageUnavailable):
                existing, _ = self.read(name)
                if existing == data:
                    self._remember_immutable(name, sha)
                    return
                if existing is not None:
                    raise CoreBlocked("cloud_immutable_artifact_conflict") from None
                sleep(0.5 * (attempt + 1))
        raise CoreBlocked("cloud_storage_busy")


@dataclass(frozen=True, slots=True, repr=False)
class RequestInventory:
    """Read-only presence evidence, scoped to one view, branch and article set."""
    _view: ref
    _source: GitHubStore
    _branch: str
    _prefixes: frozenset

    def has_any(self, view, prefix, names):
        if (not issubclass(type(self._source), GitHubStore) or view is None or self._view() is not view
                or self._branch != self._source.branch or prefix not in self._prefixes
                or not re.fullmatch(r"articles/[a-f0-9]{64}/", prefix)
                or not names or not all(re.fullmatch(r"requests/[a-zA-Z0-9_][a-zA-Z0-9_.-]*\.json", name)
                                        and ".." not in name for name in names)):
            raise CoreBlocked("cloud_request_inventory_scope_invalid")
        # Use the same privacy, exact path and truncation checks as a direct
        # store. No absence, visibility or bytes survive a lookup here.
        paths = GitHubStore.list(self._source, prefix + "requests/", require_complete=True)
        return not set(paths).isdisjoint(prefix + name for name in names)


class CloudCore:
    def __init__(self, store, *, clock=None):
        self.store = store
        self.clock = clock
        self._access_lock = RLock()
        self.local_text_checks = LocalCheckCache()

    @timed("ledger_access")
    def access(self, operation, *, change=False, expected_revision=None):
        if not change:
            return self._access(operation, change=False, expected_revision=expected_revision)
        with self._access_lock:
            return self._access(operation, change=True, expected_revision=expected_revision)

    def _access(self, operation, *, change, expected_revision):
        for attempt in range(5):
            raw, previous = self.store.read(STATE)
            if expected_revision is not None and previous != expected_revision:
                raise CoreBlocked("resume_ledger_changed")
            core = Core(":memory:", clock=self.clock, checkpoint=raw)
            with closing(core.db):
                result = operation(core)
                if not change:
                    return result
                data = core.db.serialize()
            if data == raw:
                return result
            try:
                self.store.write(STATE, data, previous)
                return result
            except Conflict:
                # Only a definitive CAS conflict retries this local transaction.
                # Desynchronize parallel channel writers; no more than 1.875s
                # of backoff over all five attempts. Never retry ambiguous PUTs.
                if attempt < 4:
                    ceiling = 0.125 * (2 ** attempt)
                    time.sleep(random.uniform(ceiling / 2, ceiling))
                continue
            except StorageUnavailable:
                # A failed response can hide a successful write. Confirm the
                # exact new blob before reporting success; never replay blindly.
                confirmed, _ = self.store.read(STATE)
                if confirmed == data:
                    return result
                raise
        raise CoreBlocked("cloud_ledger_busy")
