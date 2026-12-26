"""No services, provider calls or model dependencies required."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from llm import adapter, route
from kb import embeddings

FAKE_KEY = "only-for-tests"
MSG = [{"role": "user", "content": "设计需求"}]


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setenv("SONAR_MODEL_ROUTE", "siliconflow-8b")
    monkeypatch.setenv("SILICONFLOW_API_KEY", FAKE_KEY)
    monkeypatch.delenv("SONAR_CLOUD_EMBEDDINGS", raising=False)
    monkeypatch.setenv("SANITIZE_LLM_CONTENT", "1")
    monkeypatch.setattr(adapter, "_PROVIDER_HEALTH", {})
    monkeypatch.setattr(adapter._store, "chain", lambda: pytest.fail("fallback not permitted"))
    monkeypatch.setattr(adapter._store, "active", lambda: pytest.fail("registry not permitted"))
    monkeypatch.setattr(adapter, "LLM_MAX_RETRIES", 1)
    monkeypatch.setattr(adapter.httpx, "post", lambda *a, **kw: pytest.fail("unexpected POST"))
    monkeypatch.setattr(adapter.httpx, "stream", lambda *a, **kw: pytest.fail("unexpected stream"))
    monkeypatch.setattr("app_config.LLM_CACHE_ENABLED", False)


def _resp(content="完成", reason="stop", model=route.CHAT_MODEL, done=True):
    resp = Mock()
    resp.__enter__ = lambda _: resp
    resp.__exit__ = lambda *args: False
    lines = ["data: " + json.dumps({"model": model, "choices": [
        {"delta": {"content": content}, "finish_reason": reason}]}), 'data: {"choices":[]}']
    if done:
        lines.append("data: [DONE]")
    resp.iter_lines.return_value = lines
    return resp


def test_no_fallback_or_model_override(pinned, monkeypatch):
    stream = Mock(return_value=_resp())
    monkeypatch.setattr(adapter.httpx, "stream", stream)
    result = adapter.llm_adapter.chat(MSG, model="costly-model", stream=False, enable_thinking=True)
    assert result == "完成" and stream.call_count == 1
    args, kwargs = stream.call_args
    assert args == ("POST", "https://api.siliconflow.cn/v1/chat/completions")
    assert kwargs["trust_env"] is False
    assert kwargs["json"] == dict(model="Qwen/Qwen3-8B", messages=MSG, stream=True, enable_thinking=False)
    assert FAKE_KEY not in str(adapter.active_provider().redacted())


def test_key_alone_does_not_opt_in(monkeypatch):
    monkeypatch.delenv("SONAR_MODEL_ROUTE", raising=False)
    monkeypatch.setenv("SILICONFLOW_API_KEY", FAKE_KEY)
    monkeypatch.setattr(adapter._store, "active", lambda: "existing")
    assert adapter.active_provider() == "existing"


def test_missing_or_invalid_configuration_never_uses_default(pinned, monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY")
    with pytest.raises(RuntimeError, match="SILICONFLOW_API_KEY"):
        adapter.llm_adapter.chat(MSG)
    monkeypatch.setenv("SONAR_MODEL_ROUTE", "typo")
    with pytest.raises(RuntimeError, match="SONAR_MODEL_ROUTE"):
        adapter.active_provider()


@pytest.mark.parametrize("content,reason,model", [
    ("  ", "stop", route.CHAT_MODEL), ("partial", "length", route.CHAT_MODEL),
    ("partial", None, route.CHAT_MODEL), ("text", "stop", "other-model"),
    (FAKE_KEY, "stop", route.CHAT_MODEL), ("partial", "content_filter", route.CHAT_MODEL)])
def test_incomplete_or_wrong_responses_not_cached(content, reason, model, pinned, monkeypatch, caplog):
    from storage import cache
    put = Mock()
    monkeypatch.setattr("app_config.LLM_CACHE_ENABLED", True)
    monkeypatch.setattr(cache, "get_str", lambda *a: None)
    monkeypatch.setattr(cache, "set_str", put)
    monkeypatch.setattr(adapter.httpx, "stream", Mock(return_value=_resp(content, reason, model)))
    with pytest.raises(RuntimeError):
        adapter.llm_adapter.chat(MSG)
    assert not adapter.provider_health()[0]["ok"]
    assert FAKE_KEY not in caplog.text + str(adapter.provider_health())
    put.assert_not_called()


def test_legacy_end_marker_still_supported():
    assert adapter._read_stream(_resp(reason=None)) == "完成"
    for bad in [_resp(content=""), _resp(reason="length"), _resp(reason=None, done=False)]:
        with pytest.raises(adapter.IncompleteResponse):
            adapter._read_stream(bad)


def test_extra_requests_disabled(pinned, monkeypatch, tmp_path):
    from llm.vision import describe_images
    from kb import ocr, rerank
    from knowledge import service
    monkeypatch.setenv("KB_RERANK_ENDPOINT", "http://disabled.invalid")
    monkeypatch.setenv("KB_RERANK_MODEL", "other")
    monkeypatch.setattr(ocr, "KB_OCR_ENABLED", True)
    monkeypatch.setattr(service, "_load_sdk", lambda *_: pytest.fail("external SDK"))
    assert not rerank.RerankClient().available()
    assert service.GraphRAGService(tmp_path).sdk is None
    assert describe_images([b"PNG"], "test") is None
    assert ocr.ocr_image_bytes(b"PNG") is None
    assert embeddings.embed_texts(["test"]) is None
    with pytest.raises(RuntimeError, match="多模态"):
        adapter.llm_adapter.chat([{"role": "user", "content": [{"type": "image_url"}]}])


def test_embeddings_require_separate_opt_in_and_shape(pinned, monkeypatch):
    monkeypatch.setenv("SONAR_CLOUD_EMBEDDINGS", "1")
    monkeypatch.setattr(embeddings, "KB_EMBED_MODEL", route.EMBED_MODEL)
    monkeypatch.setattr(embeddings, "KB_EMBED_DIM", 1024)
    data = [{"index": 0, "embedding": [1.] * 1024}, {"index": 1, "embedding": [0.] * 1024}]
    post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {"data": data}))
    monkeypatch.setattr(embeddings.httpx, "post", post)
    assert len(embeddings.embed_texts(["a", "b"])) == 2
    args, kwargs = post.call_args
    assert args == (route.ENDPOINT + "/embeddings",)
    assert kwargs["json"]["model"] == "BAAI/bge-m3" and not kwargs["trust_env"]
    data[1]["embedding"].pop()
    assert embeddings.embed_texts(["a", "b"]) is None
    monkeypatch.setattr(embeddings, "KB_EMBED_MODEL", "another-model")
    assert embeddings.embed_texts(["a"]) is None
    assert post.call_count == 2


def test_generated_code_has_no_application_credentials(pinned, monkeypatch):
    from cad_engine.sandbox import _execution_env
    monkeypatch.setenv("DATABASE_URL", FAKE_KEY)
    monkeypatch.setenv("LLM_API_KEY", FAKE_KEY)
    assert "SILICONFLOW_API_KEY" not in _execution_env()
    assert FAKE_KEY not in _execution_env().values()


def test_8b_document_reservation_matches_short_report(pinned, monkeypatch):
    from agents.a2_scheme import agent
    monkeypatch.setattr(agent, "window", lambda: 32768)
    assert agent._limits() == (2048, 2048)
    monkeypatch.delenv("SONAR_MODEL_ROUTE")
    assert agent._limits() == (2048, 8192)


def test_8b_waits_for_the_next_window_when_no_retry_hint(pinned, monkeypatch):
    import httpx
    monkeypatch.setattr(adapter, "LLM_MAX_RETRIES", 2)
    monkeypatch.setattr(adapter, "LLM_BACKOFF_MAX_S", 75)
    monkeypatch.setattr(adapter, "SILICONFLOW_COOLDOWN_S", 65)
    delay = Mock()
    monkeypatch.setattr(adapter.time, "sleep", delay)
    request = httpx.Request("POST", "https://example.invalid")
    exc = httpx.HTTPStatusError("limited", request=request, response=httpx.Response(429))
    monkeypatch.setattr(adapter.httpx, "stream", Mock(side_effect=[exc, _resp()]))
    assert adapter.llm_adapter.chat(MSG) == "完成"
    delay.assert_called_once_with(65)


def test_solo_worker_separates_successful_streams_without_sleep_on_first_or_idle(pinned, monkeypatch):
    monkeypatch.setattr(adapter, "_last_cloud_completion", None)
    monkeypatch.setattr(adapter, "WORKER_INTERVAL_S", 75)
    clock = Mock(return_value=100.)
    delay = Mock()
    monkeypatch.setattr(adapter.time, "monotonic", clock)
    monkeypatch.setattr(adapter.time, "sleep", delay)
    monkeypatch.setattr(adapter.httpx, "stream", Mock(side_effect=[_resp(), _resp(), _resp()]))
    assert adapter.llm_adapter.chat(MSG) == "完成"
    delay.assert_not_called()
    clock.return_value = 120.
    assert adapter.llm_adapter.chat(MSG) == "完成"
    clock.return_value = 300.
    assert adapter.llm_adapter.chat(MSG) == "完成"
    delay.assert_called_once_with(55)
