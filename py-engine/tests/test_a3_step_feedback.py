"""A3 dispatch tests. External I/O is replaced, including the geometry reader."""
from copy import deepcopy
import subprocess
from types import SimpleNamespace

import pytest

from agents.a3_cad import agent as a3
from agents.a3_cad import step_feedback as reader

REQUEST = dict(
    design_document="侧扫声呐拖鱼。对称安装。",
    device_type="侧扫声呐拖鱼",
    parameters=[dict(name="总长", id="P-001", value=100, unit="mm",
                     source_type="estimated", source_ref="IR1.objectives")],
)
OK = {"ok": True, "solid_count": 1}
FAIL = {"ok": False, "retryable": True, "error": "总长要求 100 mm，STEP 实测 10 mm"}


@pytest.fixture
def isolated(monkeypatch):
    calls = SimpleNamespace(chat=[], cache=[], upload=[], inspect=[])
    monkeypatch.setattr("llm.adapter.active_provider", lambda: SimpleNamespace(base_url="offline", model="stub"))
    monkeypatch.setattr("app_config.CAD_VISION_CHECK", False)
    monkeypatch.setattr("storage.cache.get_json", lambda *a: None)
    monkeypatch.setattr("storage.cache.set_json", lambda *a: calls.cache.append(a))
    monkeypatch.setattr(a3, "_upload_artifacts", lambda *a: (
        calls.upload.append(a) or {"bucket": "step-models", "object_key": "m.step"}, {}
    ))
    monkeypatch.setattr(a3.A3Agent, "_inspect_step", lambda *a: None)
    monkeypatch.setattr(a3.sandbox, "run_in_subprocess", lambda *a: {"ok": True, "step_files": ["m.step"]})
    monkeypatch.setattr(a3, "inspect_step", lambda *a, **k: calls.inspect.append(a) or FAIL)
    agent = a3.A3Agent(llm=SimpleNamespace(chat=lambda m, **kw: calls.chat.append(m) or "fixed"), fix_max_rounds=1)
    agent._ref_service = SimpleNamespace(select_reference=lambda *a, **kw: (None, None), last_reason="no_match")
    return agent, calls


def test_bad_cached_script_cannot_bypass_readback(isolated, monkeypatch):
    agent, seen = isolated
    monkeypatch.setattr("storage.cache.get_json", lambda *a: {"script": "cached"})
    outcomes = iter([FAIL, OK])
    monkeypatch.setattr(a3, "inspect_step", lambda *a, **k: seen.inspect.append(a) or next(outcomes))
    snapshot = deepcopy(REQUEST)
    ir3 = agent.run("s", REQUEST)
    assert len(seen.chat) == 1 and len(seen.inspect) == 2
    prompt = seen.chat[0][1]["content"]
    assert "STEP 实测不符" in prompt and FAIL["error"] in prompt and "对称安装" in prompt
    assert len(seen.upload) == 1 and not seen.cache and REQUEST == snapshot
    assert "修复 1 轮" in ir3["geometry_summary"]["detail"]


def test_execution_failure_and_geometry_share_budget(isolated, monkeypatch):
    agent, seen = isolated
    outcomes = iter([{"ok": False, "error": "bad script"}, {"ok": True, "step_files": ["m.step"]}])
    monkeypatch.setattr(a3.sandbox, "run_in_subprocess", lambda *a: next(outcomes))
    with pytest.raises(RuntimeError, match="1 轮修复后仍失败.*100 mm"):
        agent.run("s", REQUEST)
    assert len(seen.chat) == 2 and len(seen.inspect) == 1
    assert not seen.upload and not seen.cache


def test_recipe_never_rewritten_on_geometry_failure(isolated, monkeypatch):
    agent, seen = isolated
    agent._ref_service.select_reference = lambda *a, **kw: ("recipe", {"kind": "recipe", "file": "recipe.py", "grade": "exact_type"})
    monkeypatch.setattr(agent, "_build_from_recipe", lambda *a: ("recipe", {}))
    with pytest.raises(RuntimeError, match="0 轮修复后仍失败"):
        agent.run("s", REQUEST)
    assert not seen.chat and not seen.upload and not seen.cache and len(seen.inspect) == 1


@pytest.mark.parametrize("issue", ["timeout", "crash", "garbage"])
def test_reader_infrastructure_error_does_not_spend_repairs(isolated, monkeypatch, issue):
    agent, seen = isolated
    def run(*a, **kw):
        if issue == "timeout":
            raise subprocess.TimeoutExpired("inspect", 60)
        return SimpleNamespace(returncode=int(issue == "crash"), stdout="SONAR_STEP_CHECK=[invalid")
    monkeypatch.setattr(reader.subprocess, "run", run)
    monkeypatch.setattr(a3, "inspect_step", reader.inspect_step)
    with pytest.raises(RuntimeError, match="STEP 实体验收"):
        agent.run("s", REQUEST)
    assert len(seen.chat) == 1 and not seen.upload and not seen.cache


@pytest.mark.parametrize("name,value,unit,device,failed", [
    ("X轴总长", 0.1, "m", "拖鱼", False), ("Y向总长", 100, "mm", "拖鱼", True),
    ("总长", 1, "m", "侧扫声呐拖鱼", True), ("总长", 1, "m", "柔性拖线阵", False),
    ("总长", "≤1", "m", "拖鱼", False), ("总长", 500, "", "拖鱼", False),
    ("工作深度", 200, "m", "拖鱼", False), ("主体耐压段长度", 200, "m", "拖鱼", False),
])
def test_no_guessing_from_local_or_ambiguous_dimensions(name, value, unit, device, failed):
    param = dict(name=name, value=value, unit=unit)
    assert bool(reader._dimension_error([100., 10., 30.], [param], device)) is failed
