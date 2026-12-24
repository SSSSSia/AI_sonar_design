"""Opt-in, process-local spans. No OTLP, auto-instrumentation, global SDK or raw content."""
from __future__ import annotations

from contextvars import ContextVar
from functools import wraps
from logging.handlers import RotatingFileHandler
import json
import logging
import os
from pathlib import Path
from threading import Lock

log = logging.getLogger("sonarcad.trace")
_current = ContextVar("sonar_span", default=None)
_lock = Lock()
_sdk = None
_attempted = False
_FIELDS = frozenset({"queries", "documents", "followups", "source_chars", "sent_chars",
                     "notes", "missing_fields", "references", "pending", "suggestions",
                     "candidate", "reviews", "attempts", "retryable", "accepted", "errors"})


def _init():
    from opentelemetry import trace
    from opentelemetry.context import Context
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON

    root = Path(os.getenv("SONAR_LOCAL_TRACE_DIR") or Path(__file__).resolve().parents[2] / "output" / "agent-traces")
    root.mkdir(parents=True, exist_ok=True)
    writer = RotatingFileHandler(root / f"spans-{os.getpid()}.jsonl", encoding="utf8",
                                 maxBytes=2_000_000, backupCount=2, delay=True)

    class Local(SpanExporter):
        def export(self, spans):
            for s in spans:
                row = dict(trace=f"{s.context.trace_id:032x}", span=f"{s.context.span_id:016x}",
                           parent=f"{s.parent.span_id:016x}" if s.parent else None, name=s.name,
                           start_ns=s.start_time, duration_ms=round((s.end_time-s.start_time)/1e6, 3),
                           failed=s.status.status_code == trace.StatusCode.ERROR,
                           counts={k: v for k, v in s.attributes.items() if k in _FIELDS})
                writer.handle(logging.LogRecord("local", logging.INFO, "", 0, json.dumps(row), (), None))
            return SpanExportResult.SUCCESS

        def shutdown(self):
            writer.close()

    provider = TracerProvider(sampler=ALWAYS_ON)
    provider.add_span_processor(SimpleSpanProcessor(Local()))
    return provider.get_tracer("sonarcad.agent"), trace, Context


def _get():
    global _sdk, _attempted
    if os.getenv("SONAR_LOCAL_TRACE") != "1":
        return None
    if not _attempted:
        with _lock:
            if not _attempted:
                try:
                    _sdk = _init()
                except Exception:
                    log.warning("本地追踪不可用，请检查可选 SDK 和日志目录。业务继续执行。")
                _attempted = True
    return _sdk


def counts(**fields):
    span = _current.get()
    if span is not None:
        try:
            for name, value in fields.items():
                if name in _FIELDS and type(value) in (int, bool):
                    span.set_attribute(name, value)
        except Exception:
            pass


def linked(fn):
    """Carry only this module's span across the retrieval thread pool."""
    parent = _current.get()
    if parent is None:
        return fn

    @wraps(fn)
    def submit(*args, **kwargs):
        token = _current.set(parent)
        try:
            return fn(*args, **kwargs)
        finally:
            _current.reset(token)
    return submit


def traced(name: str):
    """Use literal operation names. Never record arguments, exception text or return values."""
    def decorate(fn):
        @wraps(fn)
        def invoke(*args, **kwargs):
            sdk = _get()
            if sdk is None:
                return fn(*args, **kwargs)
            tracer, api, context = sdk
            try:
                parent = _current.get()
                ctx = api.set_span_in_context(parent, context()) if parent is not None else context()
                span = tracer.start_span(name, context=ctx)
            except Exception:
                return fn(*args, **kwargs)
            token = _current.set(span)
            ok = False
            try:
                result = fn(*args, **kwargs)
                ok = True
                return result
            finally:
                _current.reset(token)
                try:
                    if not ok:
                        span.set_status(api.StatusCode.ERROR)
                    span.end()
                except Exception:
                    pass
        return invoke
    return decorate
