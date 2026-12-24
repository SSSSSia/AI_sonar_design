"""真实 Agent 逻辑 + 固定规划与检索回件。默认不连接数据库、模型或外部服务。"""
from __future__ import annotations

import argparse
from collections import Counter
from importlib.metadata import version
import json
import sys
from types import SimpleNamespace

from observability import agent_trace
from agents.a1_requirement.agent import A1Agent
from agents.a2_scheme.agent import A2Agent
from agents.a5_knowledge.agent import A5Agent
from knowledge.service import RetrievalResult
from services import design_memory as memory
from solver.parameter_policy import cad_input

REF = dict(id="a"*32, key="spacing", name="阵元间距", value="25", unit="mm",
           source_session_id="b"*32, source_ir2_version=3,
           conditions={"device_type": "线列阵", "frequency_hz": "30000"})


def store_contract() -> dict:
    """Optional, synthetic data only. Demonstrate exact per-user/per-project recall."""
    from langgraph.store.memory import InMemoryStore

    store = InMemoryStore()
    ns = ("designer-a", "project-a", "approved")
    key = REF["key"]
    store.put(ns, key, REF)
    assert not store.search(("designer-b", "project-a", "approved"))
    assert not store.search(("designer-a", "project-b", "approved"))
    selected, = store.search(ns, filter={"key": key})
    item = selected.value
    assert item == REF
    store.put(ns, key, {**REF, "id": "c"*32, "value": "35"})
    assert store.get(ns, key).value["value"] == "35" and item["value"] == "25"
    store.delete(ns, key)
    assert store.get(ns, key) is None
    print("LangGraph InMemoryStore", version("langgraph-checkpoint"), "隔离 / 过滤 / 替换 / 删除均符合预期")
    return item


@agent_trace.traced("evaluation.project_memory")
def replay(ref: dict) -> None:
    for device, name, value, expected in [
        ("线列阵", "Spacing", "40 mm", "current"),
        ("线列阵", "工作频率", "60 kHz", "pending"),
        ("线列阵", "阵列类型", "线列阵", "pending"),
        ("线列阵", "工作频率", "30 kHz", "suggest"),
        ("圆阵", "工作频率", "30 kHz", "pending"),
    ]:
        request = dict(raw_text=f"核对{device}，{name} {value}", memory_refs=[ref])
        query = "水听器的外径和长度参数"
        answer = dict(objectives=[dict(dimension=name, value=value, explicit=True)],
                      sub_queries=[query, "壳体", "材料", "结构"], missing_items=[], device_type=device)

        def chat(messages, **_):
            assert "25 mm" not in str(messages) and ref["id"] not in str(messages)
            return json.dumps(answer)

        def batch(queries, kb_ids):
            q, = queries
            assert kb_ids == ["demo"]
            return [RetrievalResult("", "bm25", hits=[
                dict(doc_id="doc", location="p1", text="水听器长度为 80 mm。" if "水听器" in q else "说明材料。")
            ])]

        a1 = A1Agent(SimpleNamespace(chat=chat), kb_batch=batch)
        plan = memory.record_selection(request, a1.run(request, kb_ids=["demo"]))
        entry = plan["retrieval_trace"][0]
        calls = [a["query"] for t in plan["retrieval_trace"] for a in t["attempts"]]
        assert all("25" not in q and ref["id"] not in q for q in calls)
        assert entry["decision"] == "review" and entry["attempts"][1]["query"] == "水听器 外径"
        assert any("水听器的外径" in gap for gap in plan["missing_items"])
        sent = []

        def scheme_chat(messages, **_):
            sent.append(json.dumps(messages, ensure_ascii=False))
            return "[]" if len(sent) == 1 else "以本次明确设计要求为准。"

        draft = A2Agent(SimpleNamespace(chat=scheme_chat)).run(plan)
        assert len(sent) == 2 and draft["design_document"].startswith("以本次")
        assert all(ref["id"] not in text and "25 mm" not in text and "memory_refs" not in text for text in sent)
        ir2 = memory.compare(plan, draft)
        item, = ir2["memory_review"]
        assert item["status"] == expected, item
        assert all(r["name"] != "阵元间距" for r in ir2["parameters"])
        if value == "60 kHz":
            assert "阵元间距的适用条件与设计依据 频率 60 kHz" in calls
        if expected == "current":
            assert item["current"]["value"] in ("40", "40.0")
            model = cad_input(ir2)
            assert "memory_review" not in model and ref["id"] not in str(model)
        print(device, name, value, "→", expected, item["scope_check"]["state"])
    print("仅命中水听器长度 → 补查外径 → 仍缺外径时交人工核对")
    print("固定 A2 抽参与撰写回件，五组输入均未向模型传递记忆标识和 25 mm")


