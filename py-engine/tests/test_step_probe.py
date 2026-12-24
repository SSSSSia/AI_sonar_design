"""常规测试不要求 Docker。SONAR_EVAL_TEST_DOCKER=1 另跑三个手写脚本。"""

import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from agent_eval import step_probe as step

_BOX = """import cadquery as cq
assy = cq.Assembly()
assy.add(cq.Workplane("XY").box(2, 3, 4), name="probe_box")
assy.save(os.path.join(OUTPUT_DIR, "sonar_model.step"), "STEP")
"""
_SUCCESS = dict(ok=True, bbox=[2, 3, 4], solids=1, connected=True, auto_exported=False)
_DOCKER = pytest.mark.skipif(os.getenv("SONAR_EVAL_TEST_DOCKER") != "1", reason="需显式启用容器测试")


def test_script_only_sent_as_stdin_data_to_pinned_container(monkeypatch):
    def capture(cmd, **opts):
        assert cmd[:2] == ["docker", "run"]
        assert {step.IMAGE, "--rm", "--pull=never", "--network=none", "--read-only",
                "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges"} <= set(cmd)
        assert not any(s in {"-v", "--env", "--privileged"} or s.startswith(("--volume", "--mount"))
                       for s in cmd)
        assert _BOX not in " ".join(cmd)
        assert json.loads(opts["input"])["code"] == _BOX
        for directory in ("/contracts", "/app", "/root"):
            assert any(arg.startswith(f"--tmpfs={directory}:ro,") for arg in cmd)
        assert opts["timeout"] == 120
        return SimpleNamespace(returncode=0, stdout=json.dumps(_SUCCESS).encode())

    monkeypatch.setattr(step.subprocess, "run", capture)
    assert step.probe(_BOX, [2, 3, 4])["ok"]


def test_bbox_checks_absolute_error_without_swapping_axes():
    raw = json.dumps(_SUCCESS).encode()
    assert step._result(raw, None)["within_tolerance"] is None
    assert step._result(raw, [3, 2, 5])["within_tolerance"]
    assert not step._result(raw, [3.00001, 3, 4])["within_tolerance"]
    assert not step._result(raw, [4, 3, 2])["within_tolerance"]
    many = json.dumps(dict(_SUCCESS, solids=25, connected=None)).encode()
    assert step._result(many, None)["connected"] is None


@pytest.mark.parametrize("raw", [
    b"", b"null", b"not-json", b'{"ok": true, "bbox": []}',
    b'{"error":"fake path and untrusted text"}',
    json.dumps(dict(_SUCCESS, bbox=[2, 3, float("nan")])).encode(),
    json.dumps(dict(_SUCCESS, solids=0)).encode(),
])
def test_malformed_or_untrusted_output_is_not_repeated(raw):
    result = step._result(raw, [2, 3, 4])
    assert not result["ok"] and result["bbox"] is result["within_tolerance"] is None
    assert len(result["error"]) <= 300 and "untrusted" not in result["error"]


def test_timeout_cleanup_targets_only_own_container(monkeypatch):
    commands = []

    def fake_run(cmd, **opts):
        commands.append(cmd)
        if len(commands) == 1:
            raise subprocess.TimeoutExpired(cmd, opts["timeout"])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(step.subprocess, "run", fake_run)
    assert step.probe(_BOX, None, timeout_s=2)["error"] == "timeout"
    first, cleanup = commands
    name = first[first.index("--name") + 1]
    assert name.startswith("sonarcad-eval-") and cleanup == ["docker", "rm", "-f", name]


@_DOCKER
def test_export_and_reimport_box_in_container():
    assert step.probe(_BOX, [2, 3, 4]) == dict(_SUCCESS, within_tolerance=True)


@_DOCKER
def test_container_syntax_error():
    assert step.probe("if (", None)["error"] == "SyntaxError"


@_DOCKER
def test_container_timeout():
    assert step.probe("import time\ntime.sleep(20)", None, timeout_s=4)["error"] == "timeout"
