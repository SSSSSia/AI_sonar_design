"""No network or real API keys."""
from unittest.mock import Mock

import pytest

from agent_eval import graph_cloud as cloud


def test_probe_without_send_is_local(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["graph_cloud"])
    monkeypatch.setattr(cloud, "inputs", lambda: {"array": {}})
    monkeypatch.setattr(cloud, "Session", None)
    cloud.run()
    assert "no requests" in capsys.readouterr().out


def test_scope_is_fixed_and_single_provider(monkeypatch):
    monkeypatch.setenv("SANITIZE_LLM_CONTENT", "0")
    client = Mock()
    client.post.return_value.json.return_value = dict(model=cloud.MODEL, choices=[
        {"finish_reason": "stop", "message": {"content": "[]"}}])
    model = cloud.Session(client, "dummy-token")
    text = "示例 pk-" + "a" * 45
    for _ in range(2):
        assert model.chat([dict(role="user", content=text)], max_tokens=8000) == "[]"
    with pytest.raises(RuntimeError):
        model.chat([], max_tokens=10)
    assert client.post.call_count == 2
    for call, n in zip(client.post.call_args_list, (1536, 2304), strict=True):
        assert call.args == ("https://api.siliconflow.cn/v1/chat/completions",)
        data = call.kwargs["json"]
        assert data["model"] == "Qwen/Qwen3-8B" and data["max_tokens"] == n
        assert "pk-" not in data["messages"][0]["content"]
        assert "dummy-token" not in str(data)


def test_truncation_stops_without_local_fallback():
    client = Mock()
    client.post.return_value.json.return_value = dict(choices=[
        {"finish_reason": "length", "message": {"content": "[]"}}])
    model = cloud.Session(client, "dummy-token")
    for _ in range(2):
        with pytest.raises(RuntimeError):
            model.chat([], max_tokens=1)
    assert client.post.call_count == 1 and not model.calls and model.failed


def test_no_unlisted_library(monkeypatch, tmp_path):
    monkeypatch.setattr(cloud, "DOC", tmp_path)
    monkeypatch.setattr(cloud, "OUT", tmp_path)
    monkeypatch.setattr(cloud, "CASES", ["array"])
    (tmp_path / (cloud.STEM + ".csv")).write_text("版本,任务,回件SHA256\nsources,array,x\n", encoding="utf8")
    monkeypatch.setattr(cloud, "digest", lambda p: "x")
    monkeypatch.setattr(cloud, "read", lambda p: dict(ir1=dict(
        retrieved_context=[dict(doc_id="business", kb_id="a")])))
    with pytest.raises(ValueError):
        cloud.inputs()
