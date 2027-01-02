"""Cooperative progress. No GUI dependency, external state or output on import."""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock, Thread
import sys
import time


class Cancelled(Exception):
    pass


_listener = ContextVar("select_listener", default=None)


@contextmanager
def scope(callback):
    token = _listener.set(callback)
    try:
        yield
    finally:
        _listener.reset(token)


def progress(stage, done=None, total=None):
    callback = _listener.get()
    if callback is not None:
        callback(stage, done, total)


@contextmanager
def atomic():
    progress("確定中（中断不可）")
    with scope(None):
        yield


def status(stage, done, total, seconds):
    message = f"{stage} 経過 {seconds:.1f}s"
    if done is not None and total:
        message += f" {done}/{total}"
        if done > 0 and seconds > 0:
            rate = done / seconds
            message += f" {rate:.1f}件/s 残り約{max(0, total-done)/rate:.1f}s"
    return message


@contextmanager
def cli_progress(*, stderr=True):
    """Always separate progress from machine-readable stdout by default."""
    stop, lock = Event(), Lock()
    stream = sys.stderr if stderr else sys.stdout
    current = None
    start = time.monotonic()

    def show():
        if current:
            print(status(*current, time.monotonic() - start), file=stream, flush=True)

    def record(stage, done, total):
        nonlocal start, current
        with lock:
            changed = not current or current[0] != stage
            if changed:
                start = time.monotonic()
            current = (stage, done, total)
            if changed or done == total and total:
                show()

    def tick():
        while not stop.wait(2):
            with lock:
                show()

    thread = Thread(target=tick, daemon=True)
    thread.start()
    try:
        with scope(record):
            yield
    finally:
        stop.set()
        thread.join()
