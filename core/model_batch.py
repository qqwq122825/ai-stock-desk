"""Invocation-local request admission; no credential storage or historical-error latch."""
from contextlib import contextmanager
from contextvars import ContextVar
import threading
from urllib.error import HTTPError

_current = ContextVar('model_request_batch', default=None)


class BatchStopped(RuntimeError):
    def __init__(self):
        super().__init__('本轮模型请求收到 HTTP 402，已停止本轮后续付费请求；原失败记录保留')


def exact_payment_error(exc):
    return isinstance(exc, HTTPError) and type(exc.code) is int and exc.code == 402


class Batch:
    def __init__(self):
        self._stopped = threading.Event()

    @property
    def stopped(self):
        return self._stopped.is_set()

    def stop(self):
        self._stopped.set()

    def check(self):
        if self.stopped:
            raise BatchStopped()


def current():
    return _current.get()


@contextmanager
def scope(batch=None):
    """Nested work shares a batch; independent calls always start afresh."""
    batch = batch if batch is not None else current() or Batch()
    token = _current.set(batch)
    try:
        yield batch
    finally:
        _current.reset(token)
