"""The actual launcher must not start services while these tests run."""
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import start_stack as stack


@pytest.fixture
def launcher(monkeypatch):
    monkeypatch.setattr(stack, "powershell", lambda *_: "clear")
    monkeypatch.setattr(stack, "listening", lambda _: False)
    monkeypatch.setattr(stack, "run", lambda *_: pytest.fail("no CLI"))
    monkeypatch.setattr(stack, "ensure_engine", lambda: pytest.fail("no Docker"))
    monkeypatch.setenv("SONAR_MODEL_ROUTE", "siliconflow-8b")
    monkeypatch.setenv("SILICONFLOW_API_KEY", "only-for-tests")
    monkeypatch.delenv("SONAR_CLOUD_EMBEDDINGS", raising=False)


@pytest.mark.parametrize("busy", ["busy", "", "unknown", RuntimeError(), "port"])
def test_aborts_before_engine(launcher, busy, monkeypatch):
    if busy == "port":
        monkeypatch.setattr(stack, "listening", lambda port: port == 11434)
    elif isinstance(busy, RuntimeError):
        monkeypatch.setattr(stack, "powershell", Mock(side_effect=busy))
    else:
        monkeypatch.setattr(stack, "powershell", lambda *_: busy)
    opts = Mock(check=False, stop=False, names=[], dry_run=False, preflight=False)
    with pytest.raises(RuntimeError, match="Ollama"):
        stack.dispatch(opts, None)


def test_offline_only(launcher, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["cmd", "--preflight"])
    stack.main()
    output = capsys.readouterr().out
    assert "Qwen/Qwen3-8B" in output and "only-for-tests" not in output
    monkeypatch.delenv("SILICONFLOW_API_KEY")
    with pytest.raises(RuntimeError, match="SILICONFLOW_API_KEY"):
        stack.main()


def test_cloud_token_not_in_unrelated_children(launcher, monkeypatch):
    for n in ["vite", "auth", "gateway", "notify", "biz", "workflow", None]:
        assert "SILICONFLOW_API_KEY" not in stack.child_env(n)
    for n in ["api", "worker"]:
        assert "SILICONFLOW_API_KEY" in stack.child_env(n)
    monkeypatch.delenv("SONAR_MODEL_ROUTE")
    assert "SILICONFLOW_API_KEY" not in stack.child_env("api")


def test_existing_worker_cannot_silently_reuse_old_route(launcher, monkeypatch):
    proc = {"pid": 4, "cmd": "python -m celery -A worker.celery_app worker --pool=solo"}
    live = {4: proc}
    owned = {"worker": proc}
    with pytest.raises(RuntimeError, match="worker"):
        stack.check_existing_route(owned, live, "ok")
    owned["_routes"] = {"worker": stack.route_stamp()}
    stack.check_existing_route(owned, live, "ok")
    monkeypatch.setenv("SONAR_CLOUD_EMBEDDINGS", "1")
    with pytest.raises(RuntimeError, match="worker"):
        stack.check_existing_route(owned, live, "ok")
    assert stack.model_label("Qwen/Qwen3-8B") == "Qwen/Qwen3-8B"
    assert stack.model_label("pk-something") == "未设置或已隐藏"
