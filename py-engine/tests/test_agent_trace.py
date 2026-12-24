"""No networking. The optional SDK test is run explicitly in the local trace environment."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from observability import agent_trace as trace


def test_trace_disabled_never_loads_sdk(monkeypatch):
    monkeypatch.delenv("SONAR_LOCAL_TRACE", raising=False)
    monkeypatch.setattr(trace, "_init", lambda: pytest.fail("unexpected SDK init"))
    assert trace.traced("test.off")(lambda: 7)() == 7


def test_missing_sdk_still_runs_exactly_once(monkeypatch):
    monkeypatch.setenv("SONAR_LOCAL_TRACE", "1")
    monkeypatch.setattr(trace, "_attempted", False)
    monkeypatch.setattr(trace, "_sdk", None)
    monkeypatch.setattr(trace, "_init", lambda: (_ for _ in ()).throw(ImportError()))
    calls = []
    @trace.traced("test.fail")
    def run():
        calls.append(1)
        raise ValueError("preserved")
    with pytest.raises(ValueError, match="preserved"):
        run()
    assert calls == [1]


def test_broken_exporter_does_not_repeat_side_effect(monkeypatch):
    from types import SimpleNamespace
    calls = []
    broken = SimpleNamespace(end=lambda: (_ for _ in ()).throw(RuntimeError()))
    tracer = SimpleNamespace(start_span=lambda *a, **kw: broken)
    monkeypatch.setattr(trace, "_get", lambda: (tracer, None, dict))
    trace.traced("test.once")(lambda: calls.append(1))()
    assert calls == [1] and trace._current.get() is None


def test_optional_real_sdk_thread_parent_and_redaction(monkeypatch, tmp_path):
    pytest.importorskip("opentelemetry.sdk.trace")
    monkeypatch.setenv("SONAR_LOCAL_TRACE", "1")
    monkeypatch.setenv("SONAR_LOCAL_TRACE_DIR", str(tmp_path))
    monkeypatch.setattr(trace, "_attempted", False)
    monkeypatch.setattr(trace, "_sdk", None)
    @trace.traced("test.parent")
    def outer():
        @trace.linked
        @trace.traced("test.child")
        def inner(query):
            trace.counts(secret=query, notes=query, documents=4, reviews=True)
            raise ValueError(query)
        with ThreadPoolExecutor(max_workers=1) as workers:
            return workers.submit(inner, "NOT_FOR_LOGGING").result()
    with pytest.raises(ValueError, match="NOT_FOR_LOGGING"):
        outer()
    body = next(tmp_path.glob("*.jsonl")).read_text(encoding="utf8")
    child, parent = map(json.loads, body.splitlines())
    assert child["parent"] == parent["span"] and child["trace"] == parent["trace"]
    assert child["failed"] and parent["failed"]
    assert child["counts"] == {"documents": 4, "reviews": True}
    assert "NOT_FOR_LOGGING" not in body
    assert trace._current.get() is None
