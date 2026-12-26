"""Execution boundary checks. No daemon or network access required."""

import tempfile
from unittest.mock import Mock

import pytest

from cad_engine import execution, sandbox


@pytest.mark.parametrize("mode,image", [("other", "unused"), ("container", ""), ("container", "--bad"),
                                        ("container", "sonar/cad:local")])
def test_fails_closed_with_no_runtime(mode, image, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("SONAR_CAD_SANDBOX", mode)
    monkeypatch.setenv("SONAR_CAD_IMAGE", image)
    monkeypatch.setattr(execution.shutil, "which", lambda _: None)
    run = Mock(side_effect=AssertionError("must not invoke host python"))
    monkeypatch.setattr(execution.subprocess, "Popen", run)
    r = sandbox.run_in_subprocess("pass")
    assert not r["ok"] and not r["step_files"] and r["error"]
    run.assert_not_called()


def test_container_run_command_has_limited_mounts_and_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("SONAR_CAD_IMAGE", "sonar/cad:local")
    monkeypatch.setattr(execution.shutil, "which", lambda _: "/bin/docker")
    script = tmp_path / "script.py"
    script.write_text("pass")
    output = tmp_path / "out"
    output.mkdir()
    cmd = execution._container_command(script, output, "test", "temporary")
    assert "--network=none" in cmd and "--read-only" in cmd and "--pull=never" in cmd
    assert "--cap-drop=ALL" in cmd and "--security-opt=no-new-privileges" in cmd
    assert not cmd[cmd.index("--user")+1].startswith("0:")
    assert "--memory=2g" in cmd and "--pids-limit=64" in cmd and "--cpus=2" in cmd
    assert "--no-healthcheck" in cmd and "core=0:0" in cmd
    for hidden in ("app", "contracts"):
        assert f"/{hidden}:ro,nosuid,nodev,noexec,size=64k,mode=0555" in cmd
    assert [v for v in cmd if v.startswith("type=bind")] == [
        f"type=bind,source={script},target=/input.py,readonly", f"type=bind,source={output},target=/out"]


def test_step_validation_checks_host_file_in_container_and_local_modes(tmp_path):
    out = tmp_path / "output"
    out.mkdir()
    good = out / "demo.step"
    good.write_bytes(b"sample")
    assert execution.validated_steps("trusted-local", out, [str(good)]) == [good]
    assert execution.validated_steps("container", out, ["/out/demo.step"]) == [good]
    for path in ("/out/../demo.step", "/other/demo.step", "/out/demo.step:other", "/out/nested/a.step"):
        with pytest.raises(execution.ExecutionError):
            execution.validated_steps("container", out, [path])
    with pytest.raises(execution.ExecutionError):
        execution.validated_steps("trusted-local", out, [str(good), str(good)])
    (tmp_path / "copy.step").hardlink_to(good)
    with pytest.raises(execution.ExecutionError):
        execution.validated_steps("trusted-local", out, [str(good)])


@pytest.mark.parametrize(("script", "error"), [
    ("print('z'*4096, flush=True)", "控制台输出"),
    ("open(sys.argv[2]+'/demo.step','wb').write(b'z'*4096)", "输出大小"),
    ("import time; time.sleep(10)", "执行超时"),
])
def test_limits_without_importing_cadquery(tmp_path, monkeypatch, script, error):
    monkeypatch.setattr(execution, "MAX_RESULT", 1024)
    monkeypatch.setattr(execution, "MAX_CONSOLE", 1024)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(sandbox, "_PRELUDE", "import sys\n"+script+"\nimport time;time.sleep(5)")
    monkeypatch.setenv("SONAR_CAD_SANDBOX", "trusted-local")
    result = sandbox.run_in_subprocess("pass", time_limit_s=1)
    assert not result["ok"] and error in result["error"]


def test_duplicate_markers_cannot_authorize_output(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    marker = '__SANDBOX_RESULT__{"ok":true,"step_files":["/out/test.step"]}\n'
    monkeypatch.setattr(sandbox, "execute", lambda *args: marker*2)
    result = sandbox.run_in_subprocess("pass")
    assert result["ok"] is False and "重复" in result["error"]
