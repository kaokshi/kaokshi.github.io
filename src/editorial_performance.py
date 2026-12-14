"""Opt-in, process-local timing for a scoped production pilot.

Only fixed metric names, counts and durations leave the process. Timings are
inclusive and can overlap across threads. Only wallBucketsMs partitions wall elapsed time.
No checkpoint, request payload, credential, or ledger is changed.
"""
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from contextvars import ContextVar
from functools import wraps
import json
import os
from threading import Lock
from time import monotonic

_active = ContextVar("zen_performance", default=None)

# Classify leaf timers, not their enclosing stage/request/ledger timers.
# A chat transport can also carry an image review, not just article prose.
_WALL_GROUP = {
    "github_api": "githubApi",
    "routerai_image_transport": "imageTransport",
    "routerai_text_transport": "chatTransport",
    "claudy_transport": "chatTransport",
    "account_control": "controls",
    "emergency_control": "controls",
    "local_text_detectors": "localText",
    "local_text_grammar": "localText",
    "clip_model_load": "localVision",
    "clip_similarity": "localVision",
    "pixel_model_load": "localVision",
    "pixel_compare": "localVision",
    "pixel_caption": "localVision",
    "pixel_caption_inference": "localVision",
}


class Performance:
    def __init__(self):
        self.lock = Lock()
        self.rows = {}
        self.started = monotonic()
        self.elapsed_ms = 0
        self.busy = {}
        self.wall = dict.fromkeys(sorted(set(_WALL_GROUP.values()) | {"overlap", "unattributed"}), 0)

    def _tick(self):
        # Called under the same lock as begin/end, so interleaved workers
        # cannot move the clock backwards. Round boundaries, not intervals.
        now = monotonic()
        current = round((now - self.started) * 1000)
        bucket = "overlap" if len(self.busy) > 1 else next(iter(self.busy), "unattributed")
        self.wall[bucket] += current - self.elapsed_ms
        self.elapsed_ms = current
        return now

    def begin(self, name):
        with self.lock:
            start = self._tick()
            group = _WALL_GROUP.get(name)
            if group:
                self.busy[group] = self.busy.get(group, 0) + 1
            return start

    def finish(self, name, start):
        with self.lock:
            elapsed = self._tick() - start
            group = _WALL_GROUP.get(name)
            if group:
                self.busy[group] -= 1
                if not self.busy[group]:
                    del self.busy[group]
            self._record(name, elapsed)

    def record(self, name, elapsed):
        # A manually supplied duration has no start time, so it remains
        # inclusive only. Do not infer where it belongs on the timeline.
        with self.lock:
            self._record(name, elapsed)

    def _record(self, name, elapsed):
        row = self.rows.setdefault(name, [0, 0.0, 0.0])
        row[0] += 1
        row[1] += elapsed
        row[2] = max(row[2], elapsed)

    def _metrics(self):
        return {name: {"count": row[0], "totalSeconds": round(row[1], 3),
                       "maxSeconds": round(row[2], 3)}
                for name, row in sorted(self.rows.items())}

    def snapshot(self):
        with self.lock:
            return self._metrics()

    def summary(self):
        with self.lock:
            self._tick()
            return {"metrics": self._metrics(), "wallSeconds": self.elapsed_ms / 1000,
                    "wallBucketsMs": self.wall.copy()}


class LocalCheckCache:
    """Bounded, process-local cache of completed local text checks only.

    The caller scopes each entry to the article and exact canonical text.
    No cache is serialized or shared across runs. Failures are never reused.
    Copies prevent downstream report normalization from changing saved evidence.
    """
    def __init__(self, capacity=8):
        self.capacity = capacity
        self.lock = Lock()
        self.rows = OrderedDict()

    def run(self, article, kind, text, evaluate, completed):
        key = (article, kind, text)
        with self.lock:
            if key in self.rows:
                self.rows.move_to_end(key)
                with measure("local_text_cache_hit"):
                    return deepcopy(self.rows[key])
        with measure("local_text_" + kind):
            result = evaluate()
        if completed(result):
            with self.lock:
                self.rows[key] = deepcopy(result)
                self.rows.move_to_end(key)
                while len(self.rows) > self.capacity:
                    self.rows.popitem(last=False)
        return result


@contextmanager
def measure(name):
    perf = _active.get()
    if perf is None:
        yield
        return
    start = perf.begin(name)
    try:
        yield
    finally:
        perf.finish(name, start)


def timed(name):
    def decorate(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            with measure(name):
                return fn(*args, **kwargs)
        return wrapper
    return decorate


def profile_execution(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if os.getenv("ZEN_CORE_PROFILE") != "true":
            return fn(*args, **kwargs)
        perf = Performance()
        token = _active.set(perf)
        try:
            return fn(*args, **kwargs)
        finally:
            _active.reset(token)
            target = kwargs.get("target")
            if target not in ("plan", "draft", "edit", "visual_plan", "images", "qa", "package"):
                target = "unspecified"
            print(json.dumps({"schema": "zen-core/performance-v1", "stage": target,
                              "inclusiveOverlapping": True, **perf.summary()}), flush=True)
    return wrapper
