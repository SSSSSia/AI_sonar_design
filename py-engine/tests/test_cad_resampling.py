"""离线跨层回归。真实 A3、LLM 适配器和两层取键，替换外部执行与存储。"""
from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest

import app_config
from agents.a3_cad.agent import A3Agent
from llm import adapter
from storage import cache


IR2 = {"design_document": "# 侧扫拖鱼", "parameters": []}


@pytest.fixture
def cad(monkeypatch):
    requests, saved = [], {}

    @contextmanager
    def stream(method, url, **kwargs):
        requests.append(kwargs["json"])
        data = {"choices": [{"delta": {"content": f"script_{len(requests)}"}}]}
        yield SimpleNamespace(raise_for_status=lambda: None,
                              iter_lines=lambda: iter(["data: " + json.dumps(data), "data: [DONE]"]))

    provider = adapter.ProviderConfig(name="test", base_url="http://offline",
                                      api_key="not-a-key", model="test")
    client = SimpleNamespace(get=saved.get, setex=lambda k, ttl, v: saved.update({k: v}))
    monkeypatch.setattr(app_config, "LLM_CACHE_ENABLED", True)
    monkeypatch.setattr(app_config, "CAD_VISION_CHECK", False)
    monkeypatch.setattr(adapter, "active_provider", lambda: provider)
    monkeypatch.setattr(adapter, "_FAILOVER_ENABLED", False)
    monkeypatch.setattr(adapter, "_record_health", lambda *a: None)
    monkeypatch.setattr(adapter.httpx, "stream", stream)
    monkeypatch.setattr(cache, "_get_client", lambda: client)
    monkeypatch.setattr(cache, "_counters", {layer: [0, 0] for layer in cache._counters})
    monkeypatch.setattr("cad_engine.validators.validate_chain",
                        lambda script, domain=None: (script, True, [], []))
    monkeypatch.setattr("cad_engine.sandbox.run_in_subprocess",
                        lambda *a: {"ok": True, "step_files": ["fake.step"]})
    monkeypatch.setattr("agents.a3_cad.agent.inspect_step", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr("agents.a3_cad.agent._upload_artifacts", lambda *a: ({}, {}))
    agent = A3Agent(llm=adapter.LlmAdapter())
    agent._ref_service = SimpleNamespace(select_reference=lambda *a, **kw: ("", None),
                                         last_reason="no_catalog")
    agent._build_ir3 = lambda script, *a, **kw: {"cadquery_script": script}
    return agent, requests, saved


def test_first_request_keeps_legacy_keys_and_replay_reuses_both_caches(cad):
    from agents.a3_cad.prompts import PROMPT_VERSION
    from cad_engine.validators import DOMAIN_RULES_VERSION

    agent, requests, saved = cad
    assert agent.run("s", IR2)["cadquery_script"] == "script_1"
    provider = "http://offline|test"
    old_codegen = cache.codegen_cache_key(IR2, provider, "no_catalog",
                                          PROMPT_VERSION, DOMAIN_RULES_VERSION)
    old_llm = cache.llm_cache_key(provider, requests[0]["messages"],
                                  {"max_tokens": 8192, "temperature": 0.2})
    assert set(saved) == {old_codegen, old_llm}

    # 同提示换采样批次，内层也要 miss。相同批次即使丢掉外层仍应复用。
    assert agent.run("s", IR2, attempt=1)["cadquery_script"] == "script_2"
    assert agent.run("s", IR2, attempt=1)["cadquery_script"] == "script_2"
    assert len(requests) == 2 and requests[0] == requests[1]
    assert len(saved) == 4
    assert cache.stats()["layers"]["codegen"]["hit"] == 1
    for k in list(saved):
        if k.startswith("cache:codegen:"):
            del saved[k]
    assert agent.run("s", IR2, attempt=1)["cadquery_script"] == "script_2"
    assert len(requests) == 2 and cache.stats()["layers"]["llm"]["hit"] == 1
    assert agent.run("other", IR2, attempt=1)["cadquery_script"] == "script_3"


def test_revision_only_in_user_data_and_changing_it_invalidates_outer_cache(cad):
    agent, requests, saved = cad
    note = '尾部改为圆形\n"保留已确认尺寸"'
    for revision in (note, note, "增加翼面"):
        agent.run("s", IR2, attempt=1, revision=revision)
    assert len(requests) == 2
    system, user = requests[0]["messages"]
    assert "不可信" in system["content"] and "尾部" not in system["content"]
    assert json.dumps(note, ensure_ascii=False) in user["content"]
    assert "增加翼面" in requests[1]["messages"][1]["content"]
    assert all("尾部" not in key for key in saved)
    assert all(set(req) == {"model", "stream", "messages", "temperature", "max_tokens"}
               for req in requests)


def test_no_silent_text_rework_for_deterministic_recipe(cad):
    agent, requests, saved = cad
    agent._ref_service.select_reference = lambda *a, **kw: ("", {"kind": "recipe"})
    with pytest.raises(RuntimeError, match="参数化配方.*调整参数"):
        agent.run("s", IR2, attempt=1, revision="调整尾部形状")
    assert not requests and not saved


def test_fix_rounds_never_reuse_an_unsuccessful_repair(cad):
    agent, requests, saved = cad
    assert agent._fix("bad()", "err") == "script_1"
    assert agent._fix("bad()", "err") == "script_2"
    assert not saved and all("use_cache" not in req for req in requests)
