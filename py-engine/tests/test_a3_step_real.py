"""Offline replay. Real CadQuery and STEP files, scripted LLM, no network or persistence."""
from copy import deepcopy
import tempfile
from types import SimpleNamespace

import pytest

from agents.a3_cad import agent as a3


SCRIPTS = {
    "valid": "result=cq.Workplane('XY').box(100,20,20)",
    "undersized": "result=cq.Workplane('XY').box(10,20,20)",
    "shell": "result=cq.Workplane('XY').box(100,20,20).faces('+Z')",
    "broken": "open(os.path.join(OUTPUT_DIR,'bad.step'),'w').write('not a STEP')",
    "multi": ("result=cq.Workplane('XY').box(10,20,20)"
              ".add(cq.Workplane('XY').box(10,20,20).translate((90,0,0)))"),
}
REQUEST = {
    "parameters": [dict(name="总长", value=100, unit="mm", id="P-001",
                        source_type="estimated", source_ref="IR1.objectives")],
    "design_document": "直线刚性总长100 mm", "device_type": "侧扫声呐拖鱼",
}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    writes, uploads, executions, prompts = [], [], [], []
    original = a3.sandbox.run_in_subprocess

    def sandbox(*a, **kw):
        result = original(*a, **kw)
        executions.append(result["ok"])
        return result

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr("llm.adapter.active_provider", lambda: SimpleNamespace(base_url="offline", model="stub"))
    monkeypatch.setattr("app_config.CAD_VISION_CHECK", False)
    monkeypatch.setattr("storage.cache.get_json", lambda *a: None)
    monkeypatch.setattr("storage.cache.set_json", lambda *a: writes.append(a))
    monkeypatch.setattr(a3, "_upload_artifacts", lambda *a: (
        uploads.append(a) or {"bucket": "step-models", "object_key": "m.step"}, {}
    ))
    monkeypatch.setattr(a3.sandbox, "run_in_subprocess", sandbox)
    monkeypatch.setattr(a3, "CAD_INSPECT_TIMEOUT_S", 0)  # optional detailed segmentation disabled for both runs
    def make(first, fix=False):
        scripts = iter([SCRIPTS[first], SCRIPTS["valid"]])
        llm = SimpleNamespace(chat=lambda messages, **kw: prompts.append(messages) or next(scripts))
        agent = a3.A3Agent(llm=llm, fix_max_rounds=int(fix))
        agent._ref_service = SimpleNamespace(select_reference=lambda *a, **kw: (None, None), last_reason="no_match")
        return agent
    return make, writes, uploads, executions, prompts


@pytest.mark.parametrize("case,want", [
    ("valid", "1 个有效实体"),
    ("undersized", "对角线仅 30 mm"),
    ("shell", "没有三维实体"),
    ("broken", "无法重新导入"),
    ("multi", "2 个有效实体"),
])
def test_publication_before_after(case, want, setup):
    make, writes, uploads, executions, prompts = setup
    agent = make(case)
    allowed = case in ("valid", "multi")
    try:
        result = agent.run("s", REQUEST)
    except RuntimeError as exc:
        assert not allowed
        detail = str(exc)
    else:
        assert allowed
        detail = result["geometry_summary"]["detail"]
    # The earlier acceptance condition was sandbox success. No switch to bypass validation.
    assert executions == [True] and len(prompts) == 1
    assert len(writes) == len(uploads) == int(allowed)
    assert want in detail
    print(f"{case} sandbox={executions[0]} publish={bool(uploads)} cache={bool(writes)} {detail}")


def test_one_real_correction(setup, monkeypatch):
    make, writes, uploads, executions, prompts = setup
    agent = make("undersized", fix=True)
    monkeypatch.setattr(a3, "CAD_INSPECT_TIMEOUT_S", 90)
    before = deepcopy(REQUEST)
    ir3 = agent.run("s", REQUEST)
    assert len(prompts) == 2 and executions == [True, True]
    assert "对角线仅 30 mm" in prompts[1][1]["content"]
    assert len(uploads) == 1 and not writes and REQUEST == before
    summary = ir3["geometry_summary"]
    assert summary["bbox_mm"] == pytest.approx([100, 20, 20], abs=.001)
    assert "修复 1 轮" in summary["detail"]
    print("repair", summary)
