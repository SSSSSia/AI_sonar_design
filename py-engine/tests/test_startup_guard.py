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
    for n in ["vite", "auth", "gateway", "notify", "app", "workflow", None]:
        assert "SILICONFLOW_API_KEY" not in stack.child_env(n)
    for n in ["api", "worker"]:
        assert "SILICONFLOW_API_KEY" in stack.child_env(n)
    monkeypatch.delenv("SONAR_MODEL_ROUTE")
    assert "SILICONFLOW_API_KEY" not in stack.child_env("api")


def test_read_only_check_never_prompts_for_a_cloud_key(launcher, monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY")
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    monkeypatch.setattr("getpass.getpass", lambda *_: pytest.fail("prompt in read-only check"))
    monkeypatch.setattr(stack, "docker_up", lambda: False)
    opts = Mock(check=True, stop=False, names=[], dry_run=False, preflight=False)
    with pytest.raises(RuntimeError, match="Docker"):
        stack.dispatch(opts, None)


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


def test_release_checks_require_migrations_and_new_handlers(launcher, monkeypatch, tmp_path):
    monkeypatch.setattr(stack, "jar_path", lambda name: tmp_path / (name + ".jar"))
    with pytest.raises(RuntimeError, match="app"):
        stack.check_release_jars()
    paths = ["db/migration/V26__workflow_outbox.sql", "db/migration/V27__project_visibility_and_cleanup.sql",
             "com/sonarcad/app/SonarApplication.class", "com/sonarcad/app/edge/EdgeAccessFilter.class",
             "com/sonarcad/workflow/mq/OutboxDispatcher.class",
             "com/sonarcad/notify/ws/SessionWebSocketHandler.class"]
    with stack.zipfile.ZipFile(stack.jar_path("app"), "w") as jar:
        for path in paths:
            jar.writestr("BOOT-INF/classes/" + path, b"test")
    stack.check_release_jars()


def test_one_backend_shared_service_identity(launcher, monkeypatch):
    monkeypatch.setenv("SONAR_INTERNAL_TOKEN", "test-value")
    assert stack.SERVICES == ("app",)
    for name in ("api", "worker", "app"):
        env = stack.child_env(name)
        assert env["SONAR_INTERNAL_TOKEN"] == "test-value"
        assert env["NOTIFY_BASE_URL"] == env["WORKFLOW_BASE_URL"] == "http://127.0.0.1:8080"
    assert "SONAR_INTERNAL_TOKEN" not in stack.child_env("vite")
    assert "SILICONFLOW_API_KEY" not in stack.child_env("app")


def test_spawn_keeps_logs_out_of_the_repository_root(launcher, monkeypatch, tmp_path):
    monkeypatch.setattr(stack, "ROOT", tmp_path)
    popen = Mock()
    monkeypatch.setattr(stack.subprocess, "Popen", popen)
    stack.spawn("worker", "logs-py-worker.log", tmp_path, ["test-worker"])
    log = tmp_path / "output" / "logs" / "logs-py-worker.log"
    assert log.is_file() and not (tmp_path / log.name).exists()
    assert Path(popen.call_args.kwargs["stdout"].name) == log


def test_app_required_before_other_services(launcher, monkeypatch):
    monkeypatch.setattr(stack, "probe", Mock(return_value="DOWN"))
    with pytest.raises(RuntimeError, match="app"):
        stack.wait_for_app(timeout=0)
    monkeypatch.setattr(stack, "probe", Mock(return_value="ok"))
    stack.wait_for_app(timeout=0)
    with pytest.raises(RuntimeError, match="app"):
        stack.wait_for_app(Mock(poll=Mock(return_value=1)))


def test_switching_result_backend_requires_idle_restart(launcher, monkeypatch):
    proc = {"pid": 4, "cmd": "python -m celery -A worker.celery_app worker --pool=solo"}
    monkeypatch.setenv("SONAR_LITE", "0")
    owned = {"worker": proc, "_routes": {"worker": stack.route_stamp()}}
    monkeypatch.setenv("SONAR_LITE", "1")
    with pytest.raises(RuntimeError, match="worker"):
        stack.check_existing_route(owned, {4: proc}, "ok")
