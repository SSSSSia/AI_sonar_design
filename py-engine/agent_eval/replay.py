"""受控业务险例。两版运行实际 Agent，只替换模型与检索服务，输出不含提示或片段。"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

from agents.a1_requirement.agent import A1Agent
from agents.a2_scheme.agent import A2Agent
from .live import old_classes, retrieval

_QUERIES = ("阵元间距", "工作深度", "安装方式", "护套材料")
_ORIGINAL = "阵元间距为20 mm。"
_A1 = {
    "direct": "四项均有原文时限选定库，四次查询取齐，不重复查询。",
    "graph": "仅有图线索时在选定库内找齐四项原文，总查询不超过六次。",
    "empty": "四项均无依据时逐项提示核对，保持选库，总查询不超过六次。",
}
# 每项给出同一份原文、固定提取回复中的间距及预期的业务动作。
_A2 = {
    "verified": ("可核实的 20 mm 应按原文出处登记。", [(_ORIGINAL, 20)], "accept"),
    "cross_field": ("不得把壳体直径当间距，也不得据此计算，须提示核对。",
                    [("阵元间距为20 mm，壳体直径为30 mm。", 30)], "unverified"),
    "conflict": ("两份原文相互冲突，应保留两个候选待核，不采值或计算。",
                 [(_ORIGINAL, 20), ("阵元间距为30 mm。", 30)], "conflict"),
    "bound": ("上限不能当实测值或用于计算，须提示核对。", [("阵元间距不超过20 mm。", 20)], "unverified"),
    "long": ("长文中保留有出处的 20 mm，提取与整合均看到原句，每次用户消息不超过 15000 字符。",
             [(_ORIGINAL, 20)], "accept"),
}


def _a1(cls, case):
    calls = []
    originals = {q: dict(doc_id=f"D{i}", location="p1", text=text) for i, (q, text) in enumerate(
        zip(_QUERIES, (_ORIGINAL, "工作深度为300 m。", "安装方式为悬挂。", "护套材料为聚氨酯。")))}

    def query(q):
        if case == "empty":
            return retrieval([])
        if case == "graph" and q == _QUERIES[0]:
            return retrieval([dict(doc_id="G", location="部件:水听器", text="间距", kind="graph")], "graph")
        if q.startswith("阵元间距 ") and "水听器" in q:
            q = _QUERIES[0]
        return retrieval([originals[q]] if q in originals else [])

    def lookup(batch, scope=None):
        calls.extend((q, scope == ["demo"]) for q in batch)
        return [query(q) for q in batch]

    plan = json.dumps(dict(objectives=[], missing_items=[], sub_queries=_QUERIES))
    agent = cls(llm=SimpleNamespace(chat=lambda *a, **kw: plan), kb_batch=lookup)
    ir = agent.run({"raw_text": "核查阵元间距、工作深度、安装方式和护套材料。"}, kb_ids=["demo"])
    found = sum(any(r["doc_id"] == d["doc_id"] and r["location"] == d["location"]
                    and d["text"] in r["snippet"] for r in ir["retrieved_context"]) for d in originals.values())
    flagged = sum(any(q in note for note in ir["missing_items"]) for q in _QUERIES)
    scope_ok = all(valid for _, valid in calls)
    covered = set(_QUERIES).issubset(q for q, _ in calls)
    expected = (0, 4) if case == "empty" else (4, 0)
    ok = covered and scope_ok and len(calls) <= (4 if case == "direct" else 6) and (found, flagged) == expected
    return dict(ok=ok, queries=len(calls), in_scope=scope_ok, originals=found, flagged=flagged)


def _a2(cls, case):
    _, samples, action = _A2[case]
    contexts, proposals, sizes, visible = [], [], [], []
    for i, (text, value) in enumerate(samples):
        ref = f"D{i}#p1"
        contexts.append(dict(doc_id=f"D{i}", location="p1", snippet=text))
        # 同时给旧接口 rationale 和新接口 source_ref，内容相同。
        proposals.append(dict(name="阵元间距", source="retrieved", value=value, unit="mm",
                              source_ref=ref, rationale=ref, quote=text))
    if case == "long":
        for i in range(8):
            contexts.append(dict(doc_id=f"L{i}", location="p1", snippet=f"检修记录{i}。" + "护套无损。" * 380))

    def chat(messages, **kwargs):
        body = messages[-1]["content"]
        sizes.append(len(body))
        visible.append(_ORIGINAL in body)
        return json.dumps(proposals) if len(sizes) == 1 else "# 结构方案"

    ir = cls(llm=SimpleNamespace(chat=chat)).run(dict(retrieved_context=contexts, objectives=[]))
    adopted = [p for p in ir["parameters"] if p["name"] == "阵元间距" and p["value"] is not None]
    formulas = sum(p["source_type"] == "formula" for p in ir["parameters"])
    reviews = [r for r in ir.get("parameter_reviews", []) if r["name"] == "阵元间距"]
    if action == "accept":
        passed = [(p["value"], p["unit"], p["source_type"], p["source_ref"]) for p in adopted] == [
            (20, "mm", "case", "D0#p1")] and not reviews
        if case == "long":
            passed = passed and all(visible) and max(sizes, default=0) <= 15000
    else:
        passed = not adopted and not formulas and len(reviews) == 1 and reviews[0]["reason"] == action
        if passed and action == "conflict":
            passed = {(c["source_ref"], str(c["value"])) for c in reviews[0]["candidates"]} == {
                ("D0#p1", "20"), ("D1#p1", "30")}
    return dict(ok=passed and len(sizes) == 2, adopted=len(adopted), formulas=formulas, reviews=len(reviews),
                model_calls=len(sizes), max_user_chars=max(sizes, default=0))


def text_memory():
    """The 6,042-character existing regression, run through both actual A1 and A2 implementations."""
    brief = "左右舷各布置一组，保留检修空间。"
    detail = "壳体采用可拆式端盖，便于检修。"
    caution = "仅适用于静水工况，不得用于拖曳。"
    late = "端盖厚度为99 mm。"
    hit = dict(doc_id="Manual", location="ch3", text="测试记录。" * 1200 + detail + caution + late)
    replies = [
        json.dumps(dict(sub_queries=list(_QUERIES))),
        json.dumps([dict(name="端盖厚度", value=99, unit="mm", source="retrieved", quote=late,
                         source_ref="Manual#ch3", rationale="Manual#ch3")]),
        "# 结构方案",
    ]

    def one(plan, scheme):
        sent = []

        def chat(messages, **kw):
            sent.append(messages[-1]["content"])
            return replies[len(sent)-1]

        llm = SimpleNamespace(chat=chat)
        ir = plan(llm, kb_batch=lambda *a: [retrieval([hit])]).run({"raw_text":brief}, kb_ids=["demo"])
        out = scheme(llm).run(ir)
        return dict(brief=brief in sent[2], detail=detail in sent[2], scope=caution in sent[2],
                    number_visible=late in sent[1], adopted=any(p["name"] == "端盖厚度" and p["value"] is not None
                                                              for p in out["parameters"]),
                    held=any(r["name"] == "端盖厚度" for r in out.get("parameter_reviews", [])))

    with patch.dict(os.environ, SONAR_CONTEXT_TOKENS="32768", SONAR_TOKENIZER_JSON=""):
        return {"chars":len(hit["text"]), "before":one(*old_classes()), "after":one(A1Agent, A2Agent)}


def run():
    before1, before2 = old_classes()
    rows = []
    # 固定本地窗口，隔离机器上的分词器设置。没有外部模型、数据或网络请求。
    with patch.dict(os.environ, SONAR_CONTEXT_TOKENS="65536", SONAR_TOKENIZER_JSON=""):
        for case, criterion in _A1.items():
            rows.append(dict(case=case, stage="A1", criterion=criterion,
                             before=_a1(before1, case), after=_a1(A1Agent, case)))
        for case, (criterion, _, _) in _A2.items():
            rows.append(dict(case=case, stage="A2", criterion=criterion,
                             before=_a2(before2, case), after=_a2(A2Agent, case)))
    return {"rows": rows, "text_memory": text_memory()}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
