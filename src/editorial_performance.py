"""Opt-in, process-local timing for a scoped production pilot.

Only fixed metric names, counts and durations leave the process. Timings are
inclusive and can overlap across threads; do not sum them as wall time.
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


class Performance:
    def __init__(self):
        self.lock = Lock()
        self.rows = {}

    def record(self, name, elapsed):
        with self.lock:
            row = self.rows.setdefault(name, [0, 0.0, 0.0])
            row[0] += 1
            row[1] += elapsed
            row[2] = max(row[2], elapsed)

    def snapshot(self):
        with self.lock:
            return {name: {"count": row[0], "totalSeconds": round(row[1], 3),
                           "maxSeconds": round(row[2], 3)}
                    for name, row in sorted(self.rows.items())}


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
    start = monotonic()
    try:
        yield
    finally:
        perf.record(name, monotonic() - start)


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
        started = monotonic()
        try:
            return fn(*args, **kwargs)
        finally:
            _active.reset(token)
            target = kwargs.get("target")
            if target not in ("plan", "draft", "edit", "visual_plan", "images", "qa", "package"):
                target = "unspecified"
            print(json.dumps({"schema": "zen-core/performance-v1", "stage": target,
                              "wallSeconds": round(monotonic() - started, 3),
                              "inclusiveOverlapping": True, "metrics": perf.snapshot()}), flush=True)
    return wrapper