def snapshot(raw: dict) -> None:
    """Re-filter historical candidates as fixed inputs. No writeback or new generation."""
    previous = raw["IR5"]["candidates"]
    llm = SimpleNamespace(chat=lambda *args, **kw: json.dumps({"candidates": previous}))
    current = A5Agent(llm=llm).run(raw["IR1"], raw["IR2"], raw["IR4"])
    assert current["writeback_status"] == "pending"

    def counts(rows):
        return dict(Counter(c["type"] for c in rows))
    print("固定 IR5 原候选", counts(previous), "复核后", counts(current["candidates"]))
    kept = {c["payload"].get("name") for c in current["candidates"] if c["type"] == "constraint"}
    for c in previous:
        if c["type"] == "constraint" and c["payload"].get("name") not in kept:
            print("排除", c["payload"].get("name"))


@agent_trace.traced("evaluation.handoff")
def handoff(raw: dict) -> None:
    """Fixed Java temp-table fixture. The model, search and user interfaces are not live."""
    from ir_contract import validate_ir

    validate_ir("IR0", raw)
    old, = raw["memory_refs"]
    assert old["key"] == "hull_radius" and old["value"] == "10" and old["unit"] == "cm"
    assert raw["raw_text"] == "侧扫声呐拖鱼，主体半径改为 120 mm。"
    plan = dict(device_type="侧扫声呐拖鱼", objectives=[dict(dimension="主体半径", value=120,
                unit="mm", explicit=True)], sub_queries=["总体布局", "密封", "工况", "装配"])
    issued, prompts = [], []

    def retrieve(qs, kb_ids):
        assert kb_ids == ["demo"]
        issued.extend(qs)
        return [RetrievalResult("", "bm25", hits=[dict(doc_id="D", location="p1", text="仅限试验使用。")])]

    def respond(messages, **kwargs):
        prompts.append(json.dumps(messages, ensure_ascii=False))
        return (json.dumps(plan), "[]", "# 侧扫声呐拖鱼")[len(prompts)-1]

    model = SimpleNamespace(chat=respond)
    ir1 = memory.record_selection(raw, A1Agent(model, kb_batch=retrieve).run(raw, kb_ids=["demo"]))
    ir2 = memory.compare(ir1, A2Agent(model).run(ir1))
    verdict, = ir2["memory_review"]
    assert verdict["status"] == "current" and verdict["scope_check"]["missing"] == ["depth_m"]
    assert ir2["task_memory"]["notes"] and len(prompts) == 3 and sorted(issued) == sorted(plan["sub_queries"])
    for value in [*issued, *prompts]:
        assert old["id"] not in value and "10 cm" not in value and "memory_refs" not in value
    cad = cad_input(ir2)
    assert not set(cad) & {"memory_review", "task_memory", "context_usage"}
    new, = [p for p in cad["parameters"] if p["name"] == "主体半径"]
    assert new["source_ref"] == "IR1.objectives" and float(new["value"]) == 120 and new["unit"] == "mm"
    print("HANDOFF 10 cm -> 120 mm")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("回放需要启用断言，请去掉 Python -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--langgraph", action="store_true", help="可选，仅测试官方内存 Store，用虚拟记录")
    parser.add_argument("--snapshot-stdin", action="store_true", help="标准输入为一个脱敏的 IR1/2/4/5 JSON 对象")
    parser.add_argument("--handoff-stdin", action="store_true", help="仅供项目记忆跨语言临时表测试")
    args = parser.parse_args()
    if args.handoff_stdin:
        handoff(json.load(sys.stdin))
        sys.exit(0)
    replay(store_contract() if args.langgraph else REF)
    if args.snapshot_stdin:
        snapshot(json.load(sys.stdin))
